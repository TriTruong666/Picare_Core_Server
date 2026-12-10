const jwt = require("jsonwebtoken");
const appConfig = require("../config/app.config");

const AUTH_USER_CACHE_PREFIX = "picare:auth:user:";
const AUTH_USER_CACHE_TTL_SECONDS = Math.max(
  10,
  Number.parseInt(process.env.AUTH_USER_CACHE_TTL_SECONDS || "45", 10) || 45,
);

const getReadyRedis = () => {
  try {
    const redis = require("../config/redis.config");
    return redis && redis.status === "ready" ? redis : null;
  } catch {
    return null;
  }
};

class JWTService {
  static async invalidateUserCache(userId) {
    if (!userId) return;
    const redis = getReadyRedis();
    if (!redis) return;
    try {
      await redis.del(`${AUTH_USER_CACHE_PREFIX}${String(userId)}`);
    } catch {
      // Non-fatal: cache entry will naturally expire within TTL.
    }
  }

  /**
   * Sign a token with custom payload
   * @param {Object} payload
   * @param {Object|string} [options]
   * @returns {string} token
   */
  static signJson(payload, options = {}) {
    const signOptions =
      typeof options === "string" ? { expiresIn: options } : options;
    return jwt.sign(payload, appConfig.jwt.secret, {
      expiresIn: appConfig.jwt.expiresIn,
      ...signOptions,
    });
  }

  /**
   * Sign a token for user with specific payload: name and role
   * @param {string} name
   * @param {string} role
   * @param {string} userId
   * @param {number} [sessionVersion]
   * @param {Object} [options]
   * @returns {string} token
   */
  static signUser(name, role, userId, sessionVersion = 0, options = {}) {
    const safeOpts =
      options && typeof options === "object" ? { ...options } : {};
    const sid = safeOpts.sid ? String(safeOpts.sid) : undefined;
    delete safeOpts.sid;

    const payload = {
      name,
      role,
      userId,
      sessionVersion: Number(sessionVersion || 0),
      ...(sid ? { sid } : {}),
    };

    return this.signJson(payload, safeOpts);
  }

  /**
   * Verify a token
   * @param {string} token
   * @returns {Object|null} payload or null if invalid
   */
  static verify(token) {
    try {
      return jwt.verify(token, appConfig.jwt.secret);
    } catch (error) {
      return null;
    }
  }

  /**
   * Verify a user JWT against the current account state.
   * Existing tokens without sessionVersion are treated as version 0.
   */
  static async verifyUserSession(token) {
    const decoded = this.verify(token);
    if (!decoded?.userId) return null;

    // 1. Resolve user state from short-TTL Redis cache before hitting Postgres
    const cacheKey = `${AUTH_USER_CACHE_PREFIX}${decoded.userId}`;
    const redis = getReadyRedis();
    let user = null;
    if (redis) {
      try {
        const cached = await redis.get(cacheKey);
        if (cached) {
          user = JSON.parse(cached);
        }
      } catch {
        // Fallback to DB on Redis read/parse error
      }
    }

    if (!user) {
      // Lazy import avoids a module cycle while AuthService is issuing tokens.
      const User = require("../models/user.model");
      const dbUser = await User.findOne({
        where: { userId: decoded.userId },
        attributes: ["userId", "name", "role", "status", "sessionVersion"],
        raw: true,
      });
      if (!dbUser) {
        return null;
      }
      user = {
        userId: dbUser.userId,
        name: dbUser.name,
        role: dbUser.role,
        status: dbUser.status,
        sessionVersion: Number(dbUser.sessionVersion || 0),
      };
      if (redis) {
        redis
          .set(cacheKey, JSON.stringify(user), "EX", AUTH_USER_CACHE_TTL_SECONDS)
          .catch(() => {});
      }
    }

    if (
      !user ||
      user.status !== "ACTIVE" ||
      Number(decoded.sessionVersion || 0) !== Number(user.sessionVersion || 0)
    ) {
      return null;
    }

    // Per-device session check when JWT carries `sid` (100% backward-compatible with legacy tokens without `sid`)
    if (decoded.sid) {
      try {
        const UserSessionService = require("./user_session.service");
        const active = await UserSessionService.isSessionActive(
          decoded.sid,
          user.userId,
        );
        if (!active) {
          return null;
        }
      } catch {
        return null;
      }
    }

    return {
      ...decoded,
      name: user.name,
      role: user.role,
      sessionVersion: Number(user.sessionVersion || 0),
    };
  }
}

module.exports = JWTService;
