"use strict";

const { DataTypes } = require("sequelize");
const sequelize = require("../config/postgres.config");
const { TWO_FACTOR_METHODS } = require("../common/constants/settings.constants");

/**
 * UserTwoFactor Model (1:1 với users.user_id)
 * Lưu trữ cấu hình xác thực 2 yếu tố (Optional 2FA):
 * - Secret TOTP được mã hoá AES-256-GCM (kèm IV & AuthTag + AAD gắn userId).
 * - Backup Recovery Codes (8 mã dùng 1 lần) lưu dạng hash scrypt (không lưu plaintext).
 * - Chống replay attack bằng `last_used_step` và chống brute-force bằng `failed_attempts` + `locked_until`.
 */
const UserTwoFactor = sequelize.define(
  "UserTwoFactor",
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
    isEnabled: {
      type: DataTypes.BOOLEAN,
      allowNull: false,
      defaultValue: false,
      field: "is_enabled",
    },
    method: {
      type: DataTypes.STRING(24),
      allowNull: false,
      defaultValue: "totp",
      field: "method",
      validate: {
        isIn: [TWO_FACTOR_METHODS],
      },
    },
    totpSecretEncrypted: {
      type: DataTypes.TEXT,
      allowNull: true,
      field: "totp_secret_encrypted",
    },
    totpSecretIv: {
      type: DataTypes.STRING(64),
      allowNull: true,
      field: "totp_secret_iv",
    },
    totpSecretAuthTag: {
      type: DataTypes.STRING(64),
      allowNull: true,
      field: "totp_secret_auth_tag",
    },
    pendingSecretEncrypted: {
      type: DataTypes.TEXT,
      allowNull: true,
      field: "pending_secret_encrypted",
    },
    pendingSecretIv: {
      type: DataTypes.STRING(64),
      allowNull: true,
      field: "pending_secret_iv",
    },
    pendingSecretAuthTag: {
      type: DataTypes.STRING(64),
      allowNull: true,
      field: "pending_secret_auth_tag",
    },
    pendingExpiresAt: {
      type: DataTypes.DATE,
      allowNull: true,
      field: "pending_expires_at",
    },
    backupCodes: {
      type: DataTypes.JSONB,
      allowNull: false,
      defaultValue: [],
      field: "backup_codes",
      comment: "Danh sách [{ id, codeHash, usedAt }] — tuyệt đối không lưu plaintext",
    },
    trustedDevices: {
      type: DataTypes.JSONB,
      allowNull: false,
      defaultValue: [],
      field: "trusted_devices",
      comment: "Danh sách thiết bị tin cậy [{ deviceId, deviceName, platform, trustedAt, lastUsedAt, expiresAt }] bỏ qua nhập mã 2FA trong thời hạn hiệu lực",
    },
    lastUsedStep: {
      type: DataTypes.BIGINT,
      allowNull: true,
      field: "last_used_step",
      comment: "Time-step TOTP gần nhất đã dùng (chống replay trong 30 giây)",
    },
    failedAttempts: {
      type: DataTypes.INTEGER,
      allowNull: false,
      defaultValue: 0,
      field: "failed_attempts",
    },
    lockedUntil: {
      type: DataTypes.DATE,
      allowNull: true,
      field: "locked_until",
    },
    enabledAt: {
      type: DataTypes.DATE,
      allowNull: true,
      field: "enabled_at",
    },
    lastVerifiedAt: {
      type: DataTypes.DATE,
      allowNull: true,
      field: "last_verified_at",
    },
  },
  {
    tableName: "user_two_factor",
    timestamps: true,
    indexes: [
      { unique: true, fields: ["user_id"], name: "uq_user_two_factor_user_id" },
      { fields: ["is_enabled"], name: "idx_user_two_factor_enabled" },
    ],
  },
);

/**
 * Serializer an toàn — TUYỆT ĐỐI không bao giờ rò rỉ secret mã hoá hay hash backup codes ra ngoài API.
 */
UserTwoFactor.prototype.toSafeStatusJSON = function () {
  const records = Array.isArray(this.backupCodes) ? this.backupCodes : [];
  const remainingBackupCodesCount = records.filter(
    (rec) => rec && !rec.usedAt,
  ).length;
  const nowMs = Date.now();
  const trustedList = Array.isArray(this.trustedDevices)
    ? this.trustedDevices.filter(
        (d) => d && d.deviceId && (!d.expiresAt || new Date(d.expiresAt).getTime() > nowMs),
      )
    : [];
  const hasPendingSetup = Boolean(
    !this.isEnabled &&
      this.pendingSecretEncrypted &&
      this.pendingExpiresAt &&
      new Date(this.pendingExpiresAt).getTime() > nowMs,
  );

  return {
    isEnabled: Boolean(this.isEnabled),
    method: this.method || "totp",
    hasPendingSetup,
    enabledAt: this.enabledAt || null,
    lastVerifiedAt: this.lastVerifiedAt || null,
    remainingBackupCodesCount,
    totalBackupCodesCount: records.length,
    trustedDevicesCount: trustedList.length,
    isLocked: Boolean(
      this.lockedUntil && new Date(this.lockedUntil).getTime() > nowMs,
    ),
    lockedUntil:
      this.lockedUntil && new Date(this.lockedUntil).getTime() > nowMs
        ? this.lockedUntil
        : null,
  };
};

UserTwoFactor.associate = (models) => {
  if (models.User) {
    UserTwoFactor.belongsTo(models.User, {
      foreignKey: "userId",
      targetKey: "userId",
      as: "user",
    });
  }
};

module.exports = UserTwoFactor;
