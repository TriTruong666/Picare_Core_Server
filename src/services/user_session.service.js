"use strict";

const crypto = require("crypto");
const { Op } = require("sequelize");
const redis = require("../config/redis.config");
const appConfig = require("../config/app.config");
const UserSession = require("../models/user_session.model");
const UserPushToken = require("../models/user_push_token.model");
const SocketService = require("./socket.service");
const SecurityAuditService = require("./security_audit.service");
const {
  SESSION_PLATFORMS,
  BIOMETRIC_TYPES,
} = require("../common/constants/settings.constants");
const {
  BadRequestException,
  NotFoundException,
} = require("../common/exceptions/BaseException");
const ErrorCodes = require("../common/exceptions/error_codes");

const SESSION_REVOKED_PREFIX = "picare:session:revoked:";
const SESSION_ACTIVE_PREFIX = "picare:session:active:";
const SESSION_TOUCH_PREFIX = "picare:session:touched:";
const SESSION_ACTIVE_CACHE_TTL = 30; // seconds
const SESSION_TOUCH_INTERVAL_SECONDS = 5 * 60; // throttle DB writes to once per 5 min
const SESSION_REVOKED_TTL_SECONDS = 25 * 60 * 60; // > 24h JWT expiry

function parseJwtDurationMs(expiresIn) {
  if (typeof expiresIn === "number" && Number.isFinite(expiresIn)) {
    return expiresIn * 1000;
  }
  const str = String(expiresIn || "1d").trim().toLowerCase();
  const match = str.match(/^(\d+)\s*([smhd])?$/);
  if (!match) return 24 * 60 * 60 * 1000;
  const amount = Number(match[1]);
  const unit = match[2] || "s";
  const mult =
    unit === "d"
      ? 86_400_000
      : unit === "h"
        ? 3_600_000
        : unit === "m"
          ? 60_000
          : 1000;
  return Math.max(60_000, amount * mult);
}

function normalizeDeviceMeta(device, userAgent = "") {
  const ua = String(userAgent || "");
  if (device && typeof device === "object") {
    const rawPlatform = String(device.platform || "").toLowerCase();
    const platform = SESSION_PLATFORMS.includes(rawPlatform)
      ? rawPlatform
      : ua.toLowerCase().includes("iphone") || ua.toLowerCase().includes("ipad")
        ? "ios"
        : ua.toLowerCase().includes("android")
          ? "android"
          : ua
            ? "web"
            : "unknown";
    const deviceId = String(device.deviceId || "").trim().slice(0, 128) ||
      `web-${crypto.createHash("sha256").update(`${platform}:${device.deviceName || ua}`).digest("hex").slice(0, 24)}`;
    return {
      deviceId,
      deviceName: String(device.deviceName || "").trim().slice(0, 160) || "Thiết bị chưa rõ",
      deviceModel: device.deviceModel ? String(device.deviceModel).trim().slice(0, 120) : null,
      platform,
      osVersion: device.osVersion ? String(device.osVersion).trim().slice(0, 64) : null,
      appVersion: device.appVersion ? String(device.appVersion).trim().slice(0, 32) : null,
    };
  }

  const label = String(device || "").trim() || "Trình duyệt Web";
  const lower = `${label} ${ua}`.toLowerCase();
  const platform = lower.includes("iphone") || lower.includes("ipad") || lower.includes("ios")
    ? "ios"
    : lower.includes("android")
      ? "android"
      : lower.includes("chrome") ||
          lower.includes("safari") ||
          lower.includes("firefox") ||
          lower.includes("edge") ||
          lower.includes("mozilla") ||
          lower.includes("web")
        ? "web"
        : "unknown";
  const deviceId = `dev-${crypto
    .createHash("sha256")
    .update(`${platform}:${label}:${ua.slice(0, 120)}`)
    .digest("hex")
    .slice(0, 24)}`;
  return {
    deviceId,
    deviceName: label.slice(0, 160),
    deviceModel: null,
    platform,
    osVersion: null,
    appVersion: null,
  };
}

class UserSessionService {
  static async createSession({
    userId,
    device = null,
    ipAddress = null,
    userAgent = null,
    expiresIn = appConfig.jwt?.expiresIn || "1d",
  }) {
    const meta = normalizeDeviceMeta(device, userAgent);
    const now = new Date();
    const expiresAt = new Date(now.getTime() + parseJwtDurationMs(expiresIn));

    // Preserve biometric flag if this exact physical device already had an active session
    let carriedBiometricEnabled = false;
    let carriedBiometricType = null;
    let carriedBiometricAt = null;

    try {
      const previousSameDevice = await UserSession.findAll({
        where: {
          userId,
          deviceId: meta.deviceId,
          revokedAt: null,
        },
        order: [["lastActiveAt", "DESC"]],
      });

      if (previousSameDevice.length > 0) {
        const latest = previousSameDevice[0];
        if (latest.biometricEnabled) {
          carriedBiometricEnabled = true;
          carriedBiometricType = latest.biometricType || null;
          carriedBiometricAt = latest.biometricEnabledAt || now;
        }
        // Rotate previous sessions on the exact same device cleanly
        const oldIds = previousSameDevice.map((s) => s.id);
        await UserSession.update(
          { revokedAt: now, revokedReason: "USER_LOGOUT" },
          { where: { id: { [Op.in]: oldIds } } },
        );
        await Promise.all(
          oldIds.map((oldId) => this._markRevokedInCache(oldId)),
        );
      }
    } catch {
      // ignore non-critical previous device lookup error
    }

    const session = await UserSession.create({
      userId,
      deviceId: meta.deviceId,
      deviceName: meta.deviceName,
      deviceModel: meta.deviceModel,
      platform: meta.platform,
      osVersion: meta.osVersion,
      appVersion: meta.appVersion,
      ipAddress: ipAddress ? String(ipAddress).slice(0, 100) : null,
      userAgent: userAgent ? String(userAgent).slice(0, 500) : null,
      biometricEnabled: carriedBiometricEnabled,
      biometricType: carriedBiometricType,
      biometricEnabledAt: carriedBiometricAt,
      lastActiveAt: now,
      expiresAt,
    });

    try {
      await redis.set(
        `${SESSION_ACTIVE_PREFIX}${session.id}`,
        String(userId),
        "EX",
        SESSION_ACTIVE_CACHE_TTL,
      );
    } catch {
      // non-blocking
    }

    return session;
  }

  static async _markRevokedInCache(sessionId) {
    if (!sessionId) return;
    try {
      await Promise.all([
        redis.del(`${SESSION_ACTIVE_PREFIX}${sessionId}`),
        redis.set(
          `${SESSION_REVOKED_PREFIX}${sessionId}`,
          "1",
          "EX",
          SESSION_REVOKED_TTL_SECONDS,
        ),
      ]);
    } catch {
      // non-blocking
    }
  }

  /**
   * Fast session liveness check used by `JWTService.verifyUserSession` whenever JWT contains `sid`.
   */
  static async isSessionActive(sessionId, userId) {
    if (!sessionId || !userId) return false;
    const sid = String(sessionId);
    const uid = String(userId);

    try {
      const revoked = await redis.get(`${SESSION_REVOKED_PREFIX}${sid}`);
      if (revoked) return false;

      const cachedOwner = await redis.get(`${SESSION_ACTIVE_PREFIX}${sid}`);
      if (cachedOwner && cachedOwner === uid) {
        this._touchLastActiveThrottled(sid);
        return true;
      }
    } catch {
      // fall through to DB
    }

    const session = await UserSession.findOne({
      where: {
        id: sid,
        userId: uid,
        revokedAt: null,
        expiresAt: { [Op.gt]: new Date() },
      },
      attributes: ["id", "userId"],
    });

    if (!session) {
      await this._markRevokedInCache(sid);
      return false;
    }

    try {
      await redis.set(
        `${SESSION_ACTIVE_PREFIX}${sid}`,
        uid,
        "EX",
        SESSION_ACTIVE_CACHE_TTL,
      );
    } catch {
      // ignore
    }

    this._touchLastActiveThrottled(sid);
    return true;
  }

  static _touchLastActiveThrottled(sessionId) {
    const touchKey = `${SESSION_TOUCH_PREFIX}${sessionId}`;
    redis
      .set(touchKey, "1", "EX", SESSION_TOUCH_INTERVAL_SECONDS, "NX")
      .then((acquired) => {
        if (acquired === "OK") {
          return UserSession.update(
            { lastActiveAt: new Date() },
            { where: { id: sessionId, revokedAt: null } },
          );
        }
        return null;
      })
      .catch(() => {});
  }

  static async listActiveSessions(userId, currentSessionId = null) {
    const rows = await UserSession.findAll({
      where: {
        userId,
        revokedAt: null,
        expiresAt: { [Op.gt]: new Date() },
      },
      order: [["lastActiveAt", "DESC"]],
    });

    const items = rows.map((row) => row.toPublicJSON(currentSessionId));
    items.sort((a, b) => {
      if (a.isCurrent && !b.isCurrent) return -1;
      if (!a.isCurrent && b.isCurrent) return 1;
      return new Date(b.lastActiveAt).getTime() - new Date(a.lastActiveAt).getTime();
    });

    return {
      sessions: items,
      total: items.length,
      currentSessionId: currentSessionId || null,
    };
  }

  static async updateCurrentSessionBiometric({
    userId,
    sessionId,
    enabled,
    biometricType = null,
    ipAddress = null,
  }) {
    if (!sessionId) {
      throw new BadRequestException(ErrorCodes.AUTH_CURRENT_SESSION_REQUIRED);
    }

    const session = await UserSession.findOne({
      where: {
        id: sessionId,
        userId,
        revokedAt: null,
      },
    });
    if (!session) {
      throw new NotFoundException(ErrorCodes.AUTH_SESSION_NOT_FOUND);
    }

    const normalizedEnabled = Boolean(enabled);
    const normalizedType =
      normalizedEnabled && biometricType && BIOMETRIC_TYPES.includes(biometricType)
        ? biometricType
        : normalizedEnabled
          ? session.biometricType || "face_id"
          : null;

    await session.update({
      biometricEnabled: normalizedEnabled,
      biometricType: normalizedType,
      biometricEnabledAt: normalizedEnabled ? new Date() : null,
    });

    await SecurityAuditService.record({
      userId,
      eventType: normalizedEnabled ? "BIOMETRIC_ENABLED" : "BIOMETRIC_DISABLED",
      sessionId: session.id,
      deviceId: session.deviceId,
      deviceName: session.deviceName,
      ipAddress,
      metadata: { biometricType: normalizedType },
    });

    return session.toPublicJSON(sessionId);
  }

  static async revokeSession({
    userId,
    sessionId,
    currentSessionId = null,
    reason = "REMOTE_REVOKE",
    ipAddress = null,
    allowCurrent = false,
  }) {
    if (
      !allowCurrent &&
      currentSessionId &&
      String(sessionId) === String(currentSessionId)
    ) {
      throw new BadRequestException(
        ErrorCodes.AUTH_CANNOT_REVOKE_CURRENT_SESSION,
      );
    }

    const session = await UserSession.findOne({
      where: {
        id: sessionId,
        userId,
        revokedAt: null,
      },
    });
    if (!session) {
      throw new NotFoundException(ErrorCodes.AUTH_SESSION_NOT_FOUND);
    }

    await session.update({
      revokedAt: new Date(),
      revokedReason: reason,
      biometricEnabled: false,
    });

    await this._markRevokedInCache(session.id);

    // Disable push notifications for this device immediately
    if (session.deviceId) {
      await UserPushToken.update(
        { isActive: false },
        { where: { userId, deviceId: session.deviceId } },
      ).catch(() => {});

      // Remote revoke / security revoke also removes 2FA trust for that device;
      // normal USER_LOGOUT keeps 2FA device trust so next login on the saved device skips 2FA.
      if (reason !== "USER_LOGOUT") {
        try {
          const TwoFactorService = require("./two_factor.service");
          await TwoFactorService.revokeTrustedDevices(userId, [session.deviceId]);
        } catch {
          // non-blocking
        }
      }
    }

    // Disconnect only sockets belonging to this specific session
    if (typeof SocketService.disconnectSession === "function") {
      SocketService.disconnectSession(userId, session.id, reason.toLowerCase());
    }

    await SecurityAuditService.record({
      userId,
      eventType: "SESSION_REVOKED",
      sessionId: session.id,
      deviceId: session.deviceId,
      deviceName: session.deviceName,
      ipAddress,
      metadata: { reason },
    });

    return { revokedSessionId: session.id, deviceName: session.deviceName };
  }

  static async revokeOtherSessions({
    userId,
    currentSessionId = null,
    reason = "REMOTE_REVOKE",
    ipAddress = null,
  }) {
    const where = {
      userId,
      revokedAt: null,
      ...(currentSessionId ? { id: { [Op.ne]: currentSessionId } } : {}),
    };

    const targetSessions = await UserSession.findAll({
      where,
      attributes: ["id", "deviceId", "deviceName"],
    });

    if (targetSessions.length === 0) {
      return { revokedCount: 0 };
    }

    const targetIds = targetSessions.map((s) => s.id);
    const targetDeviceIds = [
      ...new Set(targetSessions.map((s) => s.deviceId).filter(Boolean)),
    ];

    await UserSession.update(
      {
        revokedAt: new Date(),
        revokedReason: reason,
        biometricEnabled: false,
      },
      { where: { id: { [Op.in]: targetIds } } },
    );

    await Promise.all(targetIds.map((sid) => this._markRevokedInCache(sid)));

    if (targetDeviceIds.length > 0) {
      await UserPushToken.update(
        { isActive: false },
        {
          where: {
            userId,
            deviceId: { [Op.in]: targetDeviceIds },
          },
        },
      ).catch(() => {});

      try {
        const TwoFactorService = require("./two_factor.service");
        await TwoFactorService.revokeTrustedDevices(userId, targetDeviceIds);
      } catch {
        // non-blocking
      }
    }

    if (typeof SocketService.disconnectSession === "function") {
      for (const sid of targetIds) {
        SocketService.disconnectSession(userId, sid, reason.toLowerCase());
      }
    }

    await SecurityAuditService.record({
      userId,
      eventType: "ALL_SESSIONS_REVOKED",
      sessionId: currentSessionId || null,
      ipAddress,
      metadata: { revokedCount: targetIds.length, reason },
    });

    return { revokedCount: targetIds.length };
  }

  static async revokeAllSessionsForUser({
    userId,
    reason = "PASSWORD_CHANGED",
    exceptSessionId = null,
  }) {
    return this.revokeOtherSessions({
      userId,
      currentSessionId: exceptSessionId,
      reason,
    });
  }
}

module.exports = UserSessionService;
module.exports.normalizeDeviceMeta = normalizeDeviceMeta;
module.exports.parseJwtDurationMs = parseJwtDurationMs;
