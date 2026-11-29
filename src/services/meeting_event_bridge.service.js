"use strict";

const Redis = require("ioredis");
const config = require("../config/app.config");
const PushNotificationService = require("./push_notification.service");

const MEETINGS_REDIS_CHANNEL = "sse:meetings";

const ALLOWED_MEETING_EVENTS = new Set([
  "meeting_created",
  "meeting_invited",
  "meeting_participant_joined",
  "meeting_participant_left",
  "meeting_media_updated",
  "meeting_moderation_updated",
  "meeting_message",
  "meeting_expiring_soon",
  "meeting_ended",
]);

/**
 * Bridges real-time Meeting events published by `Picare-Office-Server` onto the shared
 * Redis Event Bus (`sse:meetings`) straight into `Picare_Core_Server`'s Socket.IO rooms
 * (`user:{userId}`) for <30ms mobile/web delivery AND dispatches high-priority remote
 * push notifications (`PICARE_MEETING_INVITE`) to backgrounded devices.
 */
function subscribeToMeetingEvents(socketService) {
  const eventBusCfg = config.eventBusRedis || config.redis || {};
  const subscriber = new Redis({
    host: eventBusCfg.host || "localhost",
    port: Number(eventBusCfg.port) || 6379,
    password: eventBusCfg.password || undefined,
    maxRetriesPerRequest: null,
    enableReadyCheck: false,
    retryStrategy: (times) => Math.min(times * 100, 3000),
  });

  subscriber.on("error", (err) => {
    console.warn("[MEETING_BRIDGE]: Redis subscriber error:", err.message);
  });

  subscriber.on("ready", () => {
    subscriber.subscribe(MEETINGS_REDIS_CHANNEL).catch((err) => {
      console.warn("[MEETING_BRIDGE]: Subscribe error:", err.message);
    });
  });

  subscriber.on("message", (channel, rawMessage) => {
    if (channel !== MEETINGS_REDIS_CHANNEL) return;
    let envelope;
    try {
      envelope = JSON.parse(rawMessage);
    } catch {
      return;
    }

    const eventName = String(envelope?.event || "").trim();
    if (!ALLOWED_MEETING_EVENTS.has(eventName)) return;

    const data = envelope?.data || {};
    const targetUserIds = Array.isArray(envelope?.targetUserIds)
      ? envelope.targetUserIds.map((u) => String(u)).filter(Boolean)
      : Array.isArray(data?.targetUserIds)
        ? data.targetUserIds.map((u) => String(u)).filter(Boolean)
        : [];

    if (targetUserIds.length === 0) return;

    // 1. Instant <30ms Socket.IO delivery to all connected mobile & web sessions
    if (socketService && typeof socketService.emitToUsers === "function") {
      socketService.emitToUsers(targetUserIds, eventName, data);
    }

    // 2. High-priority remote OS push for mid-meeting invites & instant meetings (backgrounded devices)
    if (
      eventName === "meeting_invited" ||
      (eventName === "meeting_created" && data.scheduleType === "INSTANT")
    ) {
      const excludeUserId = String(
        data.inviterUserId || data.hostUserId || "",
      ).trim();
      const pushRecipients = excludeUserId
        ? targetUserIds.filter((uid) => uid !== excludeUserId)
        : targetUserIds;

      if (pushRecipients.length > 0) {
        void PushNotificationService.sendMeetingInvitePush({
          targetUserIds: pushRecipients,
          meetingId: data.meetingId,
          meetingCode: data.code || "",
          timeRange: data.timeRange || "",
          participantCount: Number(data.participantCount || 1),
          title: data.title || "Cuộc họp trực tuyến",
          inviterName: data.inviterName || data.hostName || "Đồng nghiệp",
          inviterAvatarUrl: data.inviterAvatarUrl || null,
          isDirectInvite: eventName === "meeting_invited",
        }).catch((err) => {
          console.warn("[MEETING_BRIDGE]: Push dispatch error:", err.message);
        });
      }
    }
  });

  subscriber.subscribe(MEETINGS_REDIS_CHANNEL).catch(() => {});
  return subscriber;
}

module.exports = {
  MEETINGS_REDIS_CHANNEL,
  subscribeToMeetingEvents,
};
