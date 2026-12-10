"use strict";

const { Op } = require("sequelize");
const redis = require("../config/redis.config");
const User = require("../models/user.model");
const UserSettings = require("../models/user_settings.model");
const UserTwoFactor = require("../models/user_two_factor.model");
const UserSession = require("../models/user_session.model");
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
  isWithinQuietHours,
} = require("../common/constants/settings.constants");

const SETTINGS_CACHE_TTL_SECONDS = 60;
const SETTINGS_CACHE_PREFIX = "picare:user_settings:";

function buildDefaultNormalizedSettings(userId) {
  return {
    id: null,
    userId,
    themeMode: "auto",
    notificationPreferences: cloneDefaultNotificationPreferences(),
    chatPreferences: cloneDefaultChatPreferences(),
    securityPreferences: cloneDefaultSecurityPreferences(),
    callPreferences: cloneDefaultCallPreferences(),
    version: 1,
    updatedAt: null,
  };
}

class UserSettingsService {
  static cacheKey(userId) {
    return `${SETTINGS_CACHE_PREFIX}${String(userId)}`;
  }

  static async invalidateCache(userId) {
    if (!userId) return;
    try {
      await redis.del(this.cacheKey(userId));
    } catch {
      // non-blocking cache invalidation
    }
  }

  static async getOrCreateRow(userId) {
    let row = await UserSettings.findOne({ where: { userId } });
    if (row) return row;

    try {
      row = await UserSettings.create({
        userId,
        themeMode: "auto",
        notificationPreferences: cloneDefaultNotificationPreferences(),
        chatPreferences: cloneDefaultChatPreferences(),
        securityPreferences: cloneDefaultSecurityPreferences(),
        callPreferences: cloneDefaultCallPreferences(),
        version: 1,
      });
      return row;
    } catch (err) {
      if (err?.name === "SequelizeUniqueConstraintError") {
        const existing = await UserSettings.findOne({ where: { userId } });
        if (existing) return existing;
      }
      throw err;
    }
  }

  static async getSettings(userId) {
    const row = await this.getOrCreateRow(userId);
    const normalized = row.toNormalizedJSON();
    try {
      await redis.set(
        this.cacheKey(userId),
        JSON.stringify(normalized),
        "EX",
        SETTINGS_CACHE_TTL_SECONDS,
      );
    } catch {
      // ignore cache write failure
    }
    return normalized;
  }

  /**
   * Returns both normalized `user_settings` and a concise `securitySummary`
   * so the Mobile Settings main screen hydrates in a single round-trip.
   */
  static async getSettingsWithSummary(userId, currentSessionId = null) {
    const now = new Date();
    const [settings, user, twoFactor, activeSessions] = await Promise.all([
      this.getSettings(userId),
      User.findOne({
        where: { userId },
        attributes: ["userId", "passwordChangedAt", "bypassIpVerification"],
      }),
      UserTwoFactor.findOne({ where: { userId } }),
      UserSession.findAll({
        where: {
          userId,
          revokedAt: null,
          expiresAt: { [Op.gt]: now },
        },
        attributes: [
          "id",
          "deviceId",
          "biometricEnabled",
          "biometricType",
          "biometricEnabledAt",
        ],
      }),
    ]);

    const currentSession = currentSessionId
      ? activeSessions.find((s) => String(s.id) === String(currentSessionId))
      : null;
    const tfStatus = twoFactor
      ? twoFactor.toSafeStatusJSON()
      : {
          isEnabled: false,
          method: "totp",
          hasPendingSetup: false,
          enabledAt: null,
          lastVerifiedAt: null,
          remainingBackupCodesCount: 0,
          totalBackupCodesCount: 0,
          isLocked: false,
          lockedUntil: null,
        };

    return {
      settings,
      securitySummary: {
        has2FA: tfStatus.isEnabled,
        twoFactorMethod: tfStatus.method,
        remainingBackupCodesCount: tfStatus.remainingBackupCodesCount,
        activeSessionsCount: activeSessions.length,
        passwordChangedAt: user?.passwordChangedAt || null,
        bypassIpVerification: Boolean(user?.bypassIpVerification),
        currentSessionId: currentSession?.id || currentSessionId || null,
        currentDeviceBiometricEnabled: Boolean(currentSession?.biometricEnabled),
        currentDeviceBiometricType: currentSession?.biometricType || null,
      },
    };
  }

  static async updateSettings(userId, patch = {}) {
    const row = await this.getOrCreateRow(userId);
    const current = row.toNormalizedJSON();

    const nextThemeMode =
      typeof patch.themeMode === "string" && THEME_MODES.includes(patch.themeMode)
        ? patch.themeMode
        : current.themeMode;

    const nextNotificationPreferences = patch.notificationPreferences
      ? normalizeNotificationPreferences(
          patch.notificationPreferences,
          current.notificationPreferences,
        )
      : current.notificationPreferences;

    const nextChatPreferences = patch.chatPreferences
      ? normalizeChatPreferences(patch.chatPreferences, current.chatPreferences)
      : current.chatPreferences;

    const nextSecurityPreferences = patch.securityPreferences
      ? normalizeSecurityPreferences(
          patch.securityPreferences,
          current.securityPreferences,
        )
      : current.securityPreferences;

    const nextCallPreferences = patch.callPreferences
      ? normalizeCallPreferences(patch.callPreferences, current.callPreferences)
      : current.callPreferences;

    await row.update({
      themeMode: nextThemeMode,
      notificationPreferences: nextNotificationPreferences,
      chatPreferences: nextChatPreferences,
      securityPreferences: nextSecurityPreferences,
      callPreferences: nextCallPreferences,
      version: Number(row.version || 1) + 1,
    });

    const updated = row.toNormalizedJSON();
    try {
      await redis.set(
        this.cacheKey(userId),
        JSON.stringify(updated),
        "EX",
        SETTINGS_CACHE_TTL_SECONDS,
      );
    } catch {
      // ignore
    }

    // Keep User.isOnline synchronized with `chatPreferences.showOnlineStatus`
    if (
      patch &&
      typeof patch.chatPreferences === "object" &&
      patch.chatPreferences !== null &&
      typeof patch.chatPreferences.showOnlineStatus === "boolean"
    ) {
      try {
        const SocketService = require("./socket.service");
        const nextOnline =
          updated.chatPreferences.showOnlineStatus &&
          Boolean(SocketService.connectedUsers?.has(userId));
        await User.update(
          { isOnline: nextOnline },
          { where: { userId } },
        );
      } catch {
        // non-blocking
      }
    }

    // Real-time sync across user's other active devices (Mobile <-> Web)
    try {
      const SocketService = require("./socket.service");
      SocketService.emitToUser(userId, "settings:updated", {
        source: "core",
        settings: updated,
      });
    } catch {
      // non-blocking
    }

    return updated;
  }

  static async resetSettings(userId, scope = "all") {
    const row = await this.getOrCreateRow(userId);
    const normalizedScope = String(scope || "all").toLowerCase();
    const patch = { version: Number(row.version || 1) + 1 };

    if (normalizedScope === "all" || normalizedScope === "notifications") {
      patch.notificationPreferences = cloneDefaultNotificationPreferences();
    }
    if (normalizedScope === "all" || normalizedScope === "chat") {
      patch.chatPreferences = cloneDefaultChatPreferences();
    }
    if (normalizedScope === "all" || normalizedScope === "security") {
      patch.securityPreferences = cloneDefaultSecurityPreferences();
    }
    if (normalizedScope === "all" || normalizedScope === "call") {
      patch.callPreferences = cloneDefaultCallPreferences();
    }
    if (normalizedScope === "all" || normalizedScope === "theme") {
      patch.themeMode = "auto";
    }

    await row.update(patch);
    const updated = row.toNormalizedJSON();
    await this.invalidateCache(userId);

    try {
      const SocketService = require("./socket.service");
      SocketService.emitToUser(userId, "settings:updated", {
        source: "core",
        settings: updated,
      });
    } catch {
      // ignore
    }

    return updated;
  }

  /**
   * High-speed batch loader used by `PushNotificationService` and `ChatService`.
   * Reads Redis first, queries DB in a single `IN (...)` batch for misses, and falls back safely to defaults.
   */
  static async getEffectiveSettingsBatch(userIds = []) {
    const uniqueIds = [
      ...new Set((userIds || []).map((id) => String(id || "").trim()).filter(Boolean)),
    ];
    const result = new Map();
    if (uniqueIds.length === 0) return result;

    const missingIds = [];
    try {
      const keys = uniqueIds.map((id) => this.cacheKey(id));
      const cachedValues = await redis.mget(...keys);
      for (let i = 0; i < uniqueIds.length; i += 1) {
        const raw = cachedValues?.[i];
        if (raw) {
          try {
            result.set(uniqueIds[i], JSON.parse(raw));
            continue;
          } catch {
            // fall through to DB
          }
        }
        missingIds.push(uniqueIds[i]);
      }
    } catch {
      missingIds.push(...uniqueIds);
    }

    if (missingIds.length > 0) {
      try {
        const rows = await UserSettings.findAll({
          where: { userId: { [Op.in]: missingIds } },
        });
        const byUser = new Map(
          rows.map((r) => [String(r.userId), r.toNormalizedJSON()]),
        );

        const pipeline = typeof redis.pipeline === "function" ? redis.pipeline() : null;
        for (const uid of missingIds) {
          const effective = byUser.get(uid) || buildDefaultNormalizedSettings(uid);
          result.set(uid, effective);
          if (pipeline) {
            pipeline.set(
              this.cacheKey(uid),
              JSON.stringify(effective),
              "EX",
              SETTINGS_CACHE_TTL_SECONDS,
            );
          }
        }
        if (pipeline) {
          await pipeline.exec().catch(() => {});
        }
      } catch {
        for (const uid of missingIds) {
          if (!result.has(uid)) {
            result.set(uid, buildDefaultNormalizedSettings(uid));
          }
        }
      }
    }

    return result;
  }
}

module.exports = UserSettingsService;
module.exports.isWithinQuietHours = isWithinQuietHours;
module.exports.buildDefaultNormalizedSettings = buildDefaultNormalizedSettings;
