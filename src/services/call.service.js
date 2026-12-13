"use strict";

const crypto = require("crypto");
const { Op } = require("sequelize");
const redis = require("../config/redis.config");
const appConfig = require("../config/app.config");
const Conversation = require("../models/chat/conversation.model");
const ConversationMember = require("../models/chat/conversation_member.model");
const User = require("../models/user.model");
const CallSession = require("../models/call_session.model");
const socketService = require("./socket.service");
const LiveKitTokenService = require("./livekit_token.service");
const PushNotificationService = require("./push_notification.service");
const ChatSafetyService = require("./chat_safety.service");
const ErrorCodes = require("../common/exceptions/error_codes");
const {
  PERSONAL_SPACE_CONTEXT_TYPE,
  resolveDbConversationId,
  toPublicConversationId,
} = require("../common/chat_constants");
const {
  BadRequestException,
  ConflictException,
  ForbiddenException,
  NotFoundException,
} = require("../common/exceptions/BaseException");

const CALL_MEDIA_TYPES = new Set(["audio", "video"]);
const ACTIVE_PARTICIPANT_STATUSES = new Set(["ringing", "joined", "reconnecting"]);
const TERMINAL_CALL_STATUSES = new Set([
  "ended",
  "missed",
  "declined",
  "cancelled",
  "busy",
  "failed",
]);

/**
 * Atomic Redis Lua script to lock a call session, conversation, caller, and available callees
 * in a SINGLE round-trip (zero race conditions, handles double-tap idempotency, glare & busy check).
 *
 * KEYS[1] = sessionKey
 * KEYS[2] = convKey
 * KEYS[3] = callerKey
 * KEYS[4] = idemKey (empty string "" if not provided)
 * KEYS[5..N] = calleeKeys
 *
 * ARGV[1] = callId
 * ARGV[2] = scope ("private" | "group")
 * ARGV[3] = ttlSeconds
 * ARGV[4] = idemTtlSeconds
 * ARGV[5] = initialSessionJson (placeholder; caller updates with exact busy statuses if group)
 */
const ACQUIRE_CALL_LOCKS_SCRIPT = `
local sessionKey = KEYS[1]
local convKey = KEYS[2]
local callerKey = KEYS[3]
local idemKey = KEYS[4]
local callId = ARGV[1]
local scope = ARGV[2]
local ttl = tonumber(ARGV[3])
local idemTtl = tonumber(ARGV[4])
local sessionJson = ARGV[5]

if idemKey ~= '' then
  local existingIdem = redis.call('GET', idemKey)
  if existingIdem then
    return {'IDEM', existingIdem}
  end
end

local existingConv = redis.call('GET', convKey)
if existingConv then
  return {'CONV_ACTIVE', existingConv}
end

local existingCaller = redis.call('GET', callerKey)
if existingCaller and existingCaller ~= callId then
  return {'CALLER_BUSY', existingCaller}
end

local busyIndices = {}
local freeCalleeKeys = {}
for i = 5, #KEYS do
  local existingCallee = redis.call('GET', KEYS[i])
  if existingCallee and existingCallee ~= callId then
    if scope == 'private' then
      return {'CALLEE_BUSY', existingCallee}
    end
    table.insert(busyIndices, tostring(i - 4))
  else
    table.insert(freeCalleeKeys, KEYS[i])
  end
end

if scope == 'group' and #freeCalleeKeys == 0 then
  return {'ALL_CALLEES_BUSY'}
end

redis.call('SET', sessionKey, sessionJson, 'EX', ttl + 300)
redis.call('SET', convKey, callId, 'EX', ttl)
redis.call('SET', callerKey, callId, 'EX', ttl)
for _, k in ipairs(freeCalleeKeys) do
  redis.call('SET', k, callId, 'EX', ttl)
end
if idemKey ~= '' then
  redis.call('SET', idemKey, callId, 'EX', idemTtl)
end

return {'OK', table.concat(busyIndices, ',')}
`;

/**
 * Atomic Redis Lua script that releases session, conversation, and user locks ONLY if they still
 * point to this exact callId (prevents stale timers from ever touching a newer call).
 *
 * KEYS[1] = sessionKey
 * KEYS[2] = convKey
 * KEYS[3..N] = userKeys
 * ARGV[1] = callId
 */
const RELEASE_CALL_LOCKS_SCRIPT = `
local callId = ARGV[1]
redis.call('DEL', KEYS[1])
if redis.call('GET', KEYS[2]) == callId then
  redis.call('DEL', KEYS[2])
end
for i = 3, #KEYS do
  if redis.call('GET', KEYS[i]) == callId then
    redis.call('DEL', KEYS[i])
  end
end
return 1
`;

const RELEASE_SINGLE_USER_LOCK_SCRIPT = `
if redis.call('GET', KEYS[1]) == ARGV[1] then
  redis.call('DEL', KEYS[1])
  return 1
end
return 0
`;

class CallService {
  static ringTimers = new Map(); // callId -> Timeout
  static disconnectTimers = new Map(); // `${callId}:${userId}` -> Timeout
  static callLocks = new Map(); // callId -> Promise chain (per-call serialization)

  static get config() {
    return (
      appConfig.call || {
        ringTimeoutMs: 40 * 1000,
        disconnectGraceMs: 20 * 1000,
        maxCallDurationSeconds: 4 * 60 * 60,
        maxGroupParticipants: 16,
      }
    );
  }

  static sessionKey(callId) {
    return `call:session:${callId}`;
  }

  static convKey(dbConversationId) {
    return `call:conv:${dbConversationId}`;
  }

  static userKey(userId) {
    return `call:user:${userId}`;
  }

  static idemKey(userId, idempotencyKey) {
    const clean = String(idempotencyKey || "").trim();
    if (!clean) return "";
    return `call:idem:${userId}:${clean.slice(0, 80)}`;
  }

  /**
   * Serialize mutations for a single callId in-process so concurrent accept/decline/cancel/timeout
   * never overwrite each other's Redis JSON snapshot.
   */
  static async withCallLock(callId, task) {
    const prev = this.callLocks.get(callId) || Promise.resolve();
    let release;
    const gate = new Promise((resolve) => {
      release = resolve;
    });
    const next = prev.then(() => gate);
    this.callLocks.set(callId, next);
    await prev;
    try {
      return await task();
    } finally {
      release();
      if (this.callLocks.get(callId) === next) {
        this.callLocks.delete(callId);
      }
    }
  }

  static clearRingTimer(callId) {
    const timer = this.ringTimers.get(callId);
    if (timer) {
      clearTimeout(timer);
      this.ringTimers.delete(callId);
    }
  }

  static clearDisconnectTimer(callId, userId) {
    const key = `${callId}:${userId}`;
    const timer = this.disconnectTimers.get(key);
    if (timer) {
      clearTimeout(timer);
      this.disconnectTimers.delete(key);
    }
  }

  static clearAllDisconnectTimersForCall(callId) {
    const prefix = `${callId}:`;
    for (const [key, timer] of this.disconnectTimers.entries()) {
      if (key.startsWith(prefix)) {
        clearTimeout(timer);
        this.disconnectTimers.delete(key);
      }
    }
  }

  static clearAllTimers() {
    for (const timer of this.ringTimers.values()) clearTimeout(timer);
    this.ringTimers.clear();
    for (const timer of this.disconnectTimers.values()) clearTimeout(timer);
    this.disconnectTimers.clear();
  }

  static async readSession(callId) {
    if (!callId) return null;
    const raw = await redis.get(this.sessionKey(callId));
    if (!raw) return null;
    try {
      return JSON.parse(raw);
    } catch {
      return null;
    }
  }

  static async writeSession(session) {
    const ttl = (this.config.maxCallDurationSeconds || 14400) + 300;
    await redis.set(
      this.sessionKey(session.callId),
      JSON.stringify(session),
      "EX",
      ttl,
    );
  }

  static async releaseUserLock(userId, callId) {
    if (!userId || !callId) return;
    await redis.eval(
      RELEASE_SINGLE_USER_LOCK_SCRIPT,
      1,
      this.userKey(userId),
      callId,
    );
  }

  static async releaseAllLocks(session) {
    if (!session?.callId) return;
    const userIds = Object.keys(session.participants || {});
    const keys = [
      this.sessionKey(session.callId),
      this.convKey(session.dbConversationId),
      ...userIds.map((uid) => this.userKey(uid)),
    ];
    await redis.eval(RELEASE_CALL_LOCKS_SCRIPT, keys.length, ...keys, session.callId);
  }

  static toPublicSession(session, viewerUserId = null) {
    if (!session) return null;
    const participants = Object.values(session.participants || {}).map((p) => ({
      userId: p.userId,
      name: p.name,
      email: p.email || null,
      avatarUrl: p.avatarUrl || null,
      role: p.role,
      status: p.status,
      isMuted: Boolean(p.isMuted),
      isCameraOn: Boolean(p.isCameraOn),
      joinedAt: p.joinedAt || null,
      leftAt: p.leftAt || null,
    }));

    const viewerParticipant = viewerUserId
      ? session.participants?.[viewerUserId] || null
      : null;

    return {
      callId: session.callId,
      conversationId: session.conversationId,
      conversationName: session.conversationName || null,
      conversationAvatarUrl: session.conversationAvatarUrl || null,
      scope: session.scope,
      mediaType: session.mediaType,
      roomName: session.roomName,
      initiatorId: session.initiatorId,
      status: session.status,
      endReason: session.endReason || null,
      startedAt: session.startedAt,
      answeredAt: session.answeredAt || null,
      endedAt: session.endedAt || null,
      durationSeconds: Number(session.durationSeconds || 0),
      ringTimeoutMs: session.ringTimeoutMs,
      participants,
      myStatus: viewerParticipant?.status || null,
    };
  }

  static buildMediaGrant(session, userId) {
    const participant = session.participants?.[userId];
    return LiveKitTokenService.createParticipantToken({
      roomName: session.roomName,
      userId,
      name: participant?.name || "",
      avatarUrl: participant?.avatarUrl || null,
    });
  }

  static persistCallCreatedAsync(session) {
    const participantIds = Object.keys(session.participants || {});
    CallSession.create({
      id: session.callId,
      conversationId: session.dbConversationId,
      roomName: session.roomName,
      callType: session.mediaType,
      scope: session.scope,
      initiatorId: session.initiatorId,
      status: session.status,
      participantIds,
      joinedParticipantIds: [session.initiatorId],
      startedAt: new Date(session.startedAt),
      metadata: {
        conversationName: session.conversationName || null,
        publicConversationId: session.conversationId,
      },
    }).catch((err) => {
      console.warn("[CALL]: Failed to persist created call session:", err.message);
    });
  }

  static persistCallFinalizedAsync(session) {
    const joinedIds = Object.values(session.participants || {})
      .filter((p) => Boolean(p.joinedAt))
      .map((p) => p.userId);
    CallSession.update(
      {
        status: session.status,
        callType: session.mediaType,
        endReason: session.endReason || null,
        joinedParticipantIds: joinedIds,
        answeredAt: session.answeredAt ? new Date(session.answeredAt) : null,
        endedAt: session.endedAt ? new Date(session.endedAt) : new Date(),
        durationSeconds: Number(session.durationSeconds || 0),
      },
      { where: { id: session.callId } },
    ).catch((err) => {
      console.warn("[CALL]: Failed to persist finalized call session:", err.message);
    });
  }

  static notifyIncomingPushAsync(session, calleeIds) {
    if (!calleeIds.length) return;
    if (typeof PushNotificationService.sendIncomingCallPush !== "function") {
      return;
    }
    const initiator = session.participants?.[session.initiatorId];
    PushNotificationService.sendIncomingCallPush({
      callId: session.callId,
      conversationId: session.conversationId,
      mediaType: session.mediaType,
      scope: session.scope,
      callerId: session.initiatorId,
      callerName: initiator?.name || "Đồng nghiệp Picare",
      callerAvatarUrl: initiator?.avatarUrl || null,
      calleeIds,
    }).catch((err) => {
      console.warn("[CALL]: Incoming call push error:", err.message);
    });
  }

  static scheduleRingTimeout(callId, timeoutMs) {
    this.clearRingTimer(callId);
    const ms = Math.max(5000, Number(timeoutMs) || this.config.ringTimeoutMs);
    const timer = setTimeout(() => {
      this.ringTimers.delete(callId);
      this.handleRingTimeout(callId).catch((err) => {
        console.warn(`[CALL]: Ring timeout error for ${callId}:`, err.message);
      });
    }, ms);
    if (typeof timer.unref === "function") timer.unref();
    this.ringTimers.set(callId, timer);
  }

  static async handleRingTimeout(callId) {
    await this.withCallLock(callId, async () => {
      const session = await this.readSession(callId);
      if (!session || TERMINAL_CALL_STATUSES.has(session.status)) return;

      const anyOtherJoined = Object.values(session.participants).some(
        (p) => p.userId !== session.initiatorId && Boolean(p.joinedAt),
      );

      if (anyOtherJoined) {
        // Group call already active: just mark still-ringing users as missed and release their user locks
        const timedOutIds = [];
        for (const p of Object.values(session.participants)) {
          if (p.status === "ringing") {
            p.status = "missed";
            timedOutIds.push(p.userId);
          }
        }
        if (timedOutIds.length > 0) {
          await this.writeSession(session);
          await Promise.all(
            timedOutIds.map((uid) => this.releaseUserLock(uid, callId)),
          );
          const publicCall = this.toPublicSession(session);
          socketService.emitToUsers(timedOutIds, "call:ended", {
            callId,
            conversationId: session.conversationId,
            reason: "missed",
            call: publicCall,
          });
          socketService.emitToUsers(
            Object.keys(session.participants),
            "call:participant_updated",
            { callId, call: publicCall },
          );
        }
        return;
      }

      // Nobody answered before timeout -> finalize call as missed
      for (const p of Object.values(session.participants)) {
        if (p.status === "ringing") p.status = "missed";
      }
      await this._finalizeLocked(session, {
        status: "missed",
        reason: "missed",
        endedBy: null,
      });
    });
  }

  static async _finalizeLocked(session, { status, reason, endedBy }) {
    if (!session || TERMINAL_CALL_STATUSES.has(session.status)) return session;

    this.clearRingTimer(session.callId);
    this.clearAllDisconnectTimersForCall(session.callId);

    const endedAt = new Date().toISOString();
    const answeredAtMs = session.answeredAt
      ? new Date(session.answeredAt).getTime()
      : null;
    const durationSeconds = answeredAtMs
      ? Math.max(0, Math.round((new Date(endedAt).getTime() - answeredAtMs) / 1000))
      : 0;

    session.status = status;
    session.endReason = reason;
    session.endedAt = endedAt;
    session.durationSeconds = durationSeconds;

    await this.releaseAllLocks(session);
    this.persistCallFinalizedAsync(session);

    const allUserIds = Object.keys(session.participants || {});
    const publicCall = this.toPublicSession(session);

    socketService.emitToUsers(allUserIds, "call:ended", {
      callId: session.callId,
      conversationId: session.conversationId,
      status,
      reason,
      endedBy: endedBy || null,
      durationSeconds,
      call: publicCall,
    });

    this.emitCallLogMessageAsync(session, {
      status,
      reason,
      durationSeconds,
      allUserIds,
    });

    return session;
  }

  static emitCallLogMessageAsync(
    session,
    { status, reason, durationSeconds, allUserIds },
  ) {
    if (!session?.dbConversationId || !session?.callId || !session?.initiatorId) {
      return;
    }
    try {
      // Lazy require prevents circular dependency between CallService <-> ChatService
      const ChatService = require("./chat.service");
      if (typeof ChatService?.createCallLogMessage !== "function") {
        return;
      }
      const initiator = session.participants?.[session.initiatorId];
      const isLive = status === "active" || status === "ringing";
      const allParticipants = Object.values(session.participants || {});
      const joinedCount = isLive
        ? allParticipants.filter(
            (p) => p.status === "joined" || p.status === "reconnecting",
          ).length
        : allParticipants.filter((p) => Boolean(p.joinedAt)).length;
      const recipientIds =
        Array.isArray(allUserIds) && allUserIds.length > 0
          ? allUserIds
          : Object.keys(session.participants || {});

      ChatService.createCallLogMessage(
        session.dbConversationId,
        {
          callId: session.callId,
          mediaType: session.mediaType,
          scope: session.scope,
          status,
          endReason: reason || null,
          initiatorId: session.initiatorId,
          initiatorName: initiator?.name || "Thành viên Picare",
          durationSeconds: Number(durationSeconds || 0),
          joinedCount,
          participantCount: recipientIds.length,
          startedAt: session.startedAt,
          answeredAt: session.answeredAt || null,
          endedAt: isLive ? null : session.endedAt,
        },
        recipientIds,
      ).catch((err) => {
        console.warn("[CALL]: Failed to persist call log chat message:", err?.message || err);
      });
    } catch (err) {
      console.warn("[CALL]: Failed to invoke ChatService.createCallLogMessage:", err?.message || err);
    }
  }

  /**
   * Load conversation & active members cleanly in 2 indexed queries (never scans messages).
   */
  static async _loadConversationParticipants(conversationId, actorUserId) {
    const dbConversationId = resolveDbConversationId(conversationId);
    const publicConversationId = toPublicConversationId(dbConversationId);

    const [conversation, memberships] = await Promise.all([
      Conversation.findByPk(dbConversationId, {
        attributes: [
          "id",
          "type",
          "name",
          "avatarUrl",
          "contextType",
          "isSecure",
        ],
      }),
      ConversationMember.findAll({
        where: { conversationId: dbConversationId, leftAt: null },
        attributes: ["userId", "role", "nickname"],
        include: [
          {
            model: User,
            as: "user",
            attributes: ["userId", "name", "email", "status"],
            required: false,
          },
        ],
      }),
    ]);

    if (!conversation) {
      throw new NotFoundException(ErrorCodes.CHAT_CONVERSATION_NOT_FOUND);
    }

    if (conversation.contextType === PERSONAL_SPACE_CONTEXT_TYPE) {
      throw new BadRequestException(ErrorCodes.CALL_UNSUPPORTED_CONVERSATION);
    }

    const isMember = memberships.some((m) => m.userId === actorUserId);
    if (!isMember) {
      throw new ForbiddenException(ErrorCodes.CALL_NOT_CONVERSATION_MEMBER);
    }

    const uniqueMembers = [];
    const seen = new Set();
    for (const m of memberships) {
      if (!m.userId || seen.has(m.userId)) continue;
      seen.add(m.userId);
      uniqueMembers.push({
        userId: m.userId,
        name: m.nickname || m.user?.name || "Thành viên Picare",
        email: m.user?.email || null,
        avatarUrl: null,
      });
    }

    if (uniqueMembers.length < 2) {
      throw new BadRequestException(ErrorCodes.CALL_UNSUPPORTED_CONVERSATION);
    }

    return {
      dbConversationId,
      publicConversationId,
      conversation,
      members: uniqueMembers,
    };
  }

  /**
   * Start a new 1-1 or Group audio/video call.
   * Handles:
   * - Idempotent caller double-tap
   * - Call glare (simultaneous mutual call in same conversation -> auto-accept & join!)
   * - Caller busy / Callee busy checks atomically in Redis
   * - Group partial busy (busy members flagged while free members ring)
   */
  static async startCall({
    conversationId,
    initiatorId,
    mediaType = "audio",
    deviceId = null,
    idempotencyKey = null,
    participantAvatars = null,
  }) {
    const normalizedMediaType = String(mediaType || "audio").toLowerCase();
    if (!CALL_MEDIA_TYPES.has(normalizedMediaType)) {
      throw new BadRequestException(ErrorCodes.CALL_INVALID_MEDIA_TYPE);
    }

    const { dbConversationId, publicConversationId, conversation, members } =
      await this._loadConversationParticipants(conversationId, initiatorId);

    const scope = conversation.type === "group" ? "group" : "private";
    const callees = members.filter((m) => m.userId !== initiatorId);

    if (scope === "private" && callees.length === 1) {
      const blockState = await ChatSafetyService.isBlockedBetween(
        initiatorId,
        callees[0].userId,
      );
      if (blockState.blocked) {
        throw new ForbiddenException(ErrorCodes.CHAT_USER_BLOCKED);
      }
    }

    const avatarOverrides =
      participantAvatars && typeof participantAvatars === "object"
        ? participantAvatars
        : {};

    const callId = crypto.randomUUID();
    const roomName = `picare_call_${callId.replace(/-/g, "")}`;
    const nowIso = new Date().toISOString();

    const participants = {};
    for (const m of members) {
      const isInitiator = m.userId === initiatorId;
      participants[m.userId] = {
        userId: m.userId,
        name: m.name,
        email: m.email,
        avatarUrl: avatarOverrides[m.userId] || m.avatarUrl || null,
        role: isInitiator ? "caller" : "callee",
        status: isInitiator ? "joined" : "ringing",
        isMuted: false,
        isCameraOn: isInitiator ? normalizedMediaType === "video" : false,
        deviceId: isInitiator ? deviceId : null,
        joinedAt: isInitiator ? nowIso : null,
        leftAt: null,
      };
    }

    const initialSession = {
      callId,
      dbConversationId,
      conversationId: publicConversationId,
      conversationName:
        scope === "group"
          ? conversation.name || "Cuộc gọi nhóm"
          : callees[0]?.name || "Cuộc gọi",
      conversationAvatarUrl:
        scope === "group"
          ? conversation.avatarUrl || null
          : participants[callees[0]?.userId]?.avatarUrl || null,
      scope,
      mediaType: normalizedMediaType,
      roomName,
      initiatorId,
      status: "ringing",
      endReason: null,
      startedAt: nowIso,
      answeredAt: null,
      endedAt: null,
      durationSeconds: 0,
      ringTimeoutMs: this.config.ringTimeoutMs,
      participants,
    };

    const keys = [
      this.sessionKey(callId),
      this.convKey(dbConversationId),
      this.userKey(initiatorId),
      this.idemKey(initiatorId, idempotencyKey),
      ...callees.map((c) => this.userKey(c.userId)),
    ];

    const result = await redis.eval(
      ACQUIRE_CALL_LOCKS_SCRIPT,
      keys.length,
      ...keys,
      callId,
      scope,
      this.config.maxCallDurationSeconds,
      30,
      JSON.stringify(initialSession),
    );

    const [status, detail] = Array.isArray(result) ? result : [result, ""];

    // 1. Idempotent retry of same caller tap
    if (status === "IDEM" && detail) {
      const existing = await this.readSession(detail);
      if (existing && !TERMINAL_CALL_STATUSES.has(existing.status)) {
        return {
          call: this.toPublicSession(existing, initiatorId),
          media: this.buildMediaGrant(existing, initiatorId),
          joinedExisting: true,
        };
      }
    }

    // 2. Call Glare (both users called each other simultaneously) or active group call -> auto-join!
    if (status === "CONV_ACTIVE" && detail) {
      const existing = await this.readSession(detail);
      if (existing && !TERMINAL_CALL_STATUSES.has(existing.status)) {
        const myPart = existing.participants?.[initiatorId];
        if (myPart && myPart.status === "joined") {
          return {
            call: this.toPublicSession(existing, initiatorId),
            media: this.buildMediaGrant(existing, initiatorId),
            joinedExisting: true,
          };
        }
        if (myPart || existing.scope === "group") {
          const accepted = await this.acceptCall({
            callId: existing.callId,
            userId: initiatorId,
            deviceId,
          });
          return {
            ...accepted,
            joinedExisting: true,
            glareResolved: true,
          };
        }
      }
      throw new ConflictException(ErrorCodes.CALL_CONVERSATION_ACTIVE);
    }

    // 3. Caller is already in another call
    if (status === "CALLER_BUSY") {
      throw new ConflictException(ErrorCodes.CALL_CALLER_BUSY, {
        activeCallId: detail || null,
      });
    }

    // 4. Callee(s) busy
    if (status === "CALLEE_BUSY" || status === "ALL_CALLEES_BUSY") {
      throw new ConflictException(ErrorCodes.CALL_CALLEE_BUSY);
    }

    // 5. Group call partial busy update
    const busySet = new Set(
      String(detail || "")
        .split(",")
        .filter(Boolean)
        .map((idxStr) => callees[Number(idxStr) - 1]?.userId)
        .filter(Boolean),
    );
    if (busySet.size > 0) {
      for (const busyUid of busySet) {
        if (initialSession.participants[busyUid]) {
          initialSession.participants[busyUid].status = "busy";
        }
      }
      await this.writeSession(initialSession);
    }

    this.scheduleRingTimeout(callId, initialSession.ringTimeoutMs);
    this.persistCallCreatedAsync(initialSession);

    const ringingCalleeIds = callees
      .map((c) => c.userId)
      .filter((uid) => !busySet.has(uid));

    const publicCall = this.toPublicSession(initialSession);
    const callerInfo = initialSession.participants[initiatorId];

    // Emit incoming call to all free callees on all their connected devices
    socketService.emitToUsers(ringingCalleeIds, "call:incoming", {
      call: publicCall,
      caller: {
        userId: initiatorId,
        name: callerInfo?.name || "Đồng nghiệp Picare",
        avatarUrl: callerInfo?.avatarUrl || null,
      },
    });

    // Notify caller's other devices that an outgoing call started
    socketService.emitToUser(initiatorId, "call:outgoing_started", {
      call: this.toPublicSession(initialSession, initiatorId),
      deviceId,
    });

    // Trigger remote push / future VoIP hook non-blocking for offline callees
    this.notifyIncomingPushAsync(initialSession, ringingCalleeIds);

    // Messenger-style realtime group call card: immediately emit live "Đang có cuộc gọi nhóm" card in chat
    if (scope === "group") {
      this.emitCallLogMessageAsync(initialSession, {
        status: "active",
        reason: null,
        durationSeconds: 0,
        allUserIds: Object.keys(initialSession.participants),
      });
    }

    return {
      call: this.toPublicSession(initialSession, initiatorId),
      media: this.buildMediaGrant(initialSession, initiatorId),
      joinedExisting: false,
    };
  }

  /**
   * Callee device acknowledges it is actively ringing (so caller UI transitions "Đang gọi..." -> "Đang đổ chuông...").
   */
  static async markRinging({ callId, userId, deviceId = null }) {
    return this.withCallLock(callId, async () => {
      const session = await this.readSession(callId);
      if (!session || TERMINAL_CALL_STATUSES.has(session.status)) {
        return { ok: false, ended: true };
      }
      const participant = session.participants?.[userId];
      if (!participant) {
        throw new ForbiddenException(ErrorCodes.CALL_NOT_PARTICIPANT);
      }

      socketService.emitToUser(session.initiatorId, "call:ringing", {
        callId,
        conversationId: session.conversationId,
        calleeId: userId,
        deviceId,
      });

      return { ok: true, call: this.toPublicSession(session, userId) };
    });
  }

  /**
   * Accept an incoming call (1-1 or group) or late-join an ongoing group call.
   */
  static async acceptCall({ callId, userId, deviceId = null }) {
    return this.withCallLock(callId, async () => {
      const session = await this.readSession(callId);
      if (!session) {
        throw new NotFoundException(ErrorCodes.CALL_NOT_FOUND);
      }
      if (TERMINAL_CALL_STATUSES.has(session.status)) {
        throw new ConflictException(ErrorCodes.CALL_ALREADY_ENDED);
      }

      let participant = session.participants?.[userId];
      if (!participant && session.scope === "group") {
        // Allow any active group conversation member to join via the realtime chat card
        const membership = await ConversationMember.findOne({
          where: {
            conversationId: session.dbConversationId,
            userId,
            leftAt: null,
          },
          attributes: ["userId", "nickname"],
          include: [
            {
              model: User,
              as: "user",
              attributes: ["userId", "name", "email"],
              required: false,
            },
          ],
        });
        if (membership) {
          participant = {
            userId,
            name: membership.nickname || membership.user?.name || "Thành viên Picare",
            email: membership.user?.email || null,
            avatarUrl: null,
            role: "callee",
            status: "ringing",
            isMuted: false,
            isCameraOn: false,
            deviceId: null,
            joinedAt: null,
            leftAt: null,
          };
          session.participants[userId] = participant;
        }
      }
      if (!participant) {
        throw new ForbiddenException(ErrorCodes.CALL_NOT_PARTICIPANT);
      }

      // Enforce max simultaneous joined participants (4x4 = 16) for group calls
      const maxParticipants = this.config.maxGroupParticipants || 16;
      const alreadyJoined =
        participant.status === "joined" || participant.status === "reconnecting";
      if (session.scope === "group" && !alreadyJoined) {
        const currentJoinedCount = Object.values(session.participants || {}).filter(
          (p) => p.status === "joined" || p.status === "reconnecting",
        ).length;
        if (currentJoinedCount >= maxParticipants) {
          throw new BadRequestException(
            ErrorCodes.CALL_MAX_PARTICIPANTS_REACHED(maxParticipants),
          );
        }
      }

      // Ensure this user is not actively locked in a DIFFERENT call
      const currentUserCallId = await redis.get(this.userKey(userId));
      if (currentUserCallId && currentUserCallId !== callId) {
        throw new ConflictException(ErrorCodes.CALL_CALLER_BUSY, {
          activeCallId: currentUserCallId,
        });
      }

      const nowIso = new Date().toISOString();
      const wasActive = session.status === "active";

      participant.status = "joined";
      participant.deviceId = deviceId || participant.deviceId || null;
      participant.isCameraOn = session.mediaType === "video";
      participant.joinedAt = participant.joinedAt || nowIso;
      participant.leftAt = null;

      if (!wasActive) {
        session.status = "active";
        session.answeredAt = nowIso;
        if (session.scope === "private") {
          this.clearRingTimer(callId);
        }
      }

      this.clearDisconnectTimer(callId, userId);

      await Promise.all([
        this.writeSession(session),
        redis.set(
          this.userKey(userId),
          callId,
          "EX",
          this.config.maxCallDurationSeconds,
        ),
      ]);

      const publicCall = this.toPublicSession(session);
      const allUserIds = Object.keys(session.participants);

      // Broadcast joined state to all participants (caller transitions to connected!)
      socketService.emitToUsers(allUserIds, "call:participant_joined", {
        callId,
        conversationId: session.conversationId,
        userId,
        deviceId,
        call: publicCall,
      });

      // Multi-device sync: immediately silence ringing on acceptor's OTHER devices
      socketService.emitToUser(userId, "call:answered_elsewhere", {
        callId,
        conversationId: session.conversationId,
        answeredOnDeviceId: deviceId,
      });

      if (session.scope === "group") {
        this.emitCallLogMessageAsync(session, {
          status: "active",
          reason: null,
          durationSeconds: 0,
          allUserIds,
        });
      }

      return {
        call: this.toPublicSession(session, userId),
        media: this.buildMediaGrant(session, userId),
      };
    });
  }

  /**
   * Callee declines an incoming call (or reports busy).
   */
  static async declineCall({
    callId,
    userId,
    reason = "declined",
    deviceId = null,
  }) {
    return this.withCallLock(callId, async () => {
      const session = await this.readSession(callId);
      if (!session) {
        throw new NotFoundException(ErrorCodes.CALL_NOT_FOUND);
      }
      if (TERMINAL_CALL_STATUSES.has(session.status)) {
        return { call: this.toPublicSession(session, userId), ended: true };
      }

      const participant = session.participants?.[userId];
      if (!participant) {
        throw new ForbiddenException(ErrorCodes.CALL_NOT_PARTICIPANT);
      }

      const normalizedReason = reason === "busy" ? "busy" : "declined";
      participant.status = normalizedReason;
      participant.leftAt = new Date().toISOString();

      await this.releaseUserLock(userId, callId);

      // Stop ringing on decliner's other devices
      socketService.emitToUser(userId, "call:declined_elsewhere", {
        callId,
        conversationId: session.conversationId,
        declinedOnDeviceId: deviceId,
        reason: normalizedReason,
      });

      // Check whether anyone else is still ringing or joined besides the caller
      const otherActiveOrRinging = Object.values(session.participants).filter(
        (p) =>
          p.userId !== session.initiatorId &&
          ACTIVE_PARTICIPANT_STATUSES.has(p.status),
      );

      if (session.scope === "private" || otherActiveOrRinging.length === 0) {
        const finalized = await this._finalizeLocked(session, {
          status: normalizedReason === "busy" ? "busy" : "declined",
          reason: normalizedReason,
          endedBy: userId,
        });
        return { call: this.toPublicSession(finalized, userId), ended: true };
      }

      await this.writeSession(session);
      const publicCall = this.toPublicSession(session);
      socketService.emitToUsers(
        Object.keys(session.participants),
        "call:participant_updated",
        {
          callId,
          conversationId: session.conversationId,
          userId,
          status: normalizedReason,
          call: publicCall,
        },
      );

      return { call: this.toPublicSession(session, userId), ended: false };
    });
  }

  /**
   * End, cancel (while ringing), or leave (group call) a call.
   */
  static async endCall({ callId, userId, reason = "hangup" }) {
    return this.withCallLock(callId, async () => {
      const session = await this.readSession(callId);
      if (!session) {
        return { ended: true, call: null };
      }
      if (TERMINAL_CALL_STATUSES.has(session.status)) {
        return { ended: true, call: this.toPublicSession(session, userId) };
      }

      const participant = session.participants?.[userId];
      if (!participant) {
        throw new ForbiddenException(ErrorCodes.CALL_NOT_PARTICIPANT);
      }

      this.clearDisconnectTimer(callId, userId);

      // Case 1: Caller cancels while call is still ringing (nobody joined yet)
      if (session.status === "ringing" && userId === session.initiatorId) {
        participant.status = "left";
        participant.leftAt = new Date().toISOString();
        const finalized = await this._finalizeLocked(session, {
          status: "cancelled",
          reason: "cancelled",
          endedBy: userId,
        });
        return { ended: true, call: this.toPublicSession(finalized, userId) };
      }

      // Case 2: 1-1 call -> either side hanging up ends the entire call immediately
      if (session.scope === "private") {
        participant.status = "left";
        participant.leftAt = new Date().toISOString();
        const finalized = await this._finalizeLocked(session, {
          status: "ended",
          reason: reason || "hangup",
          endedBy: userId,
        });
        return { ended: true, call: this.toPublicSession(finalized, userId) };
      }

      // Case 3: Group call -> participant leaves; end call only when <= 1 active/ringing user remains
      participant.status = "left";
      participant.leftAt = new Date().toISOString();
      await this.releaseUserLock(userId, callId);

      const remaining = Object.values(session.participants).filter((p) =>
        ACTIVE_PARTICIPANT_STATUSES.has(p.status),
      );
      const remainingJoined = remaining.filter(
        (p) => p.status === "joined" || p.status === "reconnecting",
      );

      if (remaining.length <= 1 && remainingJoined.length <= 1) {
        const finalized = await this._finalizeLocked(session, {
          status: session.answeredAt ? "ended" : "cancelled",
          reason: reason || "hangup",
          endedBy: userId,
        });
        return { ended: true, call: this.toPublicSession(finalized, userId) };
      }

      await this.writeSession(session);
      const publicCall = this.toPublicSession(session);
      const allUserIds = Object.keys(session.participants);
      socketService.emitToUsers(
        allUserIds,
        "call:participant_left",
        {
          callId,
          conversationId: session.conversationId,
          userId,
          call: publicCall,
        },
      );

      if (session.scope === "group") {
        this.emitCallLogMessageAsync(session, {
          status: "active",
          reason: null,
          durationSeconds: 0,
          allUserIds,
        });
      }

      return { ended: false, call: this.toPublicSession(session, userId) };
    });
  }

  /**
   * Sync participant media toggles (mic mute, camera on/off) and upgrade audio -> video seamlessly.
   */
  static async updateMediaState({
    callId,
    userId,
    isMuted,
    isCameraOn,
    upgradeToVideo = false,
  }) {
    return this.withCallLock(callId, async () => {
      const session = await this.readSession(callId);
      if (!session || TERMINAL_CALL_STATUSES.has(session.status)) {
        throw new NotFoundException(ErrorCodes.CALL_NOT_FOUND);
      }
      const participant = session.participants?.[userId];
      if (!participant) {
        throw new ForbiddenException(ErrorCodes.CALL_NOT_PARTICIPANT);
      }

      const prevMediaType = session.mediaType;
      if (typeof isMuted === "boolean") {
        participant.isMuted = isMuted;
      }
      if (typeof isCameraOn === "boolean") {
        participant.isCameraOn = isCameraOn;
      }
      if (
        (upgradeToVideo || participant.isCameraOn) &&
        session.mediaType === "audio"
      ) {
        session.mediaType = "video";
      }

      await this.writeSession(session);
      const publicCall = this.toPublicSession(session);
      const allUserIds = Object.keys(session.participants);

      socketService.emitToUsers(
        allUserIds,
        "call:participant_updated",
        {
          callId,
          conversationId: session.conversationId,
          userId,
          isMuted: participant.isMuted,
          isCameraOn: participant.isCameraOn,
          mediaType: session.mediaType,
          call: publicCall,
        },
      );

      if (session.scope === "group" && prevMediaType !== session.mediaType) {
        this.emitCallLogMessageAsync(session, {
          status: "active",
          reason: null,
          durationSeconds: 0,
          allUserIds,
        });
      }

      return { call: this.toPublicSession(session, userId) };
    });
  }

  /**
   * Refresh LiveKit participant token for long calls or reconnection.
   */
  static async refreshToken({ callId, userId }) {
    const session = await this.readSession(callId);
    if (!session || TERMINAL_CALL_STATUSES.has(session.status)) {
      throw new NotFoundException(ErrorCodes.CALL_NOT_FOUND);
    }
    if (!session.participants?.[userId]) {
      throw new ForbiddenException(ErrorCodes.CALL_NOT_PARTICIPANT);
    }

    return {
      call: this.toPublicSession(session, userId),
      media: this.buildMediaGrant(session, userId),
    };
  }

  /**
   * Keep-alive heartbeat from an active call participant (also clears any disconnect grace timer).
   */
  static async heartbeat({ callId, userId }) {
    const session = await this.readSession(callId);
    if (!session || TERMINAL_CALL_STATUSES.has(session.status)) {
      return { ok: false, ended: true };
    }
    if (!session.participants?.[userId]) {
      throw new ForbiddenException(ErrorCodes.CALL_NOT_PARTICIPANT);
    }
    this.clearDisconnectTimer(callId, userId);

    if (session.participants[userId].status === "reconnecting") {
      await this.withCallLock(callId, async () => {
        const latest = await this.readSession(callId);
        if (!latest || TERMINAL_CALL_STATUSES.has(latest.status)) return;
        if (latest.participants?.[userId]?.status === "reconnecting") {
          latest.participants[userId].status = "joined";
          await this.writeSession(latest);
          socketService.emitToUsers(
            Object.keys(latest.participants),
            "call:participant_reconnected",
            {
              callId,
              conversationId: latest.conversationId,
              userId,
              call: this.toPublicSession(latest),
            },
          );
        }
      });
    }

    return { ok: true, serverTime: new Date().toISOString() };
  }

  /**
   * Return the caller/callee's active or ringing call (used on cold-start / socket reconnect recovery).
   */
  static async getActiveCallForUser(userId) {
    const callId = await redis.get(this.userKey(userId));
    if (!callId) return null;

    const session = await this.readSession(callId);
    if (!session || TERMINAL_CALL_STATUSES.has(session.status)) {
      await this.releaseUserLock(userId, callId);
      return null;
    }

    const participant = session.participants?.[userId];
    if (!participant || !ACTIVE_PARTICIPANT_STATUSES.has(participant.status)) {
      await this.releaseUserLock(userId, callId);
      return null;
    }

    return {
      call: this.toPublicSession(session, userId),
      media:
        participant.status === "joined" || participant.status === "reconnecting"
          ? this.buildMediaGrant(session, userId)
          : null,
    };
  }

  /**
   * Check whether a conversation currently has an ongoing call (supports mid-call group join banner).
   */
  static async getActiveCallForConversation(conversationId, userId) {
    const dbConversationId = resolveDbConversationId(conversationId);
    const membership = await ConversationMember.findOne({
      where: { conversationId: dbConversationId, userId, leftAt: null },
      attributes: ["id"],
    });
    if (!membership) {
      throw new ForbiddenException(ErrorCodes.CALL_NOT_CONVERSATION_MEMBER);
    }

    const callId = await redis.get(this.convKey(dbConversationId));
    if (!callId) return null;
    const session = await this.readSession(callId);
    if (!session || TERMINAL_CALL_STATUSES.has(session.status)) {
      return null;
    }
    return { call: this.toPublicSession(session, userId) };
  }

  /**
   * Fetch paginated call history for a user (optionally filtered by conversationId).
   */
  static async listCallHistory({ userId, conversationId = null, limit = 25 }) {
    const safeLimit = Math.min(Math.max(1, Number(limit) || 25), 100);
    const where = {};

    if (conversationId) {
      const dbConversationId = resolveDbConversationId(conversationId);
      const membership = await ConversationMember.findOne({
        where: { conversationId: dbConversationId, userId, leftAt: null },
        attributes: ["id"],
      });
      if (!membership) {
        throw new ForbiddenException(ErrorCodes.CALL_NOT_CONVERSATION_MEMBER);
      }
      where.conversationId = dbConversationId;
    } else {
      where[Op.or] = [
        { initiatorId: userId },
        { participantIds: { [Op.contains]: [userId] } },
      ];
    }

    const rows = await CallSession.findAll({
      where,
      order: [["startedAt", "DESC"]],
      limit: safeLimit,
    });

    return rows.map((row) => ({
      callId: row.id,
      conversationId: toPublicConversationId(row.conversationId),
      mediaType: row.callType,
      scope: row.scope,
      initiatorId: row.initiatorId,
      status: row.status,
      endReason: row.endReason,
      participantIds: row.participantIds || [],
      joinedParticipantIds: row.joinedParticipantIds || [],
      startedAt: row.startedAt,
      answeredAt: row.answeredAt,
      endedAt: row.endedAt,
      durationSeconds: row.durationSeconds,
      conversationName: row.metadata?.conversationName || null,
    }));
  }

  /**
   * Invoked by SocketService when a user's LAST active socket disconnects.
   * Starts a grace window (default 20s) instead of instantly killing the call on brief network drops.
   */
  static async handleUserDisconnected(userId) {
    if (!userId) return;
    const callId = await redis.get(this.userKey(userId));
    if (!callId) return;

    await this.withCallLock(callId, async () => {
      const session = await this.readSession(callId);
      if (!session || TERMINAL_CALL_STATUSES.has(session.status)) return;

      const participant = session.participants?.[userId];
      if (!participant || participant.status !== "joined") return;

      participant.status = "reconnecting";
      await this.writeSession(session);

      const publicCall = this.toPublicSession(session);
      socketService.emitToUsers(
        Object.keys(session.participants),
        "call:participant_reconnecting",
        {
          callId,
          conversationId: session.conversationId,
          userId,
          graceMs: this.config.disconnectGraceMs,
          call: publicCall,
        },
      );

      this.clearDisconnectTimer(callId, userId);
      const graceMs = Math.max(
        3000,
        Number(this.config.disconnectGraceMs) || 20 * 1000,
      );
      const timer = setTimeout(() => {
        this.disconnectTimers.delete(`${callId}:${userId}`);
        this._handleDisconnectGraceExpired(callId, userId).catch((err) => {
          console.warn(
            `[CALL]: Disconnect grace expiry error (${callId}/${userId}):`,
            err.message,
          );
        });
      }, graceMs);
      if (typeof timer.unref === "function") timer.unref();
      this.disconnectTimers.set(`${callId}:${userId}`, timer);
    });
  }

  static async _handleDisconnectGraceExpired(callId, userId) {
    if (socketService.isUserOnline(userId)) {
      await this.handleUserReconnected(userId);
      return;
    }
    await this.endCall({ callId, userId, reason: "network_drop" });
  }

  /**
   * Invoked by SocketService when a user connects / reconnects.
   * Cancels pending disconnect grace timer and pushes active/incoming call snapshot to the socket.
   */
  static async handleUserReconnected(userId, socket = null) {
    if (!userId) return;
    const callId = await redis.get(this.userKey(userId));
    if (!callId) return;

    await this.withCallLock(callId, async () => {
      const session = await this.readSession(callId);
      if (!session || TERMINAL_CALL_STATUSES.has(session.status)) return;

      const participant = session.participants?.[userId];
      if (!participant || !ACTIVE_PARTICIPANT_STATUSES.has(participant.status)) {
        return;
      }

      this.clearDisconnectTimer(callId, userId);

      if (participant.status === "reconnecting") {
        participant.status = "joined";
        await this.writeSession(session);

        socketService.emitToUsers(
          Object.keys(session.participants),
          "call:participant_reconnected",
          {
            callId,
            conversationId: session.conversationId,
            userId,
            call: this.toPublicSession(session),
          },
        );
      }

      const snapshotPayload = {
        call: this.toPublicSession(session, userId),
        media:
          participant.status === "joined"
            ? this.buildMediaGrant(session, userId)
            : null,
      };

      if (socket) {
        socket.emit("call:active_snapshot", snapshotPayload);
      } else {
        socketService.emitToUser(userId, "call:active_snapshot", snapshotPayload);
      }
    });
  }
}

module.exports = CallService;
