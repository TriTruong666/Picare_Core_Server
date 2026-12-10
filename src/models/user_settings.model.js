"use strict";

const { DataTypes } = require("sequelize");
const sequelize = require("../config/postgres.config");
const {
  THEME_MODES,
  cloneDefaultNotificationPreferences,
  cloneDefaultChatPreferences,
  cloneDefaultSecurityPreferences,
  cloneDefaultCallPreferences,
  normalizeNotificationPreferences,
  normalizeChatPreferences,
  normalizeSecurityPreferences,
  normalizeCallPreferences,
} = require("../common/constants/settings.constants");

/**
 * UserSettings Model (1:1 với users.user_id)
 * Lưu trữ toàn bộ cấu hình tài khoản tầng Core:
 * - Chế độ giao diện (themeMode: auto | light | dark)
 * - Thông báo Push (Quiet Hours, ẩn xem trước màn hình khoá, lọc kênh Chat/Call)
 * - Tin nhắn & Nhạc chuông cuộc gọi
 * - Chính sách bảo mật sinh trắc học & cảnh báo đăng nhập
 * - Cài đặt cuộc gọi/cuộc họp
 */
const UserSettings = sequelize.define(
  "UserSettings",
  {
    id: {
      type: DataTypes.UUID,
      defaultValue: DataTypes.UUIDV4,
      primaryKey: true,
    },
    userId: {
      type: DataTypes.UUID,
      allowNull: false,
      unique: true,
      field: "user_id",
      comment: "FK tới users.user_id (quan hệ 1:1)",
    },
    themeMode: {
      type: DataTypes.STRING(16),
      allowNull: false,
      defaultValue: "auto",
      field: "theme_mode",
      validate: {
        isIn: [THEME_MODES],
      },
      comment: "Chế độ giao diện: auto (theo ngày nghỉ) | light | dark",
    },
    notificationPreferences: {
      type: DataTypes.JSONB,
      allowNull: false,
      defaultValue: cloneDefaultNotificationPreferences,
      field: "notification_preferences",
    },
    chatPreferences: {
      type: DataTypes.JSONB,
      allowNull: false,
      defaultValue: cloneDefaultChatPreferences,
      field: "chat_preferences",
    },
    securityPreferences: {
      type: DataTypes.JSONB,
      allowNull: false,
      defaultValue: cloneDefaultSecurityPreferences,
      field: "security_preferences",
    },
    callPreferences: {
      type: DataTypes.JSONB,
      allowNull: false,
      defaultValue: cloneDefaultCallPreferences,
      field: "call_preferences",
    },
    version: {
      type: DataTypes.INTEGER,
      allowNull: false,
      defaultValue: 1,
    },
  },
  {
    tableName: "user_settings",
    timestamps: true,
    indexes: [
      { unique: true, fields: ["user_id"], name: "uq_user_settings_user_id" },
    ],
    hooks: {
      beforeValidate: (instance) => {
        instance.notificationPreferences = normalizeNotificationPreferences(
          instance.notificationPreferences,
        );
        instance.chatPreferences = normalizeChatPreferences(
          instance.chatPreferences,
        );
        instance.securityPreferences = normalizeSecurityPreferences(
          instance.securityPreferences,
        );
        instance.callPreferences = normalizeCallPreferences(
          instance.callPreferences,
        );
      },
    },
  },
);

UserSettings.prototype.toNormalizedJSON = function () {
  return {
    id: this.id,
    userId: this.userId,
    themeMode: THEME_MODES.includes(this.themeMode) ? this.themeMode : "auto",
    notificationPreferences: normalizeNotificationPreferences(
      this.notificationPreferences,
    ),
    chatPreferences: normalizeChatPreferences(this.chatPreferences),
    securityPreferences: normalizeSecurityPreferences(this.securityPreferences),
    callPreferences: normalizeCallPreferences(this.callPreferences),
    version: Number(this.version || 1),
    updatedAt: this.updatedAt,
  };
};

UserSettings.associate = (models) => {
  if (models.User) {
    UserSettings.belongsTo(models.User, {
      foreignKey: "userId",
      targetKey: "userId",
      as: "user",
    });
  }
};

module.exports = UserSettings;
