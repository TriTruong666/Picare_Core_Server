"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const jwt = require("jsonwebtoken");

const mockModule = (path, exports) => {
  const filename = require.resolve(path);
  require.cache[filename] = { filename, id: filename, loaded: true, exports };
};

// In-memory Redis mock supporting the exact Lua scripts used by CallService
const kv = new Map();
const emittedEvents = [];
const onlineUsers = new Set();
const persistedCreated = [];
const persistedUpdates = [];
const pushCalls = [];
const callLogMessages = [];

const redisMock = {
  async get(key) {
    return kv.has(key) ? kv.get(key) : null;
  },
  async set(key, value) {
    kv.set(key, String(value));
    return "OK";
  },
  async del(...keys) {
    for (const k of keys) kv.delete(k);
    return 1;
  },
  async eval(script, numKeys, ...rest) {
    const keys = rest.slice(0, numKeys);
    const args = rest.slice(numKeys);

    if (script.includes("CONV_ACTIVE")) {
      const [sessionKey, convKey, callerKey, idemKey, ...calleeKeys] = keys;
      const [callId, scope, _ttl, _idemTtl, sessionJson] = args;

      if (idemKey) {
        const existingIdem = kv.get(idemKey);
        if (existingIdem) return ["IDEM", existingIdem];
      }

      const existingConv = kv.get(convKey);
      if (existingConv) return ["CONV_ACTIVE", existingConv];

      const existingCaller = kv.get(callerKey);
      if (existingCaller && existingCaller !== callId) {
        return ["CALLER_BUSY", existingCaller];
      }

      const busyIndices = [];
      const freeCalleeKeys = [];
      calleeKeys.forEach((ck, idx) => {
        const existingCallee = kv.get(ck);
        if (existingCallee && existingCallee !== callId) {
          if (scope === "private") {
            busyIndices.push("PRIVATE_BUSY:" + existingCallee);
          } else {
            busyIndices.push(String(idx + 1));
          }
        } else {
          freeCalleeKeys.push(ck);
        }
      });

      if (
        scope === "private" &&
        busyIndices.some((b) => b.startsWith("PRIVATE_BUSY:"))
      ) {
        return ["CALLEE_BUSY", busyIndices[0].split(":")[1]];
      }
      if (scope === "group" && freeCalleeKeys.length === 0) {
        return ["ALL_CALLEES_BUSY"];
      }

      kv.set(sessionKey, sessionJson);
      kv.set(convKey, callId);
      kv.set(callerKey, callId);
      for (const fk of freeCalleeKeys) kv.set(fk, callId);
      if (idemKey) kv.set(idemKey, callId);

      return ["OK", busyIndices.join(",")];
    }

    if (script.includes("KEYS[2]") && keys.length >= 2) {
      const [callId] = args;
      kv.delete(keys[0]);
      if (kv.get(keys[1]) === callId) kv.delete(keys[1]);
      for (let i = 2; i < keys.length; i += 1) {
        if (kv.get(keys[i]) === callId) kv.delete(keys[i]);
      }
      return 1;
    }

    // RELEASE_SINGLE_USER_LOCK_SCRIPT
    const [callId] = args;
    if (kv.get(keys[0]) === callId) {
      kv.delete(keys[0]);
      return 1;
    }
    return 0;
  },
};

const conversationsDb = new Map();
const membershipsDb = new Map();

mockModule("../src/config/redis.config", redisMock);
mockModule("../src/models/chat/conversation.model", {
  async findByPk(id) {
    return conversationsDb.get(id) || null;
  },
});
mockModule("../src/models/chat/conversation_member.model", {
  async findAll({ where }) {
    return membershipsDb.get(where.conversationId) || [];
  },
  async findOne({ where }) {
    const list = membershipsDb.get(where.conversationId) || [];
    return list.find((m) => m.userId === where.userId) || null;
  },
});
mockModule("../src/models/user.model", {});
mockModule("../src/models/call_session.model", {
  async create(payload) {
    persistedCreated.push(payload);
    return payload;
  },
  async update(patch, opts) {
    persistedUpdates.push({ patch, opts });
    return [1];
  },
  async findAll() {
    return [];
  },
});
mockModule("../src/services/socket.service", {
  emitToUser(userId, event, data) {
    emittedEvents.push({ target: [userId], event, data });
  },
  emitToUsers(userIds, event, data) {
    emittedEvents.push({ target: [...userIds], event, data });
  },
  isUserOnline(userId) {
    return onlineUsers.has(userId);
  },
});
mockModule("../src/services/push_notification.service", {
  async sendIncomingCallPush(payload) {
    pushCalls.push(payload);
  },
});
mockModule("../src/services/chat.service", {
  async createCallLogMessage(conversationId, callLog, notifyUserIds) {
    callLogMessages.push({ conversationId, callLog, notifyUserIds });
    return { hydrated: { type: "call", metadata: { callLog } } };
  },
});

const LiveKitTokenService = require("../src/services/livekit_token.service");
const CallService = require("../src/services/call.service");
const appConfig = require("../src/config/app.config");

const CONV_DM_1 = "11111111-1111-4111-8111-111111111111";
const CONV_DM_2 = "22222222-2222-4222-8222-222222222222";
const CONV_GROUP = "33333333-3333-4333-8333-333333333333";
const CONV_PERSONAL = "44444444-4444-4444-8444-444444444444";

const USER_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const USER_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const USER_C = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";
const USER_OUTSIDER = "dddddddd-dddd-4ddd-8ddd-dddddddddddd";

function resetFixture() {
  CallService.clearAllTimers();
  kv.clear();
  emittedEvents.length = 0;
  persistedCreated.length = 0;
  persistedUpdates.length = 0;
  pushCalls.length = 0;
  callLogMessages.length = 0;
  onlineUsers.clear();
  onlineUsers.add(USER_A);
  onlineUsers.add(USER_B);
  onlineUsers.add(USER_C);

  conversationsDb.clear();
  membershipsDb.clear();

  conversationsDb.set(CONV_DM_1, {
    id: CONV_DM_1,
    type: "private",
    name: null,
    contextType: null,
  });
  membershipsDb.set(CONV_DM_1, [
    { userId: USER_A, role: "member", user: { userId: USER_A, name: "An Nguyen" } },
    { userId: USER_B, role: "member", user: { userId: USER_B, name: "Binh Tran" } },
  ]);

  conversationsDb.set(CONV_DM_2, {
    id: CONV_DM_2,
    type: "private",
    name: null,
    contextType: null,
  });
  membershipsDb.set(CONV_DM_2, [
    { userId: USER_C, role: "member", user: { userId: USER_C, name: "Chi Le" } },
    { userId: USER_B, role: "member", user: { userId: USER_B, name: "Binh Tran" } },
  ]);

  conversationsDb.set(CONV_GROUP, {
    id: CONV_GROUP,
    type: "group",
    name: "Team Product",
    contextType: null,
  });
  membershipsDb.set(CONV_GROUP, [
    { userId: USER_A, role: "owner", user: { userId: USER_A, name: "An Nguyen" } },
    { userId: USER_B, role: "member", user: { userId: USER_B, name: "Binh Tran" } },
    { userId: USER_C, role: "member", user: { userId: USER_C, name: "Chi Le" } },
  ]);

  conversationsDb.set(CONV_PERSONAL, {
    id: CONV_PERSONAL,
    type: "private",
    name: "Không gian của bạn",
    contextType: "PERSONAL_SPACE",
  });
  membershipsDb.set(CONV_PERSONAL, [
    { userId: USER_A, role: "owner", user: { userId: USER_A, name: "An Nguyen" } },
  ]);
}

test("LiveKitTokenService generates compliant HS256 LiveKit JWT when configured and safe fallback otherwise", () => {
  const prevUrl = process.env.LIVEKIT_URL;
  const prevKey = process.env.LIVEKIT_API_KEY;
  const prevSecret = process.env.LIVEKIT_API_SECRET;
  const prevCfgLivekit = { ...appConfig.call.livekit };

  try {
    delete process.env.LIVEKIT_URL;
    delete process.env.LIVEKIT_API_KEY;
    delete process.env.LIVEKIT_API_SECRET;
    appConfig.call.livekit.url = "";
    appConfig.call.livekit.apiKey = "";
    appConfig.call.livekit.apiSecret = "";
    const unconfigured = LiveKitTokenService.createParticipantToken({
      roomName: "room_1",
      userId: USER_A,
      name: "An",
    });
    assert.equal(unconfigured.configured, false);
    assert.equal(unconfigured.token, null);

    process.env.LIVEKIT_URL = "wss://rtc.picare.vn";
    process.env.LIVEKIT_API_KEY = "lk_key_picare";
    process.env.LIVEKIT_API_SECRET = "super_secret_livekit_key_123456";

    const grant = LiveKitTokenService.createParticipantToken({
      roomName: "picare_call_abc",
      userId: USER_A,
      name: "An Nguyen",
    });
    assert.equal(grant.configured, true);
    assert.equal(grant.url, "wss://rtc.picare.vn");
    const decoded = jwt.verify(grant.token, "super_secret_livekit_key_123456");
    assert.equal(decoded.iss, "lk_key_picare");
    assert.equal(decoded.sub, USER_A);
    assert.equal(decoded.video.room, "picare_call_abc");
    assert.equal(decoded.video.roomJoin, true);
    assert.equal(decoded.video.canPublish, true);
  } finally {
    if (prevUrl === undefined) delete process.env.LIVEKIT_URL;
    else process.env.LIVEKIT_URL = prevUrl;
    if (prevKey === undefined) delete process.env.LIVEKIT_API_KEY;
    else process.env.LIVEKIT_API_KEY = prevKey;
    if (prevSecret === undefined) delete process.env.LIVEKIT_API_SECRET;
    else process.env.LIVEKIT_API_SECRET = prevSecret;
    Object.assign(appConfig.call.livekit, prevCfgLivekit);
  }
});

test("1-1 call lifecycle: start, idempotency, glare auto-join, busy check, media upgrade, and hangup", async () => {
  resetFixture();

  // Start call A -> B
  const started = await CallService.startCall({
    conversationId: CONV_DM_1,
    initiatorId: USER_A,
    mediaType: "audio",
    deviceId: "iphone-a",
    idempotencyKey: "tap-1",
  });
  assert.equal(started.call.status, "ringing");
  assert.equal(started.call.mediaType, "audio");
  assert.equal(started.joinedExisting, false);
  assert.ok(
    emittedEvents.some(
      (e) => e.event === "call:incoming" && e.target.includes(USER_B),
    ),
  );

  // Double-tap with same idempotencyKey returns existing call without error
  const duplicate = await CallService.startCall({
    conversationId: CONV_DM_1,
    initiatorId: USER_A,
    mediaType: "audio",
    deviceId: "iphone-a",
    idempotencyKey: "tap-1",
  });
  assert.equal(duplicate.call.callId, started.call.callId);
  assert.equal(duplicate.joinedExisting, true);

  // Third party C tries to call B while B is ringing -> ERR_CALL_005 (callee busy)
  await assert.rejects(
    CallService.startCall({
      conversationId: CONV_DM_2,
      initiatorId: USER_C,
      mediaType: "audio",
    }),
    (err) => err.errorCode === "ERR_CALL_005",
  );

  // Call glare: B simultaneously tries to start a call in CONV_DM_1 -> auto-accepts & joins A's call!
  const glare = await CallService.startCall({
    conversationId: CONV_DM_1,
    initiatorId: USER_B,
    mediaType: "audio",
    deviceId: "iphone-b",
  });
  assert.equal(glare.call.callId, started.call.callId);
  assert.equal(glare.call.status, "active");
  assert.equal(glare.glareResolved, true);
  assert.ok(
    emittedEvents.some(
      (e) =>
        e.event === "call:answered_elsewhere" &&
        e.target.includes(USER_B) &&
        e.data.answeredOnDeviceId === "iphone-b",
    ),
  );

  // Upgrade audio -> video & toggle mute
  const mediaUpdated = await CallService.updateMediaState({
    callId: started.call.callId,
    userId: USER_A,
    isMuted: true,
    isCameraOn: true,
    upgradeToVideo: true,
  });
  assert.equal(mediaUpdated.call.mediaType, "video");
  const partA = mediaUpdated.call.participants.find((p) => p.userId === USER_A);
  assert.equal(partA.isMuted, true);
  assert.equal(partA.isCameraOn, true);

  // End call frees all locks cleanly
  const ended = await CallService.endCall({
    callId: started.call.callId,
    userId: USER_A,
  });
  assert.equal(ended.ended, true);
  assert.equal(ended.call.status, "ended");
  assert.equal(await CallService.getActiveCallForUser(USER_A), null);
  assert.equal(await CallService.getActiveCallForUser(USER_B), null);
});

test("rejects personal space and non-members", async () => {
  resetFixture();

  await assert.rejects(
    CallService.startCall({
      conversationId: CONV_PERSONAL,
      initiatorId: USER_A,
    }),
    (err) => err.errorCode === "ERR_CALL_003",
  );

  await assert.rejects(
    CallService.startCall({
      conversationId: CONV_DM_1,
      initiatorId: USER_OUTSIDER,
    }),
    (err) => err.errorCode === "ERR_CALL_002",
  );
});

test("caller cancel while ringing & ringing timeout release all locks", async () => {
  resetFixture();

  const started = await CallService.startCall({
    conversationId: CONV_DM_1,
    initiatorId: USER_A,
    mediaType: "video",
  });

  const cancelled = await CallService.endCall({
    callId: started.call.callId,
    userId: USER_A,
  });
  assert.equal(cancelled.call.status, "cancelled");
  assert.equal(cancelled.call.endReason, "cancelled");
  assert.equal(await CallService.getActiveCallForUser(USER_B), null);

  // New call can start immediately and expire via ring timeout -> missed
  const started2 = await CallService.startCall({
    conversationId: CONV_DM_1,
    initiatorId: USER_A,
  });
  await CallService.handleRingTimeout(started2.call.callId);
  assert.equal(await CallService.getActiveCallForUser(USER_A), null);
  assert.equal(await CallService.getActiveCallForUser(USER_B), null);
  assert.ok(
    emittedEvents.some(
      (e) =>
        e.event === "call:ended" &&
        e.data.callId === started2.call.callId &&
        e.data.reason === "missed",
    ),
  );
});

test("group call keeps running when 1 member declines and ends only when <= 1 active remains", async () => {
  resetFixture();

  const started = await CallService.startCall({
    conversationId: CONV_GROUP,
    initiatorId: USER_A,
    mediaType: "video",
  });

  // B declines, C is still ringing -> call stays alive
  const declinedB = await CallService.declineCall({
    callId: started.call.callId,
    userId: USER_B,
  });
  assert.equal(declinedB.ended, false);
  assert.equal(await CallService.getActiveCallForUser(USER_B), null);

  // C accepts -> active
  const acceptedC = await CallService.acceptCall({
    callId: started.call.callId,
    userId: USER_C,
  });
  assert.equal(acceptedC.call.status, "active");

  // C leaves -> only A remains -> call ends automatically
  const leftC = await CallService.endCall({
    callId: started.call.callId,
    userId: USER_C,
  });
  assert.equal(leftC.ended, true);
  assert.equal(await CallService.getActiveCallForUser(USER_A), null);
});

test("disconnect grace period marks reconnecting, recovers on reconnect, or drops on expiry", async () => {
  resetFixture();
  const prevGrace = appConfig.call.disconnectGraceMs;
  appConfig.call.disconnectGraceMs = 3000;

  try {
    const started = await CallService.startCall({
      conversationId: CONV_DM_1,
      initiatorId: USER_A,
    });
    await CallService.acceptCall({
      callId: started.call.callId,
      userId: USER_B,
    });

    // B loses network
    onlineUsers.delete(USER_B);
    await CallService.handleUserDisconnected(USER_B);
    assert.ok(
      emittedEvents.some(
        (e) =>
          e.event === "call:participant_reconnecting" &&
          e.data.userId === USER_B,
      ),
    );

    // B reconnects before grace expires -> call recovers & snapshot sent!
    const socketEvents = [];
    onlineUsers.add(USER_B);
    await CallService.handleUserReconnected(USER_B, {
      emit(event, payload) {
        socketEvents.push({ event, payload });
      },
    });
    assert.ok(socketEvents.some((e) => e.event === "call:active_snapshot"));
    assert.ok(
      emittedEvents.some(
        (e) =>
          e.event === "call:participant_reconnected" &&
          e.data.userId === USER_B,
      ),
    );

    // If B goes offline and grace expires -> call drops cleanly with reason network_drop
    onlineUsers.delete(USER_B);
    await CallService._handleDisconnectGraceExpired(
      started.call.callId,
      USER_B,
    );
    assert.equal(await CallService.getActiveCallForUser(USER_A), null);
    assert.ok(
      emittedEvents.some(
        (e) => e.event === "call:ended" && e.data.reason === "network_drop",
      ),
    );
  } finally {
    appConfig.call.disconnectGraceMs = prevGrace;
    CallService.clearAllTimers();
  }
});

test("PushNotificationService supports iOS apns_voip tokens, excludes them from chat push, and cleans up device tokens on logout", async () => {
  const { Op } = require("sequelize");
  const pushServicePath = require.resolve("../src/services/push_notification.service");
  const prevPushCache = require.cache[pushServicePath];
  delete require.cache[pushServicePath];

  const UserPushToken = require("../src/models/user_push_token.model");
  const PushNotificationService = require("../src/services/push_notification.service");

  const origFindOne = UserPushToken.findOne;
  const origUpdate = UserPushToken.update;
  const origCreate = UserPushToken.create;
  const origFindAll = UserPushToken.findAll;

  const createdRecords = [];
  const updateCalls = [];
  const findAllCalls = [];

  try {
    UserPushToken.findOne = async () => null;
    UserPushToken.update = async (values, opts) => {
      updateCalls.push({ values, opts });
      return [1];
    };
    UserPushToken.create = async (payload) => {
      createdRecords.push(payload);
      return payload;
    };
    UserPushToken.findAll = async (opts) => {
      findAllCalls.push(opts);
      return [];
    };

    // 1. Register iOS PushKit VoIP token
    const registered = await PushNotificationService.registerToken(USER_A, {
      token: "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2",
      deviceId: "ios-device-1",
      platform: "ios",
      tokenType: "apns_voip",
      appBundleId: "vn.picare.office",
    });
    assert.equal(registered.tokenType, "apns_voip");
    assert.equal(createdRecords.length, 1);
    assert.equal(createdRecords[0].tokenType, "apns_voip");
    // Prior deactivation only scoped to same tokenType (preserves expo/apns chat token on same device)
    assert.equal(updateCalls[0].opts.where.tokenType, "apns_voip");

    // 2. Chat push dispatch MUST exclude apns_voip tokens
    await PushNotificationService.dispatchChatMessagePush({
      conversation: { id: CONV_DM_1, type: "private" },
      message: { id: "msg-1", content: "Hello", sender: { name: "An" } },
      members: [{ userId: USER_B, isMuted: false }],
      senderId: USER_A,
    });
    assert.equal(findAllCalls.length, 1);
    assert.deepEqual(findAllCalls[0].where.tokenType, { [Op.ne]: "apns_voip" });

    // 3. listUserVoipTokens queries ios apns_voip + android fcm/expo
    await PushNotificationService.listUserVoipTokens([USER_A, USER_B]);
    assert.equal(findAllCalls.length, 2);
    assert.ok(Array.isArray(findAllCalls[1].where[Op.or]));

    // 4. Logout unregister with both token & deviceId deactivates via Op.or (cleans up both chat + VoIP tokens)
    updateCalls.length = 0;
    await PushNotificationService.unregisterToken(USER_A, {
      token: "ExponentPushToken[abc1234567890]",
      deviceId: "ios-device-1",
    });
    assert.equal(updateCalls.length, 1);
    assert.ok(Array.isArray(updateCalls[0].opts.where[Op.or]));
    assert.equal(updateCalls[0].opts.where[Op.or].length, 2);
  } finally {
    UserPushToken.findOne = origFindOne;
    UserPushToken.update = origUpdate;
    UserPushToken.create = origCreate;
    UserPushToken.findAll = origFindAll;
    if (prevPushCache) {
      require.cache[pushServicePath] = prevPushCache;
    }
  }
});

test("VoipPushService signs ES256 APNs VoIP pushes, sends FCM v1 high-priority call data, and deactivates expired tokens", async () => {
  const crypto = require("crypto");
  const { EventEmitter } = require("events");
  const VoipPushService = require("../src/services/voip_push.service");
  const pushServicePath = require.resolve("../src/services/push_notification.service");
  const prevPushCache = require.cache[pushServicePath];
  delete require.cache[pushServicePath];
  const UserPushToken = require("../src/models/user_push_token.model");
  const PushNotificationService = require("../src/services/push_notification.service");

  const { privateKey: ecPrivPem, publicKey: ecPubPem } = crypto.generateKeyPairSync("ec", {
    namedCurve: "prime256v1",
    privateKeyEncoding: { type: "pkcs8", format: "pem" },
    publicKeyEncoding: { type: "spki", format: "pem" },
  });
  const { privateKey: rsaPrivPem } = crypto.generateKeyPairSync("rsa", {
    modulusLength: 2048,
    privateKeyEncoding: { type: "pkcs8", format: "pem" },
    publicKeyEncoding: { type: "spki", format: "pem" },
  });

  const savedEnv = {
    APNS_KEY_ID: process.env.APNS_KEY_ID,
    APNS_TEAM_ID: process.env.APNS_TEAM_ID,
    APNS_BUNDLE_ID: process.env.APNS_BUNDLE_ID,
    APNS_KEY_P8: process.env.APNS_KEY_P8,
    APNS_USE_SANDBOX: process.env.APNS_USE_SANDBOX,
    FCM_SERVICE_ACCOUNT_JSON: process.env.FCM_SERVICE_ACCOUNT_JSON,
  };

  const origFindAll = UserPushToken.findAll;
  const origUpdate = UserPushToken.update;

  try {
    VoipPushService._resetCachesForTest();
    process.env.APNS_KEY_ID = "KEY1234567";
    process.env.APNS_TEAM_ID = "TEAM123456";
    process.env.APNS_BUNDLE_ID = "vn.picare.office";
    process.env.APNS_KEY_P8 = ecPrivPem;
    process.env.APNS_USE_SANDBOX = "true";
    process.env.FCM_SERVICE_ACCOUNT_JSON = JSON.stringify({
      project_id: "picare-office-test",
      client_email: "fcm@picare-office-test.iam.gserviceaccount.com",
      private_key: rsaPrivPem,
    });

    // 1. Verify APNs VoIP ES256 provider JWT signature & claims
    const apnsJwt = VoipPushService.createApnsProviderJwt();
    const verified = jwt.verify(apnsJwt, ecPubPem, { algorithms: ["ES256"] });
    assert.equal(verified.iss, "TEAM123456");
    assert.equal(typeof verified.iat, "number");

    // 2. Verify APNs HTTP/2 headers (apns-topic .voip, apns-push-type voip) & 410 token invalidation
    const apnsRequests = [];
    const mockConnectFn = (host) => {
      assert.equal(host, "https://api.sandbox.push.apple.com");
      const client = new EventEmitter();
      client.close = () => {};
      client.request = (headers) => {
        const req = new EventEmitter();
        let body = "";
        req.setTimeout = () => {};
        req.setEncoding = () => {};
        req.end = (chunk) => {
          body = chunk;
          apnsRequests.push({ headers, body: JSON.parse(body) });
          const isBad = String(headers[":path"]).includes("expired-token");
          setImmediate(() => {
            req.emit("response", { ":status": isBad ? 410 : 200 });
            if (isBad) req.emit("data", JSON.stringify({ reason: "Unregistered" }));
            req.emit("end");
          });
        };
        return req;
      };
      return client;
    };

    const apnsRes = await VoipPushService.sendApnsVoipBatch(
      [
        { id: "tok-1", token: "good-voip-token-12345", appBundleId: "vn.picare.office" },
        { id: "tok-2", token: "expired-token-99999", appBundleId: "vn.picare.office" },
      ],
      {
        callId: "call-voip-1",
        conversationId: CONV_DM_1,
        mediaType: "video",
        scope: "private",
        callerId: USER_A,
        callerName: "An Nguyen",
      },
      { connectFn: mockConnectFn },
    );

    assert.equal(apnsRes.sent, 1);
    assert.deepEqual(apnsRes.invalidTokenIds, ["tok-2"]);
    assert.equal(apnsRequests[0].headers["apns-topic"], "vn.picare.office.voip");
    assert.equal(apnsRequests[0].headers["apns-push-type"], "voip");
    assert.equal(apnsRequests[0].headers["apns-priority"], "10");
    assert.equal(apnsRequests[0].body.call.hasVideo, true);

    // 2b. Verify direct APNs Alert batch headers (`apns-push-type: alert`, strip `.voip` topic)
    const alertRequests = [];
    const mockAlertConnectFn = (host) => {
      assert.equal(host, "https://api.sandbox.push.apple.com");
      const client = new EventEmitter();
      client.close = () => {};
      client.request = (headers) => {
        const req = new EventEmitter();
        req.setTimeout = () => {};
        req.setEncoding = () => {};
        req.end = (chunk) => {
          alertRequests.push({ headers, body: JSON.parse(chunk) });
          setImmediate(() => {
            req.emit("response", { ":status": 200 });
            req.emit("end");
          });
        };
        return req;
      };
      return client;
    };
    const alertRes = await VoipPushService.sendApnsAlertBatch(
      [
        {
          tokenId: "alert-tok-1",
          token: "good-alert-token-12345",
          appBundleId: "vn.picare.office",
          title: "Picare Office",
          body: "Kiểm tra APNs IPv4",
          sound: "chat_notification_sound_mobile.wav",
          priority: "high",
          data: { domain: "task" },
        },
      ],
      { connectFn: mockAlertConnectFn },
    );
    assert.equal(alertRes.sent, 1);
    assert.equal(alertRequests[0].headers["apns-topic"], "vn.picare.office");
    assert.equal(alertRequests[0].headers["apns-push-type"], "alert");
    assert.equal(alertRequests[0].headers["apns-priority"], "10");
    assert.equal(alertRequests[0].body.aps.alert.title, "Picare Office");

    // 3. Verify FCM HTTP v1 OAuth2 + high-priority data-only Android call wakeup
    const fcmCalls = [];
    const mockFetchFn = async (url, init) => {
      if (String(url).includes("oauth2.googleapis.com")) {
        return {
          ok: true,
          status: 200,
          json: async () => ({ access_token: "mock-fcm-access", expires_in: 3600 }),
        };
      }
      const parsed = JSON.parse(init.body);
      fcmCalls.push({ url, parsed });
      const isGone = parsed.message.token === "fcm-dead";
      return {
        ok: !isGone,
        status: isGone ? 404 : 200,
        json: async () =>
          isGone ? { error: { details: [{ errorCode: "UNREGISTERED" }] } } : { name: "ok" },
      };
    };

    const fcmRes = await VoipPushService.sendFcmCallBatch(
      [
        { id: "fcm-1", token: "fcm-alive" },
        { id: "fcm-2", token: "fcm-dead" },
      ],
      {
        callId: "call-voip-1",
        conversationId: CONV_DM_1,
        mediaType: "video",
        scope: "private",
        callerId: USER_A,
        callerName: "An Nguyen",
      },
      { fetchFn: mockFetchFn },
    );
    assert.equal(fcmRes.sent, 1);
    assert.deepEqual(fcmRes.invalidTokenIds, ["fcm-2"]);
    assert.equal(fcmCalls[0].parsed.message.android.priority, "HIGH");
    assert.equal(fcmCalls[0].parsed.message.data.type, "incoming_call");
    assert.equal(fcmCalls[0].parsed.message.data.hasVideo, "1");

    // 4. Verify PushNotificationService.sendIncomingCallPush deduplicates Android Expo fallback when FCM exists
    const origSendApns = VoipPushService.sendApnsVoipBatch;
    const origSendFcm = VoipPushService.sendFcmCallBatch;
    const origSendExpo = PushNotificationService.sendExpoPushBatch;
    const routed = { apns: 0, fcm: 0, expo: 0 };
    const deactivated = [];
    try {
      UserPushToken.findAll = async () => [
        { id: "r1", userId: USER_B, deviceId: "dev-ios", platform: "ios", tokenType: "apns_voip", token: "t-ios" },
        { id: "r2", userId: USER_B, deviceId: "dev-and-1", platform: "android", tokenType: "fcm", token: "t-fcm" },
        { id: "r3", userId: USER_B, deviceId: "dev-and-1", platform: "android", tokenType: "expo", token: "ExponentPushToken[same-dev]" },
        { id: "r4", userId: USER_B, deviceId: "dev-and-2", platform: "android", tokenType: "expo", token: "ExponentPushToken[other-dev]" },
      ];
      UserPushToken.update = async (vals, opts) => {
        deactivated.push({ vals, opts });
        return [1];
      };
      VoipPushService.sendApnsVoipBatch = async (rows) => {
        routed.apns = rows.length;
        return { sent: rows.length, skipped: 0, invalidTokenIds: ["r1"] };
      };
      VoipPushService.sendFcmCallBatch = async (rows) => {
        routed.fcm = rows.length;
        return { sent: rows.length, skipped: 0, invalidTokenIds: [] };
      };
      PushNotificationService.sendExpoPushBatch = async (entries) => {
        routed.expo = entries.length;
      };

      const summary = await PushNotificationService.sendIncomingCallPush({
        callId: "call-voip-2",
        conversationId: CONV_DM_1,
        mediaType: "audio",
        scope: "private",
        callerId: USER_A,
        callerName: "An Nguyen",
        calleeIds: [USER_B],
      });
      assert.equal(routed.apns, 1);
      assert.equal(routed.fcm, 1);
      assert.equal(routed.expo, 1); // dev-and-1 skipped because direct FCM already covers it!
      assert.equal(summary.apns, 1);
      assert.equal(deactivated.length, 1);
    } finally {
      VoipPushService.sendApnsVoipBatch = origSendApns;
      VoipPushService.sendFcmCallBatch = origSendFcm;
      PushNotificationService.sendExpoPushBatch = origSendExpo;
    }
  } finally {
    UserPushToken.findAll = origFindAll;
    UserPushToken.update = origUpdate;
    VoipPushService._resetCachesForTest();
    for (const [k, v] of Object.entries(savedEnv)) {
      if (v === undefined) delete process.env[k];
      else process.env[k] = v;
    }
    if (prevPushCache) {
      require.cache[pushServicePath] = prevPushCache;
    }
  }
});

test("CallService emits structured chat call log messages on finalize (ended, missed, cancelled)", async () => {
  resetFixture();

  // 1. Answered call -> ended call log message
  const started = await CallService.startCall({
    conversationId: CONV_DM_1,
    initiatorId: USER_A,
    mediaType: "video",
  });
  await CallService.acceptCall({ callId: started.call.callId, userId: USER_B });
  await CallService.endCall({ callId: started.call.callId, userId: USER_A });

  assert.equal(callLogMessages.length, 1);
  assert.equal(callLogMessages[0].conversationId, CONV_DM_1);
  assert.equal(callLogMessages[0].callLog.status, "ended");
  assert.equal(callLogMessages[0].callLog.mediaType, "video");
  assert.equal(callLogMessages[0].callLog.initiatorId, USER_A);

  // 2. Ring timeout -> missed call log message
  callLogMessages.length = 0;
  const missed = await CallService.startCall({
    conversationId: CONV_DM_1,
    initiatorId: USER_A,
    mediaType: "audio",
  });
  await CallService.handleRingTimeout(missed.call.callId);

  assert.equal(callLogMessages.length, 1);
  assert.equal(callLogMessages[0].callLog.status, "missed");
  assert.equal(callLogMessages[0].callLog.mediaType, "audio");
  assert.equal(callLogMessages[0].callLog.durationSeconds, 0);
});
