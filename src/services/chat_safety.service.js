"use strict";

const { QueryTypes } = require("sequelize");
const sequelize = require("../config/postgres.config");
const {
  BadRequestException,
} = require("../common/exceptions/BaseException");
const ErrorCodes = require("../common/exceptions/error_codes");

const UUID_REGEX =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const VALID_REPORT_TARGET_TYPES = new Set([
  "chat_message",
  "chat_user",
  "conversation",
]);

const VALID_REPORT_REASON_CODES = new Set([
  "HARASSMENT",
  "HATE_SPEECH",
  "INAPPROPRIATE_CONTENT",
  "SPAM",
  "CONFIDENTIAL_LEAK",
  "OTHER",
]);

class ChatSafetyService {
  static async listBlockedUsers(blockerUserId) {
    if (!blockerUserId || !UUID_REGEX.test(String(blockerUserId))) {
      return { blockedUsers: [], blockedUserIds: [] };
    }

    const rows = await sequelize.query(
      `
      SELECT
        ub.blocked_user_id AS "blockedUserId",
        ub.reason AS "reason",
        ub.created_at AS "blockedAt",
        u.name AS "fullName",
        u.email AS "email"
      FROM user_blocks ub
      LEFT JOIN users u ON u.user_id = ub.blocked_user_id
      WHERE ub.blocker_user_id = :blockerUserId
      ORDER BY ub.created_at DESC
      `,
      {
        replacements: { blockerUserId },
        type: QueryTypes.SELECT,
      },
    );

    const blockedUsers = rows.map((row) => ({
      userId: row.blockedUserId,
      fullName: row.fullName || "Thành viên Picare",
      email: row.email || null,
      reason: row.reason || null,
      blockedAt: row.blockedAt ? new Date(row.blockedAt).toISOString() : null,
    }));

    return {
      blockedUsers,
      blockedUserIds: blockedUsers.map((item) => item.userId),
    };
  }

  static async blockUser(blockerUserId, blockedUserId, reason = null) {
    const cleanBlocker = String(blockerUserId || "").trim();
    const cleanBlocked = String(blockedUserId || "").trim();

    if (!UUID_REGEX.test(cleanBlocker) || !UUID_REGEX.test(cleanBlocked)) {
      throw new BadRequestException(
        ErrorCodes.BAD_REQUEST,
        "ID người dùng không hợp lệ",
      );
    }

    if (cleanBlocker === cleanBlocked) {
      throw new BadRequestException(ErrorCodes.CHAT_CANNOT_BLOCK_SELF);
    }

    const cleanReason =
      typeof reason === "string" && reason.trim()
        ? reason.trim().slice(0, 500)
        : null;

    await sequelize.query(
      `
      INSERT INTO user_blocks (blocker_user_id, blocked_user_id, reason, created_at)
      VALUES (:blockerUserId, :blockedUserId, :reason, NOW())
      ON CONFLICT (blocker_user_id, blocked_user_id)
      DO UPDATE SET
        reason = COALESCE(EXCLUDED.reason, user_blocks.reason),
        created_at = NOW()
      `,
      {
        replacements: {
          blockerUserId: cleanBlocker,
          blockedUserId: cleanBlocked,
          reason: cleanReason,
        },
        type: QueryTypes.INSERT,
      },
    );

    return {
      blockedUserId: cleanBlocked,
      blocked: true,
      blockedAt: new Date().toISOString(),
    };
  }

  static async unblockUser(blockerUserId, blockedUserId) {
    const cleanBlocker = String(blockerUserId || "").trim();
    const cleanBlocked = String(blockedUserId || "").trim();

    if (!UUID_REGEX.test(cleanBlocker) || !UUID_REGEX.test(cleanBlocked)) {
      throw new BadRequestException(
        ErrorCodes.BAD_REQUEST,
        "ID người dùng không hợp lệ",
      );
    }

    await sequelize.query(
      `
      DELETE FROM user_blocks
      WHERE blocker_user_id = :blockerUserId
        AND blocked_user_id = :blockedUserId
      `,
      {
        replacements: {
          blockerUserId: cleanBlocker,
          blockedUserId: cleanBlocked,
        },
        type: QueryTypes.DELETE,
      },
    );

    return {
      blockedUserId: cleanBlocked,
      blocked: false,
    };
  }

  /**
   * Returns whether either user has blocked the other in 1-on-1 chat/call contexts.
   * Gracefully fails open if table isn't migrated yet during rolling deployments.
   */
  static async isBlockedBetween(userA, userB) {
    if (
      !userA ||
      !userB ||
      !UUID_REGEX.test(String(userA)) ||
      !UUID_REGEX.test(String(userB))
    ) {
      return { blocked: false, blockedByA: false, blockedByB: false };
    }

    try {
      const rows = await sequelize.query(
        `
        SELECT blocker_user_id AS "blockerUserId", blocked_user_id AS "blockedUserId"
        FROM user_blocks
        WHERE (blocker_user_id = :userA AND blocked_user_id = :userB)
           OR (blocker_user_id = :userB AND blocked_user_id = :userA)
        `,
        {
          replacements: { userA, userB },
          type: QueryTypes.SELECT,
        },
      );

      const blockedByA = rows.some(
        (r) => String(r.blockerUserId) === String(userA),
      );
      const blockedByB = rows.some(
        (r) => String(r.blockerUserId) === String(userB),
      );
      return {
        blocked: blockedByA || blockedByB,
        blockedByA,
        blockedByB,
      };
    } catch (error) {
      if (error?.original?.code === "42P01") {
        return { blocked: false, blockedByA: false, blockedByB: false };
      }
      throw error;
    }
  }

  static async createReport({
    reporterUserId,
    targetType,
    targetId,
    targetUserId = null,
    conversationId = null,
    reasonCode,
    detail = null,
  }) {
    const cleanTargetType = String(targetType || "").trim();
    const cleanTargetId = String(targetId || "").trim().slice(0, 255);
    const cleanReasonCode = String(reasonCode || "").trim().toUpperCase();

    if (!VALID_REPORT_TARGET_TYPES.has(cleanTargetType) || !cleanTargetId) {
      throw new BadRequestException(
        ErrorCodes.BAD_REQUEST,
        "Đối tượng báo cáo không hợp lệ",
      );
    }

    if (!VALID_REPORT_REASON_CODES.has(cleanReasonCode)) {
      throw new BadRequestException(
        ErrorCodes.BAD_REQUEST,
        "Lý do báo cáo không hợp lệ",
      );
    }

    const cleanTargetUserId =
      targetUserId && UUID_REGEX.test(String(targetUserId).trim())
        ? String(targetUserId).trim()
        : null;
    const cleanConversationId =
      conversationId && UUID_REGEX.test(String(conversationId).trim())
        ? String(conversationId).trim()
        : null;
    const cleanDetail =
      typeof detail === "string" && detail.trim()
        ? detail.trim().slice(0, 1000)
        : null;

    const [created] = await sequelize.query(
      `
      INSERT INTO chat_safety_reports (
        reporter_user_id,
        target_type,
        target_id,
        target_user_id,
        conversation_id,
        reason_code,
        detail,
        status,
        created_at,
        updated_at
      )
      VALUES (
        :reporterUserId,
        :targetType,
        :targetId,
        :targetUserId,
        :conversationId,
        :reasonCode,
        :detail,
        'PENDING',
        NOW(),
        NOW()
      )
      RETURNING report_id AS "reportId", status, created_at AS "createdAt"
      `,
      {
        replacements: {
          reporterUserId,
          targetType: cleanTargetType,
          targetId: cleanTargetId,
          targetUserId: cleanTargetUserId,
          conversationId: cleanConversationId,
          reasonCode: cleanReasonCode,
          detail: cleanDetail,
        },
        type: QueryTypes.SELECT,
      },
    );

    return {
      reportId: created?.reportId,
      status: created?.status || "PENDING",
      slaHours: 24,
      createdAt: created?.createdAt
        ? new Date(created.createdAt).toISOString()
        : new Date().toISOString(),
    };
  }
}

module.exports = ChatSafetyService;
