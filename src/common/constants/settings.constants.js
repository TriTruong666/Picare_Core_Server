"use strict";

const THEME_MODES = Object.freeze(["auto", "light", "dark"]);
const AUTO_DOWNLOAD_POLICIES = Object.freeze(["always", "wifi", "never"]);
const CHAT_FONT_SCALES = Object.freeze(["small", "default", "large"]);
const CALL_VIDEO_QUALITIES = Object.freeze(["auto", "hd", "data_saver"]);
const BIOMETRIC_LOCK_TIMEOUTS = Object.freeze([0, 60, 300, 900]);
const TWO_FACTOR_METHODS = Object.freeze(["totp", "email_otp"]);
const SESSION_PLATFORMS = Object.freeze(["ios", "android", "web", "unknown"]);
const BIOMETRIC_TYPES = Object.freeze([
  "face_id",
  "touch_id",
  "fingerprint",
  "iris",
]);
const SESSION_REVOKE_REASONS = Object.freeze([
  "USER_LOGOUT",
  "REMOTE_REVOKE",
  "PASSWORD_CHANGED",
  "2FA_CHANGED",
  "ADMIN_REVOKE",
  "ACCOUNT_DEACTIVATED",
  "USER_SELF_DELETE",
]);
const SECURITY_AUDIT_EVENTS = Object.freeze([
  "LOGIN_SUCCESS",
  "LOGIN_2FA_VERIFIED",
  "LOGIN_2FA_FAILED",
  "PASSWORD_CHANGED",
  "2FA_SETUP_STARTED",
  "2FA_ENABLED",
  "2FA_DISABLED",
  "2FA_RECOVERY_USED",
  "2FA_RECOVERY_REGENERATED",
  "BIOMETRIC_ENABLED",
  "BIOMETRIC_DISABLED",
  "SESSION_REVOKED",
  "ALL_SESSIONS_REVOKED",
  "TRUSTED_IP_REVOKED",
  "ALL_TRUSTED_IPS_REVOKED",
  "ACCOUNT_DELETION_REQUESTED",
]);

const HH_MM_REGEX = /^([01]\d|2[0-3]):([0-5]\d)$/;

const DEFAULT_NOTIFICATION_PREFERENCES = Object.freeze({
  pushEnabled: true,
  inAppBannerEnabled: true,
  soundEnabled: true,
  vibrationEnabled: true,
  showMessagePreview: true,
  quietHours: Object.freeze({
    enabled: false,
    startTime: "22:00",
    endTime: "07:00",
    timezone: "Asia/Ho_Chi_Minh",
  }),
  channels: Object.freeze({
    chatDirect: true,
    chatGroup: true,
    chatMentionsOnlyInGroup: false,
    incomingCalls: true,
  }),
});

const DEFAULT_CHAT_PREFERENCES = Object.freeze({
  showOnlineStatus: true,
  sendReadReceipts: true,
  sendTypingIndicator: true,
  autoDownloadPhotos: "always",
  autoDownloadVideos: "wifi",
  fontScale: "default",
  sendSoundEnabled: true,
  callRingtoneId: "picare_signature",
  enterToSend: false,
});

const DEFAULT_SECURITY_PREFERENCES = Object.freeze({
  biometricLockApp: false,
  biometricLockTimeoutSeconds: 60,
  biometricForApprovals: true,
  biometricForSecureChat: true,
  requireOtpOnUnknownIp: true,
  loginAlertNotification: true,
});

const DEFAULT_CALL_PREFERENCES = Object.freeze({
  videoQuality: "auto",
  autoMuteOnGroupJoin: false,
  speakerByDefaultOnVideo: true,
});

function cloneDefaultNotificationPreferences() {
  return {
    ...DEFAULT_NOTIFICATION_PREFERENCES,
    quietHours: { ...DEFAULT_NOTIFICATION_PREFERENCES.quietHours },
    channels: { ...DEFAULT_NOTIFICATION_PREFERENCES.channels },
  };
}

function cloneDefaultChatPreferences() {
  return { ...DEFAULT_CHAT_PREFERENCES };
}

function cloneDefaultSecurityPreferences() {
  return { ...DEFAULT_SECURITY_PREFERENCES };
}

function cloneDefaultCallPreferences() {
  return { ...DEFAULT_CALL_PREFERENCES };
}

function isPlainObject(value) {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function normalizeBoolean(value, fallback) {
  return typeof value === "boolean" ? value : fallback;
}

function normalizeEnum(value, allowed, fallback) {
  return typeof value === "string" && allowed.includes(value) ? value : fallback;
}

function normalizeTimeString(value, fallback) {
  if (typeof value === "string" && HH_MM_REGEX.test(value.trim())) {
    return value.trim();
  }
  return fallback;
}

function normalizeTimezone(value, fallback) {
  if (typeof value !== "string") return fallback;
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > 64) return fallback;
  try {
    Intl.DateTimeFormat("en-US", { timeZone: trimmed });
    return trimmed;
  } catch {
    return fallback;
  }
}

function normalizeRingtoneId(value, fallback) {
  if (typeof value !== "string") return fallback;
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > 64 || !/^[a-z0-9_-]+$/i.test(trimmed)) {
    return fallback;
  }
  return trimmed;
}

function normalizeNotificationPreferences(raw = {}, base = null) {
  const defaults = base ? normalizeNotificationPreferences(base) : cloneDefaultNotificationPreferences();
  if (!isPlainObject(raw)) return defaults;

  const rawQuiet = isPlainObject(raw.quietHours) ? raw.quietHours : {};
  const rawChannels = isPlainObject(raw.channels) ? raw.channels : {};

  return {
    pushEnabled: normalizeBoolean(raw.pushEnabled, defaults.pushEnabled),
    inAppBannerEnabled: normalizeBoolean(raw.inAppBannerEnabled, defaults.inAppBannerEnabled),
    soundEnabled: normalizeBoolean(raw.soundEnabled, defaults.soundEnabled),
    vibrationEnabled: normalizeBoolean(raw.vibrationEnabled, defaults.vibrationEnabled),
    showMessagePreview: normalizeBoolean(raw.showMessagePreview, defaults.showMessagePreview),
    quietHours: {
      enabled: normalizeBoolean(rawQuiet.enabled, defaults.quietHours.enabled),
      startTime: normalizeTimeString(rawQuiet.startTime, defaults.quietHours.startTime),
      endTime: normalizeTimeString(rawQuiet.endTime, defaults.quietHours.endTime),
      timezone: normalizeTimezone(rawQuiet.timezone, defaults.quietHours.timezone),
    },
    channels: {
      chatDirect: normalizeBoolean(rawChannels.chatDirect, defaults.channels.chatDirect),
      chatGroup: normalizeBoolean(rawChannels.chatGroup, defaults.channels.chatGroup),
      chatMentionsOnlyInGroup: normalizeBoolean(
        rawChannels.chatMentionsOnlyInGroup,
        defaults.channels.chatMentionsOnlyInGroup,
      ),
      incomingCalls: normalizeBoolean(rawChannels.incomingCalls, defaults.channels.incomingCalls),
    },
  };
}

function normalizeChatPreferences(raw = {}, base = null) {
  const defaults = base ? normalizeChatPreferences(base) : cloneDefaultChatPreferences();
  if (!isPlainObject(raw)) return defaults;

  return {
    showOnlineStatus: normalizeBoolean(raw.showOnlineStatus, defaults.showOnlineStatus),
    sendReadReceipts: normalizeBoolean(raw.sendReadReceipts, defaults.sendReadReceipts),
    sendTypingIndicator: normalizeBoolean(raw.sendTypingIndicator, defaults.sendTypingIndicator),
    autoDownloadPhotos: normalizeEnum(
      raw.autoDownloadPhotos,
      AUTO_DOWNLOAD_POLICIES,
      defaults.autoDownloadPhotos,
    ),
    autoDownloadVideos: normalizeEnum(
      raw.autoDownloadVideos,
      AUTO_DOWNLOAD_POLICIES,
      defaults.autoDownloadVideos,
    ),
    fontScale: normalizeEnum(raw.fontScale, CHAT_FONT_SCALES, defaults.fontScale),
    sendSoundEnabled: normalizeBoolean(raw.sendSoundEnabled, defaults.sendSoundEnabled),
    callRingtoneId: normalizeRingtoneId(raw.callRingtoneId, defaults.callRingtoneId),
    enterToSend: normalizeBoolean(raw.enterToSend, defaults.enterToSend),
  };
}

function normalizeSecurityPreferences(raw = {}, base = null) {
  const defaults = base ? normalizeSecurityPreferences(base) : cloneDefaultSecurityPreferences();
  if (!isPlainObject(raw)) return defaults;

  const timeoutCandidate = Number(raw.biometricLockTimeoutSeconds);
  const biometricLockTimeoutSeconds =
    Number.isInteger(timeoutCandidate) &&
    BIOMETRIC_LOCK_TIMEOUTS.includes(timeoutCandidate)
      ? timeoutCandidate
      : defaults.biometricLockTimeoutSeconds;

  return {
    biometricLockApp: normalizeBoolean(raw.biometricLockApp, defaults.biometricLockApp),
    biometricLockTimeoutSeconds,
    biometricForApprovals: normalizeBoolean(
      raw.biometricForApprovals,
      defaults.biometricForApprovals,
    ),
    biometricForSecureChat: normalizeBoolean(
      raw.biometricForSecureChat,
      defaults.biometricForSecureChat,
    ),
    requireOtpOnUnknownIp: normalizeBoolean(
      raw.requireOtpOnUnknownIp,
      defaults.requireOtpOnUnknownIp,
    ),
    loginAlertNotification: normalizeBoolean(
      raw.loginAlertNotification,
      defaults.loginAlertNotification,
    ),
  };
}

function normalizeCallPreferences(raw = {}, base = null) {
  const defaults = base ? normalizeCallPreferences(base) : cloneDefaultCallPreferences();
  if (!isPlainObject(raw)) return defaults;

  return {
    videoQuality: normalizeEnum(raw.videoQuality, CALL_VIDEO_QUALITIES, defaults.videoQuality),
    autoMuteOnGroupJoin: normalizeBoolean(
      raw.autoMuteOnGroupJoin,
      defaults.autoMuteOnGroupJoin,
    ),
    speakerByDefaultOnVideo: normalizeBoolean(
      raw.speakerByDefaultOnVideo,
      defaults.speakerByDefaultOnVideo,
    ),
  };
}

function parseMinutesOfDay(hhmm) {
  const [h, m] = String(hhmm || "00:00").split(":").map(Number);
  if (!Number.isFinite(h) || !Number.isFinite(m)) return 0;
  return h * 60 + m;
}

/**
 * Checks whether `now` falls inside user's configured Quiet Hours window (supports overnight ranges like 22:00 -> 07:00).
 */
function isWithinQuietHours(quietHours, now = new Date()) {
  if (!quietHours || !quietHours.enabled) return false;
  const tz = quietHours.timezone || "Asia/Ho_Chi_Minh";

  let currentMinutes;
  try {
    const formatter = new Intl.DateTimeFormat("en-GB", {
      timeZone: tz,
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
    const parts = formatter.formatToParts(now);
    const hour = Number(parts.find((p) => p.type === "hour")?.value ?? 0);
    const minute = Number(parts.find((p) => p.type === "minute")?.value ?? 0);
    currentMinutes = (hour % 24) * 60 + minute;
  } catch {
    currentMinutes = now.getHours() * 60 + now.getMinutes();
  }

  const startMinutes = parseMinutesOfDay(quietHours.startTime || "22:00");
  const endMinutes = parseMinutesOfDay(quietHours.endTime || "07:00");
  if (startMinutes === endMinutes) return false;

  if (startMinutes < endMinutes) {
    return currentMinutes >= startMinutes && currentMinutes < endMinutes;
  }
  // Overnight window (e.g. 22:00 -> 07:00)
  return currentMinutes >= startMinutes || currentMinutes < endMinutes;
}

module.exports = {
  THEME_MODES,
  AUTO_DOWNLOAD_POLICIES,
  CHAT_FONT_SCALES,
  CALL_VIDEO_QUALITIES,
  BIOMETRIC_LOCK_TIMEOUTS,
  TWO_FACTOR_METHODS,
  SESSION_PLATFORMS,
  BIOMETRIC_TYPES,
  SESSION_REVOKE_REASONS,
  SECURITY_AUDIT_EVENTS,
  HH_MM_REGEX,
  DEFAULT_NOTIFICATION_PREFERENCES,
  DEFAULT_CHAT_PREFERENCES,
  DEFAULT_SECURITY_PREFERENCES,
  DEFAULT_CALL_PREFERENCES,
  cloneDefaultNotificationPreferences,
  cloneDefaultChatPreferences,
  cloneDefaultSecurityPreferences,
  cloneDefaultCallPreferences,
  normalizeNotificationPreferences,
  normalizeChatPreferences,
  normalizeSecurityPreferences,
  normalizeCallPreferences,
  isWithinQuietHours,
};
