"use strict";

const { DataTypes } = require("sequelize");
const sequelize = require("../config/postgres.config");

/**
 * CallSession Model
 * Lưu lịch sử & audit các cuộc gọi thoại/video (1-1 & nhóm) trong Picare Chat.
 * Trạng thái realtime (đổ chuông, bận, reconnect, media toggle) chạy hoàn toàn trên Redis + Socket.IO
 * để tối ưu độ trễ; bảng PostgreSQL này chỉ ghi khi khởi tạo và khi kết thúc cuộc gọi.
 */
const CallSession = sequelize.define(
  "CallSession",
  {
    id: {
      type: DataTypes.UUID,
      defaultValue: DataTypes.UUIDV4,
      primaryKey: true,
    },
    conversationId: {
      type: DataTypes.UUID,
      allowNull: false,
      field: "conversation_id",
    },
    roomName: {
      type: DataTypes.STRING(128),
      allowNull: false,
      field: "room_name",
    },
    callType: {
      type: DataTypes.STRING(16),
      allowNull: false,
      defaultValue: "audio",
      field: "call_type",
      validate: {
        isIn: [["audio", "video"]],
      },
    },
    scope: {
      type: DataTypes.STRING(16),
      allowNull: false,
      defaultValue: "private",
      validate: {
        isIn: [["private", "group"]],
      },
    },
    initiatorId: {
      type: DataTypes.UUID,
      allowNull: false,
      field: "initiator_id",
    },
    status: {
      type: DataTypes.STRING(24),
      allowNull: false,
      defaultValue: "ringing",
      validate: {
        isIn: [
          [
            "ringing",
            "active",
            "ended",
            "missed",
            "declined",
            "cancelled",
            "busy",
            "failed",
          ],
        ],
      },
    },
    endReason: {
      type: DataTypes.STRING(32),
      allowNull: true,
      field: "end_reason",
    },
    participantIds: {
      type: DataTypes.JSONB,
      allowNull: false,
      defaultValue: [],
      field: "participant_ids",
    },
    joinedParticipantIds: {
      type: DataTypes.JSONB,
      allowNull: false,
      defaultValue: [],
      field: "joined_participant_ids",
    },
    startedAt: {
      type: DataTypes.DATE,
      allowNull: false,
      defaultValue: DataTypes.NOW,
      field: "started_at",
    },
    answeredAt: {
      type: DataTypes.DATE,
      allowNull: true,
      field: "answered_at",
    },
    endedAt: {
      type: DataTypes.DATE,
      allowNull: true,
      field: "ended_at",
    },
    durationSeconds: {
      type: DataTypes.INTEGER,
      allowNull: false,
      defaultValue: 0,
      field: "duration_seconds",
    },
    metadata: {
      type: DataTypes.JSONB,
      allowNull: true,
    },
  },
  {
    tableName: "call_sessions",
    timestamps: true,
    indexes: [
      {
        fields: ["conversation_id", "started_at"],
        name: "idx_call_sessions_conv_started",
      },
      {
        fields: ["initiator_id", "started_at"],
        name: "idx_call_sessions_initiator",
      },
      {
        fields: ["status"],
        name: "idx_call_sessions_status",
      },
    ],
  },
);

module.exports = CallSession;
