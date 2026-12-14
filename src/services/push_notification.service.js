"use strict";

const { Op } = require("sequelize");
const UserPushToken = require("../models/user_push_token.model");
const VoipPushService = require("./voip_push.service");
const { isWithinQuietHours } = require("../common/constants/settings.constants");
const { toPublicConversationId } = require("../common/chat_constants");

/**
 * Pure decision helper evaluating whether a user's notification settings permit a chat push
 * and whether lock-screen preview / sound should be suppressed.
 */
function evaluateChatPushPreference(
  settings,
  { isGroup = false, isMentioned = false, now = new Date() } = {},
) {
  const notif = settings?.notificationPreferences;
  if (!notif) {
    return { allowed: true, hidePreview: false, soundEnabled: true };
  }
  if (notif.pushEnabled === false) {
    return { allowed: false, hidePreview: false, soundEnabled: false };
  }
  if (isWithinQuietHours(notif.quietHours, now)) {
    return { allowed: false, hidePreview: false, soundEnabled: false };
  }
  const channels = notif.channels || {};
  if (!isGroup && channels.chatDirect === false) {
    return { allowed: false, hidePreview: false, soundEnabled: false };
  }
  if (isGroup && channels.chatGroup === false) {
    return { allowed: false, hidePreview: false, soundEnabled: false };
  }
  if (isGroup && channels.chatMentionsOnlyInGroup === true && !isMentioned) {
    return { allowed: false, hidePreview: false, soundEnabled: false };
  }
  return {
    allowed: true,
    hidePreview: notif.showMessagePreview === false,
    soundEnabled: notif.soundEnabled !== false,
  };
}

const EXPO_PUSH_ENDPOINT = "https://exp.host/--/api/v2/push/send";
const EXPO_PUSH_BATCH_SIZE = 100;
const SINGLE_LINE_MAX_CHARS = 30;
const TWO_LINE_TOTAL_MAX_CHARS = 62;

function truncateCleanly(text, limit, forceEllipsis = false) {
  const chars = Array.from(String(text || "").trim());
  if (chars.length <= limit && !forceEllipsis) {
    return chars.join("");
  }

  const maxBody = Math.max(1, limit - 1);
  if (chars.length <= maxBody) {
    return `${chars.join("").replace(/…+$/, "").trimEnd()}…`;
  }

  const slice = chars.slice(0, maxBody).join("");
  const lastSpace = slice.lastIndexOf(" ");
  const clean =
    lastSpace >= Math.floor(maxBody * 0.55) ? slice.slice(0, lastSpace) : slice;
  return `${clean.replace(/…+$/, "").trimEnd()}…`;
}

/**
 * Universal 2-line clamp rule shared between Mobile & Server so remote push
 * notifications NEVER overflow past 2 visual lines on iPhone / Android banners.
 */
function formatNotificationBody(rawBody) {
  const paragraphs = String(rawBody || "")
    .replace(/\r\n?/g, "\n")
    .split("\n")
    .map((segment) => segment.replace(/[ \t]+/g, " ").trim())
    .filter((segment) => segment.length > 0);

  if (paragraphs.length === 0) {
    return "Tin nhắn mới";
  }

  if (paragraphs.length === 1) {
    return truncateCleanly(paragraphs[0], TWO_LINE_TOTAL_MAX_CHARS, false);
  }

  const line1 = truncateCleanly(paragraphs[0], SINGLE_LINE_MAX_CHARS, false);
  const line2 = truncateCleanly(
    paragraphs[1],
    SINGLE_LINE_MAX_CHARS,
    paragraphs.length > 2,
  );
  return `${line1}\n${line2}`;
}

function buildChatPushPreview(message, conversation) {
  if (conversation?.isSecure) {
    return "Bạn có tin nhắn bảo mật mới";
  }
  if (!message) {
    return "Tin nhắn mới";
  }

  const text = typeof message.content === "string" ? message.content.trim() : "";
  if (text) {
    return formatNotificationBody(text);
  }

  if (message.type === "sticker" || message.metadata?.sticker) {
    return "Đã gửi một nhãn dán";
  }
  if (message.type === "call" || message.metadata?.callLog) {
    const cl = message.metadata?.callLog || {};
    const isVideo = cl.mediaType === "video";
    if (cl.status === "missed") {
      return isVideo ? "Cuộc gọi video nhỡ" : "Cuộc gọi nhỡ";
    }
    return isVideo ? "Cuộc gọi video" : "Cuộc gọi thoại";
  }
  if (message.type === "voice" || message.metadata?.voice) {
    return "Đã gửi tin nhắn thoại";
  }
  if (message.type === "entity_card" || message.metadata?.entityCard) {
    const title = message.metadata?.entityCard?.title;
    return formatNotificationBody(title ? `Đã chia sẻ: ${title}` : "Đã gửi một thẻ nghiệp vụ");
  }
  if (Array.isArray(message.attachments) && message.attachments.length > 0) {
    const hasVideo = message.attachments.some(
      (att) =>
        String(att.fileType || "").toLowerCase() === "video" ||
        String(att.mimeType || "").toLowerCase().startsWith("video/"),
    );
    const hasImage = message.attachments.some(
      (att) =>
        String(att.fileType || "").toLowerCase() === "image" ||
        String(att.mimeType || "").toLowerCase().startsWith("image/"),
    );
    if (hasVideo) return "Đã gửi một video";
    if (hasImage) {
      return message.attachments.length > 1
        ? `Đã gửi ${message.attachments.length} hình ảnh`
        : "Đã gửi một hình ảnh";
    }
    return "Đã gửi tệp đính kèm";
  }

  return "Tin nhắn mới";
}

function detectTokenType(token, providedType) {
  if (providedType && ["expo", "apns", "apns_voip", "fcm"].includes(providedType)) {
    return providedType;
  }
  if (
    typeof token === "string" &&
    (token.startsWith("ExponentPushToken[") || token.startsWith("ExpoPushToken["))
  ) {
    return "expo";
  }
  return "apns";
}

class PushNotificationService {
  /**
   * Đăng ký / làm mới Push Token cho thiết bị của user.
   */
  static async registerToken(
    userId,
    { token, deviceId, platform, tokenType, appBundleId } = {},
  ) {
    const cleanToken = String(token || "").trim();
    const cleanDeviceId = String(deviceId || "").trim();
    const cleanPlatform = String(platform || "").toLowerCase().trim();
    const resolvedType = detectTokenType(cleanToken, tokenType);
    const resolvedBundle = String(appBundleId || "vn.picare.office").trim();

    if (!cleanToken || !cleanDeviceId || !["ios", "android"].includes(cleanPlatform)) {
      throw new Error("Thông tin push token không hợp lệ");
    }

    // Nếu token đã tồn tại (kể cả vừa đổi tài khoản trên cùng 1 máy) -> cập nhật chủ sở hữu mới
    const existingByToken = await UserPushToken.findOne({
      where: { token: cleanToken },
    });

    if (existingByToken) {
      await existingByToken.update({
        userId,
        deviceId: cleanDeviceId,
        platform: cleanPlatform,
        tokenType: resolvedType,
        appBundleId: resolvedBundle,
        isActive: true,
        lastSeenAt: new Date(),
      });
      return existingByToken;
    }

    // Vô hiệu hóa token cùng thiết bị trước khi gắn token mới (tránh trùng expo + apns trên cùng 1 máy iOS,
    // nhưng luôn giữ nguyên kênh apns_voip độc lập).
    await UserPushToken.update(
      { isActive: false },
      {
        where: {
          userId,
          deviceId: cleanDeviceId,
          platform: cleanPlatform,
          tokenType:
            resolvedType === "apns_voip"
              ? "apns_voip"
              : { [Op.in]: ["expo", "apns", "fcm"] },
          isActive: true,
        },
      },
    );

    return UserPushToken.create({
      userId,
      deviceId: cleanDeviceId,
      platform: cleanPlatform,
      tokenType: resolvedType,
      token: cleanToken,
      appBundleId: resolvedBundle,
      isActive: true,
      lastSeenAt: new Date(),
    });
  }

  /**
   * Hủy đăng ký Push Token khi user đăng xuất khỏi thiết bị.
   */
  static async unregisterToken(userId, { token, deviceId } = {}) {
    const cleanToken = String(token || "").trim();
    const cleanDeviceId = String(deviceId || "").trim();

    if (!cleanToken && !cleanDeviceId) {
      return { removedCount: 0 };
    }

    const where = { userId };
    if (cleanToken && cleanDeviceId) {
      where[Op.or] = [{ token: cleanToken }, { deviceId: cleanDeviceId }];
    } else if (cleanToken) {
      where.token = cleanToken;
    } else if (cleanDeviceId) {
      where.deviceId = cleanDeviceId;
    }

    const [affected] = await UserPushToken.update(
      { isActive: false },
      { where },
    );

    return { removedCount: affected };
  }

  /**
   * Liệt kê các thiết bị đang hoạt động của user (phục vụ kiểm tra / debug).
   */
  static async listUserTokens(userId) {
    return UserPushToken.findAll({
      where: { userId, isActive: true },
      order: [["lastSeenAt", "DESC"]],
    });
  }

  /**
   * Liệt kê danh sách token đủ điều kiện đánh thức cuộc gọi đến (iOS `apns_voip` + Android `fcm` / `expo`).
   * Phục vụ tầng VoIP Push (APNs VoIP HTTP/2 + FCM high-priority data message) ở Mốc 3.
   */
  static async listUserVoipTokens(userIds = []) {
    const cleanIds = Array.from(
      new Set((userIds || []).map((id) => String(id || "").trim()).filter(Boolean)),
    );
    if (cleanIds.length === 0) return [];
    return UserPushToken.findAll({
      where: {
        userId: { [Op.in]: cleanIds },
        isActive: true,
        [Op.or]: [
          { platform: "ios", tokenType: "apns_voip" },
          { platform: "android", tokenType: { [Op.in]: ["fcm", "expo"] } },
        ],
      },
      attributes: ["id", "userId", "deviceId", "platform", "tokenType", "token", "appBundleId"],
      order: [["lastSeenAt", "DESC"]],
    });
  }

  /**
   * Bắn Remote Push đánh thức cuộc gọi đến (khi app bị tắt / khóa màn hình):
   * - iOS: APNs HTTP/2 PushKit VoIP (`tokenType: "apns_voip"`, `apns-push-type: voip`)
   * - Android: FCM HTTP v1 high-priority data message (`tokenType: "fcm"`) hoặc Expo Push fallback (`tokenType: "expo"`)
   */
  static async sendIncomingCallPush({
    callId,
    conversationId,
    mediaType = "audio",
    scope = "private",
    callerId,
    callerName,
    callerAvatarUrl = null,
    calleeIds = [],
  }) {
    try {
      const targetUserIds = Array.from(
        new Set(
          (calleeIds || [])
            .map((id) => String(id || "").trim())
            .filter((id) => id && id !== String(callerId || "")),
        ),
      );
      if (!callId || targetUserIds.length === 0) {
        return { apns: 0, fcm: 0, expo: 0 };
      }

      // Respect user push / incomingCalls preferences
      const UserSettingsService = require("./user_settings.service");
      const settingsMap =
        await UserSettingsService.getEffectiveSettingsBatch(targetUserIds);
      const allowedCalleeIds = targetUserIds.filter((uid) => {
        const notif = settingsMap.get(uid)?.notificationPreferences;
        if (!notif) return true;
        if (notif.pushEnabled === false) return false;
        if (notif.channels?.incomingCalls === false) return false;
        return true;
      });
      if (allowedCalleeIds.length === 0) {
        return { apns: 0, fcm: 0, expo: 0 };
      }

      const tokens = await this.listUserVoipTokens(allowedCalleeIds);
      if (tokens.length === 0) {
        return { apns: 0, fcm: 0, expo: 0 };
      }

      // Skip remote OS push for any mobile platform where the callee currently has an
      // active foreground Socket.IO session (they already receive `call:incoming` in-app
      // and must NEVER see an OS notification while inside the app).
      let socketService = null;
      try {
        socketService = require("./socket.service");
      } catch {
        socketService = null;
      }

      const isUserPlatformInForeground = (userId, platform) => {
        if (
          !socketService ||
          typeof socketService.getForegroundMobilePlatforms !== "function"
        ) {
          return false;
        }
        return socketService.getForegroundMobilePlatforms(userId).has(platform);
      };

      const apnsVoipRows = [];
      const fcmRows = [];
      const androidFcmDeviceKeys = new Set();

      for (const row of tokens) {
        if (isUserPlatformInForeground(row.userId, row.platform)) {
          continue;
        }
        if (row.platform === "ios" && row.tokenType === "apns_voip") {
          apnsVoipRows.push(row);
        } else if (row.platform === "android" && row.tokenType === "fcm") {
          fcmRows.push(row);
          androidFcmDeviceKeys.add(`${row.userId}:${row.deviceId}`);
        }
      }

      const isVideo = mediaType === "video";
      const safeCallerName = String(callerName || "").trim() || "Đồng nghiệp Picare";

      // Fallback Android Expo push only for devices that do not already have a direct FCM token
      const androidExpoEntries = [];
      for (const row of tokens) {
        if (row.platform === "android" && row.tokenType === "expo") {
          if (isUserPlatformInForeground(row.userId, row.platform)) {
            continue;
          }
          const deviceKey = `${row.userId}:${row.deviceId}`;
          if (androidFcmDeviceKeys.has(deviceKey)) continue;
          androidExpoEntries.push({
            tokenId: row.id,
            payload: {
              to: row.token,
              title: safeCallerName,
              body: isVideo
                ? "Cuộc gọi video đến • Picare Office"
                : "Cuộc gọi thoại đến • Picare Office",
              sound: "default",
              channelId: "picare_calls_incoming_aurora_v2",
              categoryId: "PICARE_INCOMING_CALL",
              priority: "high",
              ttl: 35,
              data: {
                domain: "call",
                type: "incoming_call",
                callId: String(callId),
                conversationId: String(conversationId || ""),
                callerId: String(callerId || ""),
                callerName: safeCallerName,
                callerAvatarUrl: callerAvatarUrl || "",
                mediaType: isVideo ? "video" : "audio",
                hasVideo: isVideo ? "1" : "0",
                scope: scope === "group" ? "group" : "private",
              },
            },
          });
        }
      }

      const callInfo = {
        callId,
        conversationId,
        mediaType: isVideo ? "video" : "audio",
        scope,
        callerId,
        callerName: safeCallerName,
        callerAvatarUrl,
      };

      const [apnsRes, fcmRes] = await Promise.all([
        VoipPushService.sendApnsVoipBatch(apnsVoipRows, callInfo),
        VoipPushService.sendFcmCallBatch(fcmRows, callInfo),
      ]);

      if (androidExpoEntries.length > 0) {
        await this.sendExpoPushBatch(androidExpoEntries);
      }

      const invalidIds = [
        ...(apnsRes.invalidTokenIds || []),
        ...(fcmRes.invalidTokenIds || []),
      ];
      if (invalidIds.length > 0) {
        await UserPushToken.update(
          { isActive: false },
          { where: { id: { [Op.in]: invalidIds } } },
        );
      }

      return {
        apns: apnsRes.sent || 0,
        fcm: fcmRes.sent || 0,
        expo: androidExpoEntries.length,
      };
    } catch (error) {
      console.error("[VOIP_PUSH_DISPATCH_ERROR]:", error?.message || error);
      return { apns: 0, fcm: 0, expo: 0 };
    }
  }

  /**
   * Bắn Remote Push Notification khi có tin nhắn chat mới.
   * - Tự loại trừ người gửi (`senderId`) và các thành viên đã tắt thông báo (`isMuted`).
   * - Giữ đúng chuẩn UI: Title = Tên thành viên, Subtitle = Tên nhóm (nếu là nhóm),
   *   Body cắt tối đa 2 dòng, `threadId` gom stack theo từng phòng.
   */
  static async dispatchChatMessagePush({
    conversation,
    message,
    members = [],
    senderId,
  }) {
    try {
      if (!conversation || !message) return;

      // Never spam OS push for system logs (member joined/left/renamed) or non-missed call logs
      if (message.type === "system") return;
      if (message.type === "call" || message.metadata?.callLog) {
        const callStatus = String(message.metadata?.callLog?.status || "").toLowerCase();
        if (callStatus && callStatus !== "missed" && callStatus !== "cancelled") {
          return;
        }
      }

      const senderKey = String(senderId || "").trim();
      const recipientUserIds = members
        .filter(
          (m) =>
            m &&
            m.userId &&
            String(m.userId).trim() !== senderKey &&
            !m.isMuted,
        )
        .map((m) => String(m.userId).trim());

      if (recipientUserIds.length === 0) return;

      const isGroup = conversation.type === "group";
      const rawMentions = Array.isArray(message.metadata?.mentions)
        ? message.metadata.mentions
        : [];
      const mentionedIds = new Set(
        rawMentions
          .map((m) => (typeof m === "string" ? m : m?.userId || m?.id))
          .filter(Boolean)
          .map(String),
      );
      const mentionsEveryone =
        mentionedIds.has("all") ||
        mentionedIds.has("@all") ||
        (typeof message.content === "string" &&
          /@all\b/i.test(message.content));

      const UserSettingsService = require("./user_settings.service");
      const settingsMap =
        await UserSettingsService.getEffectiveSettingsBatch(recipientUserIds);
      const now = new Date();
      const decisionByUser = new Map();
      const allowedRecipientIds = [];

      for (const uid of recipientUserIds) {
        const decision = evaluateChatPushPreference(settingsMap.get(uid), {
          isGroup,
          isMentioned: mentionsEveryone || mentionedIds.has(uid),
          now,
        });
        if (decision.allowed) {
          decisionByUser.set(uid, decision);
          allowedRecipientIds.push(uid);
        }
      }

      if (allowedRecipientIds.length === 0) return;

      const tokens = await UserPushToken.findAll({
        where: {
          userId: { [Op.in]: allowedRecipientIds },
          isActive: true,
          tokenType: { [Op.ne]: "apns_voip" },
        },
        attributes: ["id", "userId", "platform", "tokenType", "token", "appBundleId"],
      });

      if (tokens.length === 0) return;

      const publicConvId = toPublicConversationId(conversation.id);
      const threadId = `picare:chat:${publicConvId}`;
      const senderName =
        String(message.sender?.name || "").trim() || "Đồng nghiệp Picare";
      const groupName = isGroup
        ? String(conversation.name || "").trim() || "Nhóm trò chuyện"
        : null;
      const defaultBody = buildChatPushPreview(message, conversation);

      const expoMessages = [];
      const directApnsTokens = [];
      const directFcmTokens = [];

      // Skip remote OS push for any mobile platform where the recipient currently has an
      // active foreground app Socket.IO session (prevents duplicate OS banner on top of
      // Picare's custom in-app Dynamic Island / Obsidian UI, including stale Expo Go tokens).
      let socketService = null;
      try {
        socketService = require("./socket.service");
      } catch {
        socketService = null;
      }

      for (const row of tokens) {
        if (
          socketService &&
          typeof socketService.getForegroundMobilePlatforms === "function"
        ) {
          const activePlatforms = socketService.getForegroundMobilePlatforms(
            row.userId,
          );
          if (activePlatforms.has(row.platform)) {
            continue;
          }
        }
        const userDecision = decisionByUser.get(String(row.userId)) || {
          hidePreview: false,
          soundEnabled: true,
        };
        const resolvedBody = userDecision.hidePreview
          ? "Bạn có tin nhắn mới"
          : defaultBody;

        const chatData = {
          domain: "chat",
          conversationId: publicConvId,
          threadId,
          senderId: String(senderId || ""),
          senderName,
          isGroup: isGroup ? "1" : "0",
          groupName: groupName || "",
          messageId: String(message.id || ""),
          hidePreview: userDecision.hidePreview ? "1" : "0",
        };
        const resolvedSound = userDecision.soundEnabled
          ? row.platform === "ios"
            ? "chat_notification_sound_mobile.wav"
            : "default"
          : undefined;

        if (row.tokenType === "expo") {
          expoMessages.push({
            tokenId: row.id,
            payload: {
              to: row.token,
              title: senderName,
              ...(groupName ? { subtitle: groupName } : {}),
              body: resolvedBody,
              ...(resolvedSound ? { sound: resolvedSound } : {}),
              channelId: userDecision.soundEnabled
                ? "picare_chat_messages_v2"
                : "picare_chat_silent_v2",
              categoryId: "PICARE_CHAT_MESSAGE",
              priority: "high",
              mutableContent: true,
              data: chatData,
            },
          });
        } else if (row.tokenType === "apns") {
          directApnsTokens.push({
            tokenId: row.id,
            token: row.token,
            appBundleId: row.appBundleId || "vn.picare.office",
            title: senderName,
            ...(groupName ? { subtitle: groupName } : {}),
            body: resolvedBody,
            ...(resolvedSound ? { sound: resolvedSound } : {}),
            categoryId: "PICARE_CHAT_MESSAGE",
            threadId,
            interruptionLevel: "active",
            priority: "high",
            mutableContent: true,
            data: chatData,
          });
        } else if (row.tokenType === "fcm") {
          directFcmTokens.push(row);
        }
      }

      if (expoMessages.length > 0) {
        await this.sendExpoPushBatch(expoMessages);
      }

      if (directApnsTokens.length > 0) {
        await this.sendDirectApnsAlertBatch(directApnsTokens);
      }

      if (directFcmTokens.length > 0 && !process.env.FCM_SERVICE_ACCOUNT_JSON) {
        console.log(
          `[PUSH]: Skipping ${directFcmTokens.length} direct FCM token(s) — Phase 2 FCM_SERVICE_ACCOUNT_JSON not configured yet.`,
        );
      }
    } catch (error) {
      console.error("[PUSH_DISPATCH_ERROR]:", error?.message || error);
    }
  }

  /**
   * High-priority remote push notification for Meeting Invites (`PICARE_MEETING_INVITE`)
   * with instant "Tham gia ngay" action category on iOS & Android.
   * Skips platforms where the recipient already has an active foreground Socket.IO session
   * (foreground renders Picare's priority Dynamic Island / Obsidian banner immediately).
   */
  static async sendMeetingInvitePush({
    targetUserIds = [],
    meetingId,
    meetingCode = "",
    timeRange = "",
    participantCount = 1,
    inviterName = "Đồng nghiệp",
    inviterAvatarUrl = null,
    isDirectInvite = true,
  }) {
    try {
      const cleanIds = [...new Set(targetUserIds.map(String).filter(Boolean))];
      if (!meetingId || cleanIds.length === 0) return;

      const UserSettingsService = require("./user_settings.service");
      const settingsMap =
        await UserSettingsService.getEffectiveSettingsBatch(cleanIds);
      const now = new Date();
      const soundByUser = new Map();
      const allowedIds = [];
      for (const uid of cleanIds) {
        const notif = settingsMap.get(uid)?.notificationPreferences;
        if (notif?.pushEnabled === false) continue;
        if (!isDirectInvite && isWithinQuietHours(notif?.quietHours, now)) {
          continue;
        }
        soundByUser.set(uid, notif?.soundEnabled !== false);
        allowedIds.push(uid);
      }
      if (allowedIds.length === 0) return;

      const tokens = await UserPushToken.findAll({
        where: {
          userId: { [Op.in]: allowedIds },
          isActive: true,
          tokenType: { [Op.in]: ["expo", "apns", "fcm"] },
        },
        attributes: ["id", "userId", "platform", "tokenType", "token", "appBundleId"],
      });
      if (tokens.length === 0) return;

      let socketService = null;
      try {
        socketService = require("./socket.service");
      } catch {
        socketService = null;
      }

      const pushTitle = isDirectInvite
        ? "Lời mời tham gia cuộc họp"
        : "Cuộc họp mới đang diễn ra";
      const metaParts = [];
      if (meetingCode) metaParts.push(String(meetingCode));
      if (timeRange) metaParts.push(String(timeRange));
      const activeCount = Math.max(1, Number(participantCount || 1));
      metaParts.push(`${activeCount} người`);
      const pushBody = formatNotificationBody(metaParts.join(" - "));
      const threadId = `picare:meeting:${meetingId}`;
      const expoMessages = [];
      const directApnsMessages = [];

      for (const row of tokens) {
        if (
          socketService &&
          typeof socketService.getForegroundMobilePlatforms === "function"
        ) {
          const activePlatforms = socketService.getForegroundMobilePlatforms(
            row.userId,
          );
          if (activePlatforms.has(row.platform)) {
            continue;
          }
        }

        const playSound = soundByUser.get(String(row.userId)) !== false;
        const resolvedSound = playSound
          ? row.platform === "ios"
            ? "chat_notification_sound_mobile.wav"
            : "default"
          : undefined;
        const inviteData = {
          domain: "meeting",
          type: "MEETING_INVITED",
          priority: "urgent",
          meetingId: String(meetingId),
          meetingCode: String(meetingCode || ""),
          timeRange: String(timeRange || ""),
          participantCount: String(activeCount),
          inviterName: String(inviterName || ""),
          inviterAvatarUrl: inviterAvatarUrl ? String(inviterAvatarUrl) : "",
          threadId,
        };

        if (row.tokenType === "expo") {
          expoMessages.push({
            tokenId: row.id,
            payload: {
              to: row.token,
              title: pushTitle,
              body: pushBody,
              ...(resolvedSound ? { sound: resolvedSound } : {}),
              channelId: playSound
                ? "picare_meeting_invites_v1"
                : "picare_chat_silent_v2",
              categoryId: "PICARE_MEETING_INVITE",
              priority: "high",
              interruptionLevel: "time-sensitive",
              mutableContent: true,
              data: inviteData,
            },
          });
        } else if (row.tokenType === "apns") {
          directApnsMessages.push({
            tokenId: row.id,
            token: row.token,
            appBundleId: row.appBundleId || "vn.picare.office",
            title: pushTitle,
            body: pushBody,
            ...(resolvedSound ? { sound: resolvedSound } : {}),
            categoryId: "PICARE_MEETING_INVITE",
            threadId,
            interruptionLevel: "time-sensitive",
            priority: "high",
            mutableContent: true,
            data: inviteData,
          });
        }
      }

      if (expoMessages.length > 0) {
        await this.sendExpoPushBatch(expoMessages);
      }
      if (directApnsMessages.length > 0) {
        await this.sendDirectApnsAlertBatch(directApnsMessages);
      }
    } catch (error) {
      console.error("[MEETING_PUSH_DISPATCH_ERROR]:", error?.message || error);
    }
  }

  /**
   * 15-minute upcoming meeting reminder remote push (`PICARE_MEETING_REMINDER`).
   * Skips platforms where the user already has an active foreground Socket.IO session
   * (foreground renders Picare's native Dynamic Island / Obsidian banner immediately).
   */
  static async sendMeetingReminderPush({
    targetUserIds = [],
    meetingId,
    meetingCode = "",
    timeRange = "",
    title = "Cuộc họp sắp bắt đầu",
    minutesLeft = 15,
  }) {
    try {
      const cleanIds = [...new Set(targetUserIds.map(String).filter(Boolean))];
      if (!meetingId || cleanIds.length === 0) return;

      const UserSettingsService = require("./user_settings.service");
      const settingsMap =
        await UserSettingsService.getEffectiveSettingsBatch(cleanIds);
      const now = new Date();
      const soundByUser = new Map();
      const allowedIds = [];
      for (const uid of cleanIds) {
        const notif = settingsMap.get(uid)?.notificationPreferences;
        if (notif?.pushEnabled === false) continue;
        if (isWithinQuietHours(notif?.quietHours, now)) continue;
        soundByUser.set(uid, notif?.soundEnabled !== false);
        allowedIds.push(uid);
      }
      if (allowedIds.length === 0) return;

      const tokens = await UserPushToken.findAll({
        where: {
          userId: { [Op.in]: allowedIds },
          isActive: true,
          tokenType: { [Op.in]: ["expo", "apns", "fcm"] },
        },
        attributes: ["id", "userId", "platform", "tokenType", "token", "appBundleId"],
      });
      if (tokens.length === 0) return;

      let socketService = null;
      try {
        socketService = require("./socket.service");
      } catch {
        socketService = null;
      }

      const mins = Math.max(1, Number(minutesLeft || 15));
      const pushTitle = "Sắp tới giờ họp";
      const pushBody = formatNotificationBody(
        `Còn ${mins} phút nữa cuộc họp "${title}", vui lòng chuẩn bị`,
      );
      const threadId = `picare:meeting:${meetingId}`;
      const expoMessages = [];
      const directApnsMessages = [];

      for (const row of tokens) {
        if (
          socketService &&
          typeof socketService.getForegroundMobilePlatforms === "function"
        ) {
          const activePlatforms = socketService.getForegroundMobilePlatforms(
            row.userId,
          );
          if (activePlatforms.has(row.platform)) {
            continue;
          }
        }

        const playSound = soundByUser.get(String(row.userId)) !== false;
        const resolvedSound = playSound
          ? row.platform === "ios"
            ? "chat_notification_sound_mobile.wav"
            : "default"
          : undefined;
        const subtitleText =
          meetingCode || timeRange
            ? [meetingCode, timeRange].filter(Boolean).join(" · ")
            : null;
        const reminderData = {
          domain: "meeting",
          type: "MEETING_UPCOMING_SOON",
          priority: "high",
          meetingId: String(meetingId),
          meetingCode: String(meetingCode || ""),
          timeRange: String(timeRange || ""),
          minutesLeft: String(mins),
          title: String(title || ""),
          threadId,
        };

        if (row.tokenType === "expo") {
          expoMessages.push({
            tokenId: row.id,
            payload: {
              to: row.token,
              title: pushTitle,
              ...(subtitleText ? { subtitle: subtitleText } : {}),
              body: pushBody,
              ...(resolvedSound ? { sound: resolvedSound } : {}),
              channelId: playSound
                ? "picare_meeting_invites_v1"
                : "picare_chat_silent_v2",
              priority: "high",
              interruptionLevel: "time-sensitive",
              mutableContent: true,
              data: reminderData,
            },
          });
        } else if (row.tokenType === "apns") {
          directApnsMessages.push({
            tokenId: row.id,
            token: row.token,
            appBundleId: row.appBundleId || "vn.picare.office",
            title: pushTitle,
            ...(subtitleText ? { subtitle: subtitleText } : {}),
            body: pushBody,
            ...(resolvedSound ? { sound: resolvedSound } : {}),
            threadId,
            interruptionLevel: "time-sensitive",
            priority: "high",
            mutableContent: true,
            data: reminderData,
          });
        }
      }

      if (expoMessages.length > 0) {
        await this.sendExpoPushBatch(expoMessages);
      }
      if (directApnsMessages.length > 0) {
        await this.sendDirectApnsAlertBatch(directApnsMessages);
      }
    } catch (error) {
      console.error("[MEETING_REMINDER_PUSH_ERROR]:", error?.message || error);
    }
  }

  /**
   * Unified Remote OS Push dispatcher for Picare Office domains:
   * - Tasks & Projects (`task`)
   * - Calendar & Company Events (`calendar`)
   * - Leave Requests (`leave` / `approval` with `LEAVE_REQUEST_*`)
   * - HR, Recruitment & Interns (`intern`, `hr`, `recruitment`)
   * - Selective Finance Approvals (`approval`: new request for accountant + ready signer turn + ready for treasurer)
   *
   * Automatically respects:
   * - `notificationPreferences.pushEnabled`, `quietHours`, `soundEnabled`, `showMessagePreview`
   * - Active foreground Socket.IO suppression (skips OS push on platforms currently in foreground
   *   so Picare's Dynamic Island / Obsidian banner owns in-app alerts with zero duplicate banners).
   */
  static async sendOfficeNotificationPush({
    targetUserIds = [],
    domain = "system",
    eventType = "SYSTEM",
    notificationId = "",
    title = "Picare Office",
    subtitle = null,
    body = "",
    threadId = "",
    priority = "normal",
    entityId = "",
    entityCode = "",
    mobileRoute = "",
    avatarUrl = null,
    extraData = {},
  }) {
    try {
      const cleanIds = [...new Set((targetUserIds || []).map(String).filter(Boolean))];
      if (cleanIds.length === 0) return { sent: 0 };

      const UserSettingsService = require("./user_settings.service");
      const settingsMap =
        await UserSettingsService.getEffectiveSettingsBatch(cleanIds);
      const now = new Date();
      const decisionByUser = new Map();
      const allowedIds = [];
      const isUrgent = priority === "urgent";

      for (const uid of cleanIds) {
        const notif = settingsMap.get(uid)?.notificationPreferences;
        if (notif?.pushEnabled === false) continue;
        if (!isUrgent && isWithinQuietHours(notif?.quietHours, now)) continue;
        decisionByUser.set(uid, {
          soundEnabled: notif?.soundEnabled !== false,
          hidePreview: notif?.showMessagePreview === false,
        });
        allowedIds.push(uid);
      }

      if (allowedIds.length === 0) return { sent: 0 };

      const tokens = await UserPushToken.findAll({
        where: {
          userId: { [Op.in]: allowedIds },
          isActive: true,
          tokenType: { [Op.in]: ["expo", "apns", "fcm"] },
        },
        attributes: ["id", "userId", "platform", "tokenType", "token", "appBundleId"],
      });
      if (tokens.length === 0) return { sent: 0 };

      let socketService = null;
      try {
        socketService = require("./socket.service");
      } catch {
        socketService = null;
      }

      const safeDomain = String(domain || "system").trim().toLowerCase();
      const safeEventType = String(eventType || "SYSTEM").trim();
      const safeTitle = String(title || "Picare Office").trim().slice(0, 120);
      const safeSubtitle = subtitle ? String(subtitle).trim().slice(0, 120) : null;
      const formattedBody = formatNotificationBody(body || safeTitle);
      const resolvedThreadId =
        String(threadId || "").trim() ||
        (entityId ? `picare:${safeDomain}:${entityId}` : `picare:${safeDomain}`);

      const stringExtraData = {};
      if (extraData && typeof extraData === "object") {
        for (const [k, v] of Object.entries(extraData)) {
          if (v !== undefined && v !== null && String(v).trim() !== "") {
            stringExtraData[k] = String(v);
          }
        }
      }

      const expoMessages = [];
      const directApnsMessages = [];
      for (const row of tokens) {
        if (
          socketService &&
          typeof socketService.getForegroundMobilePlatforms === "function"
        ) {
          const activePlatforms = socketService.getForegroundMobilePlatforms(
            row.userId,
          );
          if (activePlatforms.has(row.platform)) {
            continue;
          }
        }

        const userDecision = decisionByUser.get(String(row.userId)) || {
          soundEnabled: true,
          hidePreview: false,
        };
        const resolvedBody = userDecision.hidePreview
          ? "Bạn có thông báo mới trên Picare Office"
          : formattedBody;
        const resolvedSound = userDecision.soundEnabled
          ? row.platform === "ios"
            ? "chat_notification_sound_mobile.wav"
            : "default"
          : undefined;
        const officeData = {
          ...stringExtraData,
          domain: safeDomain,
          type: safeEventType,
          eventType: safeEventType,
          notificationId: String(notificationId || ""),
          entityId: String(entityId || ""),
          entityCode: String(entityCode || ""),
          mobileRoute: String(mobileRoute || ""),
          threadId: resolvedThreadId,
          priority: String(priority || "normal"),
          ...(avatarUrl ? { avatarUrl: String(avatarUrl) } : {}),
        };

        if (row.tokenType === "expo") {
          expoMessages.push({
            tokenId: row.id,
            payload: {
              to: row.token,
              title: safeTitle,
              ...(safeSubtitle ? { subtitle: safeSubtitle } : {}),
              body: resolvedBody,
              ...(resolvedSound ? { sound: resolvedSound } : {}),
              channelId: !userDecision.soundEnabled
                ? "picare_chat_silent_v2"
                : isUrgent
                  ? "picare_meeting_invites_v1"
                  : "picare_general_v2",
              priority: isUrgent || priority === "high" ? "high" : "default",
              interruptionLevel: isUrgent ? "time-sensitive" : "active",
              mutableContent: true,
              data: officeData,
            },
          });
        } else if (row.tokenType === "apns") {
          directApnsMessages.push({
            tokenId: row.id,
            token: row.token,
            appBundleId: row.appBundleId || "vn.picare.office",
            title: safeTitle,
            ...(safeSubtitle ? { subtitle: safeSubtitle } : {}),
            body: resolvedBody,
            ...(resolvedSound ? { sound: resolvedSound } : {}),
            threadId: resolvedThreadId,
            interruptionLevel: isUrgent ? "time-sensitive" : "active",
            priority: isUrgent || priority === "high" ? "high" : "normal",
            mutableContent: true,
            data: officeData,
          });
        }
      }

      if (expoMessages.length > 0) {
        await this.sendExpoPushBatch(expoMessages);
      }
      if (directApnsMessages.length > 0) {
        await this.sendDirectApnsAlertBatch(directApnsMessages);
      }
      return { sent: expoMessages.length + directApnsMessages.length };
    } catch (error) {
      console.error("[OFFICE_PUSH_DISPATCH_ERROR]:", error?.message || error);
      return { sent: 0 };
    }
  }

  static async sendDirectApnsAlertBatch(entries) {
    if (!Array.isArray(entries) || entries.length === 0) return;
    try {
      const result = await VoipPushService.sendApnsAlertBatch(entries);
      if (result?.invalidTokenIds?.length > 0) {
        await UserPushToken.update(
          { isActive: false },
          { where: { id: { [Op.in]: result.invalidTokenIds } } },
        ).catch(() => {});
      }
    } catch (err) {
      console.warn("[APNS_PUSH]: Direct APNs batch failed:", err?.message || err);
    }
  }

  static async sendExpoPushBatch(entries) {
    if (typeof fetch !== "function") {
      console.warn("[PUSH]: Global fetch unavailable in current Node runtime.");
      return;
    }

    for (let i = 0; i < entries.length; i += EXPO_PUSH_BATCH_SIZE) {
      const chunk = entries.slice(i, i + EXPO_PUSH_BATCH_SIZE);
      const headers = {
        Accept: "application/json",
        "Accept-Encoding": "gzip, deflate",
        "Content-Type": "application/json",
      };
      if (process.env.EXPO_ACCESS_TOKEN) {
        headers.Authorization = `Bearer ${process.env.EXPO_ACCESS_TOKEN}`;
      }

      try {
        const response = await fetch(EXPO_PUSH_ENDPOINT, {
          method: "POST",
          headers,
          body: JSON.stringify(chunk.map((item) => item.payload)),
        });

        if (!response.ok) {
          console.warn(
            `[PUSH]: Expo Push HTTP ${response.status} (${response.statusText})`,
          );
          continue;
        }

        const json = await response.json().catch(() => null);
        const tickets = Array.isArray(json?.data) ? json.data : [];
        const invalidTokenIds = [];

        tickets.forEach((ticket, idx) => {
          if (
            ticket?.status === "error" &&
            ticket?.details?.error === "DeviceNotRegistered"
          ) {
            const target = chunk[idx];
            if (target?.tokenId) {
              invalidTokenIds.push(target.tokenId);
            }
          }
        });

        if (invalidTokenIds.length > 0) {
          await UserPushToken.update(
            { isActive: false },
            { where: { id: { [Op.in]: invalidTokenIds } } },
          );
        }
      } catch (err) {
        console.warn("[PUSH]: Expo Push request failed:", err?.message || err);
      }
    }
  }
}

module.exports = PushNotificationService;
module.exports.formatNotificationBody = formatNotificationBody;
module.exports.evaluateChatPushPreference = evaluateChatPushPreference;
