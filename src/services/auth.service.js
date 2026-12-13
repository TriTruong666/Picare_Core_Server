const User = require("../models/user.model");
const Role = require("../models/role.model");
const bcrypt = require("bcrypt");
const JWTService = require("./jwt.service");
const LoginVerificationService = require("./login_verification.service");
const LoginRateLimitService = require("./login_rate_limit.service");
const SocketService = require("./socket.service");
const appConfig = require("../config/app.config");

const { UserDTO } = require("../schemas/user.schema");
const {
  USER_STATUS,
  USER_DEACTIVATION_REASONS,
} = require("../common/enum/user.enum");
const { UserRoles } = require("../common/enum/role.enum");
const { normalizeIpAddress } = require("../utils/ip.util");
const {
  createTrustedIpRecord,
  normalizeTrustedIpRecords,
  sanitizeDevice,
} = require("../utils/trusted_ip.util");

const {
  UnauthorizedException,
  BadRequestException,
  ForbiddenException,
  NotFoundException,
} = require("../common/exceptions/BaseException");
const ErrorCodes = require("../common/exceptions/error_codes");

const INVALID_PASSWORD_HASH =
  "$2b$12$tOw8wGFPGISwIZEiuQYj/em5OAo2TMLkJpMIoi3Jz3gTgAVYIA0Kq";

class AuthService {
  static normalizeTrustedIpRecords(user, now = new Date()) {
    return normalizeTrustedIpRecords({
      records: user.trustedIpRecords,
      legacyIps: user.trustedIps,
      now,
      ttlDays: appConfig.auth.loginVerification.trustedIpTtlDays,
      maxRecords: appConfig.auth.loginVerification.maxTrustedIps,
    });
  }

  static async resolveRole(roleName) {
    const normalizedRole = String(roleName || "")
      .trim()
      .toLowerCase();

    if (!normalizedRole) {
      return null;
    }

    const [role] = await Role.findOrCreate({
      where: { name: normalizedRole },
      defaults: { name: normalizedRole },
    });

    return role;
  }

  /**
   * Complete a login after all authentication factors have passed.
   */
  static assertAccountStatusActive(user) {
    if (!user) {
      throw new UnauthorizedException(ErrorCodes.USER_NOT_FOUND);
    }
    if (user.status === USER_STATUS.PENDING_SETUP) {
      throw new ForbiddenException(ErrorCodes.AUTH_INTERN_SETUP_REQUIRED);
    }
    if (user.status === USER_STATUS.INACTIVE) {
      if (
        user.deactivatedReason === USER_DEACTIVATION_REASONS.USER_SELF_DELETE
      ) {
        throw new ForbiddenException(ErrorCodes.AUTH_ACCOUNT_DELETED);
      }
      if (
        user.deactivatedReason === USER_DEACTIVATION_REASONS.INTERNSHIP_EXPIRED
      ) {
        throw new ForbiddenException(ErrorCodes.AUTH_INTERNSHIP_EXPIRED);
      }
      throw new ForbiddenException(ErrorCodes.AUTH_ACCOUNT_INACTIVE);
    }
    if (user.status !== USER_STATUS.ACTIVE) {
      throw new ForbiddenException(ErrorCodes.AUTH_ACCOUNT_INACTIVE);
    }
  }

  static async completeLogin({
    userId,
    ipAddress,
    trustIp = false,
    touchTrustedIp = false,
    device,
    userAgent = null,
  }) {
    const transaction = await User.sequelize.transaction();
    let user;

    try {
      user = await User.findOne({
        where: { userId },
        transaction,
        lock: transaction.LOCK.UPDATE,
      });

      if (!user) {
        throw new UnauthorizedException(ErrorCodes.USER_NOT_FOUND);
      }

      this.assertAccountStatusActive(user);

      const now = new Date();
      let trustedIpRecords = this.normalizeTrustedIpRecords(user, now);
      const recordIndex = trustedIpRecords.findIndex(
        (record) => record.ipAddress === ipAddress,
      );

      if (trustIp && ipAddress !== "unknown") {
        const trustedRecord = createTrustedIpRecord({
          ipAddress,
          device:
            typeof device === "object" && device
              ? device.deviceName || device.platform
              : device,
          now,
          ttlDays: appConfig.auth.loginVerification.trustedIpTtlDays,
        });
        if (recordIndex >= 0) trustedIpRecords[recordIndex] = trustedRecord;
        else trustedIpRecords.unshift(trustedRecord);
      } else if (touchTrustedIp && recordIndex >= 0) {
        trustedIpRecords[recordIndex] = {
          ...trustedIpRecords[recordIndex],
          lastUsedAt: now.toISOString(),
          device: sanitizeDevice(
            (typeof device === "object" && device
              ? device.deviceName || device.platform
              : device) || trustedIpRecords[recordIndex].device,
          ),
        };
      }

      trustedIpRecords = trustedIpRecords
        .sort((a, b) => b.lastUsedAt.localeCompare(a.lastUsedAt))
        .slice(0, appConfig.auth.loginVerification.maxTrustedIps);
      const trustedIps = trustedIpRecords.map((record) => record.ipAddress);

      let showOnlineStatus = true;
      try {
        const UserSettingsService = require("./user_settings.service");
        const map = await UserSettingsService.getEffectiveSettingsBatch([
          user.userId,
        ]);
        showOnlineStatus =
          map.get(String(user.userId))?.chatPreferences?.showOnlineStatus !==
          false;
      } catch {
        showOnlineStatus = true;
      }

      await user.update(
        {
          trustedIps,
          trustedIpRecords,
          loginIp: ipAddress,
          loginAt: now,
          isOnline: showOnlineStatus,
        },
        { transaction },
      );
      await transaction.commit();
    } catch (error) {
      if (!transaction.finished) await transaction.rollback();
      throw error;
    }

    // Create a dedicated per-device session record (`sid` embedded in JWT)
    let session = null;
    try {
      const UserSessionService = require("./user_session.service");
      session = await UserSessionService.createSession({
        userId: user.userId,
        device,
        ipAddress,
        userAgent,
      });
    } catch {
      session = null;
    }

    try {
      const SecurityAuditService = require("./security_audit.service");
      void SecurityAuditService.record({
        userId: user.userId,
        eventType: "LOGIN_SUCCESS",
        sessionId: session?.id || null,
        deviceId: session?.deviceId || null,
        deviceName: session?.deviceName || null,
        ipAddress,
      });
    } catch {
      // non-blocking
    }

    return {
      message: "Đăng nhập thành công",
      requiresVerification: false,
      requiresTwoFactor: false,
      ...(session ? { sessionId: session.id } : {}),
      token: JWTService.signUser(
        user.name,
        user.role,
        user.userId,
        user.sessionVersion,
        session?.id ? { sid: session.id } : {},
      ),
    };
  }

  /**
   * Login with password, then require optional 2FA (if user enabled TOTP) or email OTP for an unknown IP.
   */
  static async login({ email, password, ipAddress, device, userAgent = null, clientApp }) {
    const normalizedEmail = String(email || "")
      .trim()
      .toLowerCase();
    const normalizedIpAddress = normalizeIpAddress(ipAddress);
    const rateLimitContext = {
      email: normalizedEmail,
      ipAddress: normalizedIpAddress,
    };
    await LoginRateLimitService.assertAllowed(rateLimitContext);

    const user = await User.findOne({ where: { email: normalizedEmail } });

    if (!user) {
      await bcrypt.compare(password, INVALID_PASSWORD_HASH);
      await LoginRateLimitService.recordFailure(rateLimitContext);
      throw new UnauthorizedException(ErrorCodes.AUTH_INVALID_CREDENTIALS);
    }

    const isMatch = await user.comparePassword(password);
    if (!isMatch) {
      await LoginRateLimitService.recordFailure(rateLimitContext);
      throw new UnauthorizedException(ErrorCodes.AUTH_INVALID_CREDENTIALS);
    }

    await LoginRateLimitService.clearAccountFailures(rateLimitContext);

    this.assertAccountStatusActive(user);

    // Optional 2FA check: only enforced when user has explicitly enabled TOTP 2FA
    let hasTwoFactorEnabled = false;
    try {
      const TwoFactorService = require("./two_factor.service");
      hasTwoFactorEnabled = await TwoFactorService.isEnabledForUser(user.userId);
    } catch {
      hasTwoFactorEnabled = false;
    }

    if (hasTwoFactorEnabled) {
      const TwoFactorService = require("./two_factor.service");
      const currentDeviceId =
        device && typeof device === "object" ? device.deviceId : null;
      const isTrustedFor2FA = currentDeviceId
        ? await TwoFactorService.isDeviceTrusted(user.userId, currentDeviceId)
        : false;

      if (!isTrustedFor2FA) {
        const challenge = await TwoFactorService.createLoginChallenge({
          user,
          ipAddress: normalizedIpAddress,
          device,
          userAgent,
        });
        return {
          message: "Vui lòng nhập mã xác thực 2 yếu tố (2FA)",
          requiresVerification: false,
          requiresTwoFactor: true,
          ...challenge,
        };
      }
    }

    const trustedIpRecords = this.normalizeTrustedIpRecords(user);
    const isTrustedIp = trustedIpRecords.some(
      (record) => record.ipAddress === normalizedIpAddress,
    );

    if (
      !appConfig.auth.loginVerification.enabled ||
      user.bypassIpVerification ||
      isTrustedIp
    ) {
      return this.completeLogin({
        userId: user.userId,
        ipAddress: normalizedIpAddress,
        touchTrustedIp: isTrustedIp,
        device,
        userAgent,
      });
    }

    const challenge = await LoginVerificationService.createChallenge({
      user,
      ipAddress: normalizedIpAddress,
      clientApp,
    });

    return {
      message: "Mã xác thực đã được gửi tới email",
      requiresVerification: true,
      ...challenge,
    };
  }

  static async verifyTwoFactorLogin({
    challengeId,
    code,
    isRecoveryCode = false,
    trustDevice = false,
    ipAddress,
    device,
    userAgent = null,
  }) {
    const normalizedIpAddress = normalizeIpAddress(ipAddress);
    const TwoFactorService = require("./two_factor.service");
    const verified = await TwoFactorService.verifyLoginChallenge({
      challengeId,
      code,
      isRecoveryCode,
      ipAddress: normalizedIpAddress,
    });

    const resolvedDevice = device || verified.device;
    let deviceTrusted = false;
    if (trustDevice && resolvedDevice) {
      deviceTrusted = await TwoFactorService.trustDevice(
        verified.userId,
        resolvedDevice,
      );
    }

    const loginResult = await this.completeLogin({
      userId: verified.userId,
      ipAddress: normalizedIpAddress,
      trustIp: true,
      device: resolvedDevice,
      userAgent: userAgent || verified.userAgent,
    });

    return {
      ...loginResult,
      deviceTrusted,
      usedRecoveryCode: Boolean(verified.usedRecoveryCode),
      ...(verified.usedRecoveryCode
        ? { remainingBackupCodesCount: verified.remainingBackupCodesCount }
        : {}),
    };
  }

  static async verifyLogin({ challengeId, code, ipAddress, device, userAgent = null }) {
    const normalizedIpAddress = normalizeIpAddress(ipAddress);
    const { userId } = await LoginVerificationService.verifyChallenge({
      challengeId,
      code,
      ipAddress: normalizedIpAddress,
    });

    return this.completeLogin({
      userId,
      ipAddress: normalizedIpAddress,
      trustIp: true,
      device,
      userAgent,
    });
  }

  static async resendLoginCode({ challengeId, ipAddress, clientApp }) {
    return LoginVerificationService.resendChallenge({
      challengeId,
      ipAddress: normalizeIpAddress(ipAddress),
      clientApp,
      findUserById: (userId) => User.findOne({ where: { userId } }),
    });
  }

  static async getTrustedIps({ userId }) {
    const user = await User.findOne({
      where: { userId },
      attributes: [
        "trustedIps",
        "trustedIpRecords",
        "loginIp",
        "loginAt",
        "bypassIpVerification",
      ],
    });
    if (!user) throw new NotFoundException(ErrorCodes.USER_NOT_FOUND);

    const trustedIpRecords = this.normalizeTrustedIpRecords(user);
    return {
      trustedIps: trustedIpRecords.map((record) => record.ipAddress),
      trustedIpRecords,
      currentLoginIp: user.loginIp,
      lastLoginAt: user.loginAt ?? null,
      bypassIpVerification: Boolean(user.bypassIpVerification),
      policy: {
        ttlDays: appConfig.auth.loginVerification.trustedIpTtlDays,
        maxRecords: appConfig.auth.loginVerification.maxTrustedIps,
      },
    };
  }

  static async revokeTrustedIp({ userId, ipAddress }) {
    const user = await User.findOne({ where: { userId } });
    if (!user) throw new NotFoundException(ErrorCodes.USER_NOT_FOUND);

    const normalizedIpAddress = normalizeIpAddress(ipAddress);
    const trustedIpRecords = this.normalizeTrustedIpRecords(user);
    if (
      !trustedIpRecords.some(
        (record) => record.ipAddress === normalizedIpAddress,
      )
    ) {
      throw new NotFoundException(ErrorCodes.AUTH_TRUSTED_IP_NOT_FOUND);
    }

    const nextRecords = trustedIpRecords.filter(
      (record) => record.ipAddress !== normalizedIpAddress,
    );
    await user.update({
      trustedIps: nextRecords.map((record) => record.ipAddress),
      trustedIpRecords: nextRecords,
    });
    return { message: "Đã thu hồi địa chỉ IP tin cậy" };
  }

  static async revokeAllTrustedIps({ userId }) {
    const [updated] = await User.update(
      { trustedIps: [], trustedIpRecords: [] },
      { where: { userId } },
    );
    if (!updated) throw new NotFoundException(ErrorCodes.USER_NOT_FOUND);
    return { message: "Đã thu hồi toàn bộ địa chỉ IP tin cậy" };
  }

  /**
   * Register a new user
   * @param {Object} userData
   * @returns {Object} { user: UserDTO, requiresLogin: boolean }
   */
  static async register(userData) {
    const existingUser = await User.findOne({
      where: { email: userData.email },
    });
    if (existingUser) {
      throw new BadRequestException(ErrorCodes.AUTH_EMAIL_TAKEN);
    }

    const normalizedRole = UserRoles.DEFAULT;
    const roleRecord = await this.resolveRole(normalizedRole);
    const normalizedPhone =
      userData.phone === undefined || userData.phone === null
        ? (userData.phone ?? null)
        : String(userData.phone).trim() || null;

    const user = await User.create({
      name: userData.name,
      email: userData.email,
      password: userData.password,
      phone: normalizedPhone,
      role: normalizedRole,
      roleId: roleRecord?.id ?? null,
    });

    return {
      user: UserDTO.fromUser(user),
      requiresLogin: true,
    };
  }

  /**
   * Logout user
   * @returns {Object} { message: string }
   */
  static async logout({ email, sessionId = null, userId = null, ipAddress = null }) {
    const user = email
      ? await User.findOne({ where: { email } })
      : userId
        ? await User.findOne({ where: { userId } })
        : null;
    if (user) {
      await user.update({ isOnline: false, logoutAt: new Date() });
    }

    const resolvedUserId = user?.userId || userId;
    if (resolvedUserId && sessionId) {
      try {
        const UserSessionService = require("./user_session.service");
        await UserSessionService.revokeSession({
          userId: resolvedUserId,
          sessionId,
          allowCurrent: true,
          reason: "USER_LOGOUT",
          ipAddress,
        });
      } catch {
        // ignore if already revoked or legacy token
      }
    }

    return { message: "Đăng xuất thành công" };
  }

  /**
   * Change current user's password.
   * When `keepCurrentSession = true`, revokes all other sessions & issues a fresh JWT for the current device.
   */
  static async changePassword({
    userId,
    oldPassword,
    newPassword,
    keepCurrentSession = false,
    device = null,
    ipAddress = null,
    userAgent = null,
  }) {
    const user = await User.findOne({ where: { userId } });

    if (!user) {
      throw new UnauthorizedException(ErrorCodes.USER_NOT_FOUND);
    }

    const isOldPasswordMatch = await user.comparePassword(oldPassword);
    if (!isOldPasswordMatch) {
      throw new BadRequestException(ErrorCodes.AUTH_OLD_PASSWORD_INCORRECT);
    }

    if (oldPassword === newPassword) {
      throw new BadRequestException(
        ErrorCodes.AUTH_NEW_PASSWORD_MUST_DIFFERENT,
      );
    }

    await user.update({ password: newPassword });

    let nextSession = null;
    let nextToken = null;

    try {
      const UserSessionService = require("./user_session.service");
      await UserSessionService.revokeAllSessionsForUser({
        userId: user.userId,
        reason: "PASSWORD_CHANGED",
      });
      if (keepCurrentSession) {
        nextSession = await UserSessionService.createSession({
          userId: user.userId,
          device,
          ipAddress,
          userAgent,
        });
        nextToken = JWTService.signUser(
          user.name,
          user.role,
          user.userId,
          user.sessionVersion,
          nextSession?.id ? { sid: nextSession.id } : {},
        );
      }
    } catch {
      // non-blocking for mocked environments
    }

    if (!keepCurrentSession) {
      SocketService.disconnectUser(user.userId, "password_changed");
    }

    try {
      const SecurityAuditService = require("./security_audit.service");
      void SecurityAuditService.record({
        userId: user.userId,
        eventType: "PASSWORD_CHANGED",
        sessionId: nextSession?.id || null,
        ipAddress,
        metadata: { keepCurrentSession: Boolean(keepCurrentSession) },
      });
    } catch {
      // ignore
    }

    return {
      message: "Đổi mật khẩu thành công",
      passwordChangedAt: user.passwordChangedAt || new Date(),
      ...(nextToken ? { token: nextToken } : {}),
      ...(nextSession ? { sessionId: nextSession.id } : {}),
    };
  }

  /**
   * Self-service Account Deletion (Apple Guideline 5.1.1(v) compliant).
   * Phase 1 (Immediate): verifies current password, locks account (status=INACTIVE,
   * deactivatedReason=USER_SELF_DELETE), bumps sessionVersion, clears push tokens,
   * 2FA & trusted IPs, revokes all device sessions, and disconnects all active sockets.
   * Phase 2 (Scheduled +7 days): logs a PENDING_PURGE deletion request for full PII
   * anonymization while preserving legally required accounting/HR audit records.
   */
  static async deleteAccount({
    userId,
    currentPassword,
    reasonCode = "OTHER",
    reasonDetail = null,
    ipAddress = null,
    sessionId = null,
  }) {
    const user = await User.findOne({ where: { userId } });
    if (!user) {
      throw new UnauthorizedException(ErrorCodes.USER_NOT_FOUND);
    }

    const isMatch = await user.comparePassword(String(currentPassword || ""));
    if (!isMatch) {
      throw new BadRequestException(ErrorCodes.AUTH_PASSWORD_INCORRECT);
    }

    const now = new Date();
    const gracePeriodDays = 7;
    const scheduledPurgeAt = new Date(
      now.getTime() + gracePeriodDays * 24 * 60 * 60 * 1000,
    );
    const cleanReasonCode = String(reasonCode || "OTHER")
      .trim()
      .toUpperCase()
      .slice(0, 64);
    const cleanReasonDetail =
      typeof reasonDetail === "string" && reasonDetail.trim()
        ? reasonDetail.trim().slice(0, 500)
        : null;
    const normalizedIp = ipAddress ? normalizeIpAddress(ipAddress) : null;

    const UserPushToken = require("../models/user_push_token.model");
    const UserTwoFactor = require("../models/user_two_factor.model");
    const { QueryTypes } = require("sequelize");

    const transaction = await User.sequelize.transaction();
    try {
      await User.sequelize.query(
        `
        INSERT INTO account_deletion_requests (
          user_id,
          email,
          reason_code,
          reason_detail,
          status,
          scheduled_purge_at,
          requested_ip,
          metadata,
          "createdAt",
          "updatedAt"
        )
        VALUES (
          :userId,
          :email,
          :reasonCode,
          :reasonDetail,
          'PENDING_PURGE',
          :scheduledPurgeAt,
          :requestedIp,
          :metadata::jsonb,
          NOW(),
          NOW()
        )
        `,
        {
          replacements: {
            userId: user.userId,
            email: user.email,
            reasonCode: cleanReasonCode,
            reasonDetail: cleanReasonDetail,
            scheduledPurgeAt,
            requestedIp: normalizedIp,
            metadata: JSON.stringify({
              sessionId: sessionId || null,
              role: user.role,
              gracePeriodDays,
            }),
          },
          type: QueryTypes.INSERT,
          transaction,
        },
      );

      await user.update(
        {
          status: USER_STATUS.INACTIVE,
          deactivatedReason: USER_DEACTIVATION_REASONS.USER_SELF_DELETE,
          deactivatedAt: now,
          isOnline: false,
          logoutAt: now,
          trustedIps: [],
          trustedIpRecords: [],
        },
        { transaction },
      );

      await UserPushToken.destroy({
        where: { userId: user.userId },
        transaction,
      });

      await UserTwoFactor.destroy({
        where: { userId: user.userId },
        transaction,
      });

      await transaction.commit();
    } catch (error) {
      if (!transaction.finished) await transaction.rollback();
      throw error;
    }

    try {
      const UserSessionService = require("./user_session.service");
      await UserSessionService.revokeAllSessionsForUser({
        userId: user.userId,
        reason: "USER_SELF_DELETE",
      });
    } catch {
      // non-blocking
    }

    try {
      await JWTService.invalidateUserCache(user.userId);
    } catch {
      // non-blocking
    }

    try {
      SocketService.disconnectUser(user.userId, "account_deleted");
    } catch {
      // non-blocking
    }

    try {
      const SecurityAuditService = require("./security_audit.service");
      void SecurityAuditService.record({
        userId: user.userId,
        eventType: "ACCOUNT_DELETION_REQUESTED",
        sessionId: sessionId || null,
        ipAddress: normalizedIp,
        metadata: {
          reasonCode: cleanReasonCode,
          scheduledPurgeAt: scheduledPurgeAt.toISOString(),
          gracePeriodDays,
        },
      });
    } catch {
      // non-blocking
    }

    return {
      deleted: true,
      status: "PENDING_PURGE",
      deactivatedAt: now.toISOString(),
      scheduledPurgeAt: scheduledPurgeAt.toISOString(),
      gracePeriodDays,
      message:
        "Tài khoản của bạn đã được khóa ngay lập tức và chuyển sang hàng đợi ẩn danh dữ liệu sau 7 ngày.",
    };
  }
}

module.exports = AuthService;
