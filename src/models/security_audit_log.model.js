"use strict";

const { DataTypes } = require("sequelize");
const sequelize = require("../config/postgres.config");
const { SECURITY_AUDIT_EVENTS } = require("../common/constants/settings.constants");

/**
 * SecurityAuditLog Model
 * Lưu vết các sự kiện bảo mật quan trọng của tài khoản (đăng nhập, đổi mật khẩu,
 * bật/tắt 2FA, dùng mã khôi phục, bật/tắt Face ID, đăng xuất thiết bị từ xa).
 * Tuyệt đối không ghi mật khẩu, OTP hay secret vào `metadata`.
 */
const SecurityAuditLog = sequelize.define(
  "SecurityAuditLog",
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
    },
    eventType: {
      type: DataTypes.STRING(48),
      allowNull: false,
      field: "event_type",
      validate: {
        isIn: [SECURITY_AUDIT_EVENTS],
      },
    },
    sessionId: {
      type: DataTypes.UUID,
      allowNull: true,
      field: "session_id",
    },
    deviceId: {
      type: DataTypes.STRING(128),
      allowNull: true,
      field: "device_id",
    },
    deviceName: {
      type: DataTypes.STRING(160),
      allowNull: true,
      field: "device_name",
    },
    ipAddress: {
      type: DataTypes.STRING(100),
      allowNull: true,
      field: "ip_address",
    },
    metadata: {
      type: DataTypes.JSONB,
      allowNull: false,
      defaultValue: {},
    },
  },
  {
    tableName: "security_audit_logs",
    timestamps: true,
    updatedAt: false,
    indexes: [
      {
        fields: ["user_id", "createdAt"],
        name: "idx_security_audit_logs_user_created",
      },
      {
        fields: ["event_type"],
        name: "idx_security_audit_logs_event_type",
      },
    ],
  },
);

SecurityAuditLog.associate = (models) => {
  if (models.User) {
    SecurityAuditLog.belongsTo(models.User, {
      foreignKey: "userId",
      targetKey: "userId",
      as: "user",
    });
  }
};

module.exports = SecurityAuditLog;
