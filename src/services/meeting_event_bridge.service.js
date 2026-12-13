"use strict";

const Redis = require("ioredis");
const config = require("../config/app.config");
const PushNotificationService = require("./push_notification.service");

const MEETINGS_REDIS_CHANNEL = "sse:meetings";
const USER_NOTIFICATIONS_REDIS_CHANNEL = "sse:user_notifications";

const ALLOWED_MEETING_EVENTS = new Set([
  "meeting_created",
  "meeting_invited",
  "meeting_upcoming_soon",
  "meeting_participant_joined",
  "meeting_participant_left",
  "meeting_media_updated",
  "meeting_moderation_updated",
  "meeting_message",
  "meeting_expiring_soon",
  "meeting_ended",
]);

const ALLOWED_USER_NOTIFICATION_EVENTS = new Set([
  "notification_created",
  "notification_updated",
  "notification_deleted",
  "notification_read",
  "notification_read_all",
  "interview_participant_joined",
  "interview_participant_left",
  "interview_media_updated",
  "interview_message",
  "interview_ended",
  "interview_extended",
]);

/**
 * Bridges real-time Meeting & Unified User Notification events published by `Picare-Office-Server`
 * onto the shared Redis Event Bus (`sse:meetings` & `sse:user_notifications`) straight into
 * `Picare_Core_Server`'s Socket.IO rooms (`user:{userId}`) for <30ms mobile/web delivery
 * AND dispatches high-priority remote push notifications (meeting invites + 15m reminders).
 */
function subscribeToMeetingEvents(socketService) {
  const eventBusCfg =
    config.redis_event_bus || config.eventBusRedis || config.redis || {};
  const subscriber = new Redis({
    host: eventBusCfg.host || "localhost",
    port: Number(eventBusCfg.port) || 6379,
    password: eventBusCfg.password || undefined,
    maxRetriesPerRequest: null,
    enableReadyCheck: false,
    retryStrategy: (times) => Math.min(times * 100, 3000),
  });

  const subscribeAll = () => {
    subscriber
      .subscribe(MEETINGS_REDIS_CHANNEL, USER_NOTIFICATIONS_REDIS_CHANNEL)
      .catch((err) => {
        console.warn("[EVENT_BRIDGE]: Subscribe error:", err.message);
      });
  };

  subscriber.on("error", (err) => {
    console.warn("[EVENT_BRIDGE]: Redis subscriber error:", err.message);
  });

  subscriber.on("ready", subscribeAll);

  subscriber.on("message", (channel, rawMessage) => {
    if (
      channel !== MEETINGS_REDIS_CHANNEL &&
      channel !== USER_NOTIFICATIONS_REDIS_CHANNEL
    ) {
      return;
    }

    let envelope;
    try {
      envelope = JSON.parse(rawMessage);
    } catch {
      return;
    }

    const eventName = String(envelope?.event || "").trim();
    const data = envelope?.data || {};
    const targetUserIds = Array.isArray(envelope?.targetUserIds)
      ? envelope.targetUserIds.map((u) => String(u)).filter(Boolean)
      : Array.isArray(data?.targetUserIds)
        ? data.targetUserIds.map((u) => String(u)).filter(Boolean)
        : [];

    if (targetUserIds.length === 0) return;

    // A. Unified User Notifications channel -> instant <30ms Socket.IO relay + selective Remote OS Push
    if (channel === USER_NOTIFICATIONS_REDIS_CHANNEL) {
      if (!ALLOWED_USER_NOTIFICATION_EVENTS.has(eventName)) return;
      if (socketService && typeof socketService.emitToUsers === "function") {
        socketService.emitToUsers(targetUserIds, eventName, data);
      }

      if (
        eventName === "notification_created" &&
        data.push === true &&
        data.item
      ) {
        const item = data.item;
        const p = data.pushPayload || {};
        const fallbackBody = [
          item.leadStrong,
          item.messageText,
          item.highlightValue,
          item.trailingText,
        ]
          .filter(Boolean)
          .join(" ")
          .trim();

        const extraData = {};
        if (item.metadata && typeof item.metadata === "object") {
          for (const key of [
            "projectId",
            "workstreamId",
            "subTaskId",
            "meetingId",
            "sessionId",
            "jdId",
            "memberId",
            "conversationId",
          ]) {
            if (item.metadata[key]) {
              extraData[key] = String(item.metadata[key]);
            }
          }
          if (item.metadata.approvalMeta?.approvalKind) {
            extraData.approvalKind = String(item.metadata.approvalMeta.approvalKind);
          }
          if (item.metadata.approvalMeta?.requestCode) {
            extraData.approvalCode = String(item.metadata.approvalMeta.requestCode);
          }
        }

        void PushNotificationService.sendOfficeNotificationPush({
          targetUserIds,
          domain: p.domain || item.domain || "system",
          eventType: p.eventType || item.eventType || "SYSTEM",
          notificationId: item.id || "",
          title: p.title || item.categoryLabel || item.leadStrong || "Picare Office",
          subtitle: p.subtitle ?? (item.subMeta || null),
          body: p.body || fallbackBody || item.categoryLabel || "Bạn có thông báo mới",
          threadId: p.threadId || "",
          priority: p.priority || (item.requiresAction ? "high" : "normal"),
          entityId: item.entityId || "",
          entityCode: item.entityCode || item.code || "",
          mobileRoute: item.mobileRoute || "",
          avatarUrl: item.actorAvatarUrl || null,
          extraData,
        }).catch((err) => {
          console.warn("[EVENT_BRIDGE]: Office push error:", err.message);
        });
      }
      return;
    }

    // B. Meeting channel -> instant Socket.IO relay + remote OS push
    if (!ALLOWED_MEETING_EVENTS.has(eventName)) return;

    if (socketService && typeof socketService.emitToUsers === "function") {
      socketService.emitToUsers(targetUserIds, eventName, data);
    }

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
          console.warn("[MEETING_BRIDGE]: Invite push error:", err.message);
        });
      }
    } else if (eventName === "meeting_upcoming_soon") {
      void PushNotificationService.sendMeetingReminderPush({
        targetUserIds,
        meetingId: data.meetingId,
        meetingCode: data.code || "",
        timeRange: data.timeRange || "",
        title: data.title || "Cuộc họp sắp bắt đầu",
        minutesLeft: Number(data.minutesLeft || 15),
      }).catch((err) => {
        console.warn("[MEETING_BRIDGE]: Reminder push error:", err.message);
      });
    }
  });

  subscribeAll();
  return subscriber;
}

module.exports = {
  MEETINGS_REDIS_CHANNEL,
  USER_NOTIFICATIONS_REDIS_CHANNEL,
  subscribeToMeetingEvents,
};
