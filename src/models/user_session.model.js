"use strict";

const { DataTypes } = require("sequelize");
const sequelize = require("../config/postgres.config");
const {
  SESSION_PLATFORMS,
  BIOMETRIC_TYPES,
  SESSION_REVOKE_REASONS,
} = require("../common/constants/settings.constants");

/**
 * UserSession Model (1:N với users.user_id)
 * Quản lý từng thiết bị & phiên đăng nhập độc lập:
 * - `id` chính là claim `sid` gắn trong JWT để hỗ trợ đăng xuất từ xa từng thiết bị riêng lẻ.
 * - Lưu trạng thái kích hoạt Face ID / Touch ID / Vân tay riêng cho từng máy (`device_id`).
 * - Khớp theo `(user_id, device_id)` với `user_push_tokens` để tắt push đồng thời khi thu hồi phiên.
 */
const UserSession = sequelize.define(
  "UserSession",
  {
    id: {
      type: DataTypes.UUID,
      defaultValue: DataTypes.UUIDV4,
      primaryKey: true,
    },
    userId: {
      type: DataTypes.UUID,
      allowNull: false,
      field: "user_id",
      comment: "FK tới users.user_id",
    },
    deviceId: {
      type: DataTypes.STRING(128),
      allowNull: false,
      field: "device_id",
      comment: "Mã định danh thiết bị ổn định theo từng máy (khớp user_push_tokens.device_id)",
    },
    deviceName: {
      type: DataTypes.STRING(160),
      allowNull: false,
      defaultValue: "Thiết bị chưa rõ",
      field: "device_name",
    },
    deviceModel: {
      type: DataTypes.STRING(120),
      allowNull: true,
      field: "device_model",
    },
    platform: {
      type: DataTypes.STRING(20),
      allowNull: false,
      defaultValue: "unknown",
      field: "platform",
      validate: {
        isIn: [SESSION_PLATFORMS],
      },
    },
    osVersion: {
      type: DataTypes.STRING(64),
      allowNull: true,
      field: "os_version",
    },
    appVersion: {
      type: DataTypes.STRING(32),
      allowNull: true,
      field: "app_version",
    },
    ipAddress: {
      type: DataTypes.STRING(100),
      allowNull: true,
      field: "ip_address",
    },
    userAgent: {
      type: DataTypes.TEXT,
      allowNull: true,
      field: "user_agent",
    },
    biometricEnabled: {
      type: DataTypes.BOOLEAN,
      allowNull: false,
      defaultValue: false,
      field: "biometric_enabled",
      comment: "Trạng thái bật Face ID / Touch ID / Vân tay trên đúng thiết bị này",
    },
    biometricType: {
      type: DataTypes.STRING(24),
      allowNull: true,
      field: "biometric_type",
      validate: {
        isValidBiometric(value) {
          if (value !== null && value !== undefined && !BIOMETRIC_TYPES.includes(value)) {
            throw new Error(`Invalid biometricType: ${value}`);
          }
        },
      },
    },
    biometricEnabledAt: {
      type: DataTypes.DATE,
      allowNull: true,
      field: "biometric_enabled_at",
    },
    lastActiveAt: {
      type: DataTypes.DATE,
      allowNull: false,
      defaultValue: DataTypes.NOW,
      field: "last_active_at",
    },
    expiresAt: {
      type: DataTypes.DATE,
      allowNull: false,
      field: "expires_at",
    },
    revokedAt: {
      type: DataTypes.DATE,
      allowNull: true,
      field: "revoked_at",
    },
    revokedReason: {
      type: DataTypes.STRING(48),
      allowNull: true,
      field: "revoked_reason",
      validate: {
        isValidReason(value) {
          if (
            value !== null &&
            value !== undefined &&
            !SESSION_REVOKE_REASONS.includes(value)
          ) {
            throw new Error(`Invalid revokedReason: ${value}`);
          }
        },
      },
    },
  },
  {
    tableName: "user_sessions",
    timestamps: true,
    indexes: [
      {
        fields: ["user_id", "revoked_at", "last_active_at"],
        name: "idx_user_sessions_user_active",
      },
      {
        fields: ["user_id", "device_id"],
        name: "idx_user_sessions_user_device",
      },
      {
        fields: ["expires_at"],
        name: "idx_user_sessions_expires_at",
      },
    ],
  },
);

UserSession.prototype.toPublicJSON = function (currentSessionId = null) {
  return {
    sessionId: this.id,
    deviceId: this.deviceId,
    deviceName: this.deviceName,
    deviceModel: this.deviceModel || null,
    platform: this.platform,
    osVersion: this.osVersion || null,
    appVersion: this.appVersion || null,
    ipAddress: this.ipAddress || null,
    biometricEnabled: Boolean(this.biometricEnabled),
    biometricType: this.biometricType || null,
    biometricEnabledAt: this.biometricEnabledAt || null,
    lastActiveAt: this.lastActiveAt,
    createdAt: this.createdAt,
    expiresAt: this.expiresAt,
    isCurrent: Boolean(currentSessionId && String(this.id) === String(currentSessionId)),
  };
};

UserSession.associate = (models) => {
  if (models.User) {
    UserSession.belongsTo(models.User, {
      foreignKey: "userId",
      targetKey: "userId",
      as: "user",
    });
  }
};

module.exports = UserSession;
