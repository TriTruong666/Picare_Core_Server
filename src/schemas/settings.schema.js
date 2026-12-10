"use strict";

const { body, param, query } = require("express-validator");
const {
  THEME_MODES,
  AUTO_DOWNLOAD_POLICIES,
  CHAT_FONT_SCALES,
  CALL_VIDEO_QUALITIES,
  BIOMETRIC_LOCK_TIMEOUTS,
  BIOMETRIC_TYPES,
  HH_MM_REGEX,
} = require("../common/constants/settings.constants");

const updateSettingsSchema = [
  body("themeMode")
    .optional()
    .isIn(THEME_MODES)
    .withMessage(`themeMode phải là một trong: ${THEME_MODES.join(", ")}`),
  body("notificationPreferences")
    .optional()
    .isObject()
    .withMessage("notificationPreferences phải là object"),
  body("notificationPreferences.pushEnabled").optional().isBoolean(),
  body("notificationPreferences.inAppBannerEnabled").optional().isBoolean(),
  body("notificationPreferences.soundEnabled").optional().isBoolean(),
  body("notificationPreferences.vibrationEnabled").optional().isBoolean(),
  body("notificationPreferences.showMessagePreview").optional().isBoolean(),
  body("notificationPreferences.quietHours").optional().isObject(),
  body("notificationPreferences.quietHours.enabled").optional().isBoolean(),
  body("notificationPreferences.quietHours.startTime")
    .optional()
    .matches(HH_MM_REGEX)
    .withMessage("startTime phải có định dạng HH:mm"),
  body("notificationPreferences.quietHours.endTime")
    .optional()
    .matches(HH_MM_REGEX)
    .withMessage("endTime phải có định dạng HH:mm"),
  body("notificationPreferences.quietHours.timezone")
    .optional()
    .isString()
    .isLength({ min: 1, max: 64 }),
  body("notificationPreferences.channels").optional().isObject(),
  body("notificationPreferences.channels.chatDirect").optional().isBoolean(),
  body("notificationPreferences.channels.chatGroup").optional().isBoolean(),
  body("notificationPreferences.channels.chatMentionsOnlyInGroup")
    .optional()
    .isBoolean(),
  body("notificationPreferences.channels.incomingCalls").optional().isBoolean(),

  body("chatPreferences")
    .optional()
    .isObject()
    .withMessage("chatPreferences phải là object"),
  body("chatPreferences.showOnlineStatus").optional().isBoolean(),
  body("chatPreferences.sendReadReceipts").optional().isBoolean(),
  body("chatPreferences.sendTypingIndicator").optional().isBoolean(),
  body("chatPreferences.autoDownloadPhotos")
    .optional()
    .isIn(AUTO_DOWNLOAD_POLICIES),
  body("chatPreferences.autoDownloadVideos")
    .optional()
    .isIn(AUTO_DOWNLOAD_POLICIES),
  body("chatPreferences.fontScale").optional().isIn(CHAT_FONT_SCALES),
  body("chatPreferences.sendSoundEnabled").optional().isBoolean(),
  body("chatPreferences.callRingtoneId")
    .optional()
    .isString()
    .isLength({ min: 1, max: 64 }),
  body("chatPreferences.enterToSend").optional().isBoolean(),

  body("securityPreferences")
    .optional()
    .isObject()
    .withMessage("securityPreferences phải là object"),
  body("securityPreferences.biometricLockApp").optional().isBoolean(),
  body("securityPreferences.biometricLockTimeoutSeconds")
    .optional()
    .isInt()
    .custom((val) => BIOMETRIC_LOCK_TIMEOUTS.includes(Number(val)))
    .withMessage(
      `biometricLockTimeoutSeconds phải thuộc: ${BIOMETRIC_LOCK_TIMEOUTS.join(", ")}`,
    ),
  body("securityPreferences.biometricForApprovals").optional().isBoolean(),
  body("securityPreferences.biometricForSecureChat").optional().isBoolean(),
  body("securityPreferences.requireOtpOnUnknownIp").optional().isBoolean(),
  body("securityPreferences.loginAlertNotification").optional().isBoolean(),

  body("callPreferences")
    .optional()
    .isObject()
    .withMessage("callPreferences phải là object"),
  body("callPreferences.videoQuality").optional().isIn(CALL_VIDEO_QUALITIES),
  body("callPreferences.autoMuteOnGroupJoin").optional().isBoolean(),
  body("callPreferences.speakerByDefaultOnVideo").optional().isBoolean(),
];

const resetSettingsSchema = [
  body("scope")
    .optional()
    .isIn(["all", "notifications", "chat", "security", "call", "theme"])
    .withMessage("scope không hợp lệ"),
];

const updateBiometricSchema = [
  body("enabled").isBoolean().withMessage("enabled phải là kiểu boolean"),
  body("biometricType")
    .optional({ nullable: true })
    .isIn(BIOMETRIC_TYPES)
    .withMessage(`biometricType phải là một trong: ${BIOMETRIC_TYPES.join(", ")}`),
];

const sessionIdParamSchema = [
  param("sessionId").isUUID().withMessage("sessionId không hợp lệ"),
];

const twoFactorSetupSchema = [
  body("authMethod").optional().isIn(["password", "biometric"]),
  body("currentPassword")
    .if(body("authMethod").not().equals("biometric"))
    .isString()
    .notEmpty()
    .withMessage("Vui lòng nhập mật khẩu hiện tại"),
];

const twoFactorEnableSchema = [
  body("code")
    .isString()
    .trim()
    .matches(/^\d{6}$/)
    .withMessage("Mã xác thực TOTP phải gồm đúng 6 chữ số"),
  body("trustDevice").optional().isBoolean(),
  body("device").optional(),
];

const twoFactorDisableSchema = [
  body("authMethod").optional().isIn(["password", "biometric"]),
  body("currentPassword")
    .if(body("authMethod").not().equals("biometric"))
    .isString()
    .notEmpty()
    .withMessage("Vui lòng nhập mật khẩu hiện tại"),
  body("code")
    .isString()
    .trim()
    .isLength({ min: 6, max: 16 })
    .withMessage("Vui lòng nhập mã TOTP 6 số hoặc mã khôi phục dự phòng"),
  body("isRecoveryCode").optional().isBoolean(),
];

const twoFactorRegenerateSchema = [
  body("authMethod").optional().isIn(["password", "biometric"]),
  body("currentPassword")
    .if(body("authMethod").not().equals("biometric"))
    .isString()
    .notEmpty()
    .withMessage("Vui lòng nhập mật khẩu hiện tại"),
  body("code")
    .isString()
    .trim()
    .matches(/^\d{6}$/)
    .withMessage("Vui lòng nhập mã TOTP 6 số hiện tại"),
];

const verifyLoginTwoFactorSchema = [
  body("challengeId").isUUID().withMessage("challengeId không hợp lệ"),
  body("code")
    .isString()
    .trim()
    .isLength({ min: 6, max: 16 })
    .withMessage("Mã xác thực 2FA không hợp lệ"),
  body("isRecoveryCode").optional().isBoolean(),
  body("trustDevice").optional().isBoolean(),
  body("device").optional(),
];

const securityLogsQuerySchema = [
  query("limit").optional().isInt({ min: 1, max: 100 }),
];

module.exports = {
  updateSettingsSchema,
  resetSettingsSchema,
  updateBiometricSchema,
  sessionIdParamSchema,
  twoFactorSetupSchema,
  twoFactorEnableSchema,
  twoFactorDisableSchema,
  twoFactorRegenerateSchema,
  verifyLoginTwoFactorSchema,
  securityLogsQuerySchema,
};
