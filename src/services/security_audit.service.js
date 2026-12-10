"use strict";

const SecurityAuditLog = require("../models/security_audit_log.model");
const { SECURITY_AUDIT_EVENTS } = require("../common/constants/settings.constants");

class SecurityAuditService {
  /**
   * Non-blocking audit recorder: never breaks login/settings if logging hits a transient DB issue.
   */
  static async record({
    userId,
    eventType,
    sessionId = null,
    deviceId = null,
    deviceName = null,
    ipAddress = null,
    metadata = {},
  }) {
    if (!userId || !SECURITY_AUDIT_EVENTS.includes(eventType)) {
      return null;
    }
    try {
      return await SecurityAuditLog.create({
        userId,
        eventType,
        sessionId: sessionId || null,
        deviceId: deviceId ? String(deviceId).slice(0, 128) : null,
        deviceName: deviceName ? String(deviceName).slice(0, 160) : null,
        ipAddress: ipAddress ? String(ipAddress).slice(0, 100) : null,
        metadata: metadata && typeof metadata === "object" ? metadata : {},
      });
    } catch (err) {
      console.warn(
        `[SECURITY_AUDIT]: Failed to record ${eventType} for ${userId}:`,
        err?.message || err,
      );
      return null;
    }
  }

  static async listRecent(userId, limit = 25) {
    const safeLimit = Math.min(Math.max(1, Number(limit) || 25), 100);
    const rows = await SecurityAuditLog.findAll({
      where: { userId },
      order: [["createdAt", "DESC"]],
      limit: safeLimit,
    });
    return rows.map((row) => ({
      id: row.id,
      eventType: row.eventType,
      sessionId: row.sessionId || null,
      deviceId: row.deviceId || null,
      deviceName: row.deviceName || null,
      ipAddress: row.ipAddress || null,
      metadata: row.metadata || {},
      createdAt: row.createdAt,
    }));
  }
}

module.exports = SecurityAuditService;
