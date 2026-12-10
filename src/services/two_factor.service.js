"use strict";

const crypto = require("crypto");
const QRCode = require("qrcode");
const redis = require("../config/redis.config");
const appConfig = require("../config/app.config");
const User = require("../models/user.model");
const UserTwoFactor = require("../models/user_two_factor.model");
const SecurityAuditService = require("./security_audit.service");
const {
  generateTotpSecret,
  verifyTotpToken,
  buildOtpAuthUri,
  encryptTotpSecret,
  decryptTotpSecret,
  generateBackupRecoveryCodes,
  verifyBackupRecoveryCode,
} = require("../utils/two_factor.util");
const {
  BadRequestException,
  ConflictException,
  TooManyRequestsException,
  UnauthorizedException,
} = require("../common/exceptions/BaseException");
const ErrorCodes = require("../common/exceptions/error_codes");

const TWO_FACTOR_CHALLENGE_PREFIX = "picare:2fa:challenge:";
const TRUSTED_DEVICE_TTL_DAYS = 30;
const MAX_TRUSTED_DEVICES = 10;

function extractDeviceId(device) {
  if (!device || typeof device !== "object") return null;
  const raw = String(device.deviceId || "").trim();
  return raw.length >= 4 ? raw.slice(0, 128) : null;
}

function normalizeActiveTrustedDevices(rawList, nowMs = Date.now()) {
  if (!Array.isArray(rawList)) return [];
  return rawList.filter(
    (entry) =>
      entry &&
      typeof entry.deviceId === "string" &&
      entry.deviceId.trim().length > 0 &&
      (!entry.expiresAt || new Date(entry.expiresAt).getTime() > nowMs),
  );
}

class TwoFactorService {
  static get config() {
    return appConfig.auth?.twoFactor || {
      issuer: "Picare Office",
      pendingSetupTtlSeconds: 15 * 60,
      challengeTtlSeconds: 5 * 60,
      maxFailedAttempts: 5,
      lockoutMinutes: 15,
      backupCodeCount: 8,
    };
  }

  static async isEnabledForUser(userId) {
    if (!userId) return false;
    try {
      const record = await UserTwoFactor.findOne({
        where: { userId, isEnabled: true },
        attributes: ["id", "isEnabled"],
      });
      return Boolean(record?.isEnabled);
    } catch {
      return false;
    }
  }

  static async getStatus(userId) {
    const record = await UserTwoFactor.findOne({ where: { userId } });
    if (!record) {
      return {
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
    }
    return record.toSafeStatusJSON();
  }

  static _assertNotLocked(record) {
    if (record?.lockedUntil && new Date(record.lockedUntil).getTime() > Date.now()) {
      const retryAfterSeconds = Math.max(
        1,
        Math.ceil((new Date(record.lockedUntil).getTime() - Date.now()) / 1000),
      );
      throw new TooManyRequestsException(ErrorCodes.AUTH_2FA_LOCKED, {
        retryAfterSeconds,
        lockedUntil: record.lockedUntil,
      });
    }
  }

  static async _recordFailure(record, { userId, ipAddress, sessionId, context }) {
    const nextAttempts = Number(record.failedAttempts || 0) + 1;
    const maxAttempts = this.config.maxFailedAttempts || 5;
    const lockoutMinutes = this.config.lockoutMinutes || 15;
    const lockedUntil =
      nextAttempts >= maxAttempts
        ? new Date(Date.now() + lockoutMinutes * 60 * 1000)
        : null;

    await record.update({
      failedAttempts: nextAttempts,
      ...(lockedUntil ? { lockedUntil } : {}),
    });

    await SecurityAuditService.record({
      userId,
      eventType: "LOGIN_2FA_FAILED",
      sessionId,
      ipAddress,
      metadata: { context, failedAttempts: nextAttempts, locked: Boolean(lockedUntil) },
    });

    if (lockedUntil) {
      throw new TooManyRequestsException(ErrorCodes.AUTH_2FA_LOCKED, {
        retryAfterSeconds: lockoutMinutes * 60,
        lockedUntil,
      });
    }
  }

  /**
   * Verify TOTP or single-use Recovery Code against an active `UserTwoFactor` record.
   */
  static async _verifyActiveFactor(
    record,
    { userId, code, isRecoveryCode = false, allowRecoveryCode = true, ipAddress = null, sessionId = null, context = "verify" },
  ) {
    this._assertNotLocked(record);

    const trimmed = String(code || "").trim();
    const looksLikeRecovery = isRecoveryCode || !/^\d{6}$/.test(trimmed.replace(/[\s-]+/g, ""));

    if (looksLikeRecovery && allowRecoveryCode) {
      const records = Array.isArray(record.backupCodes) ? [...record.backupCodes] : [];
      const match = verifyBackupRecoveryCode(trimmed, records);
      if (!match.valid) {
        await this._recordFailure(record, { userId, ipAddress, sessionId, context });
        throw new BadRequestException(ErrorCodes.AUTH_2FA_INVALID_CODE);
      }

      const now = new Date();
      records[match.matchedIndex] = {
        ...records[match.matchedIndex],
        usedAt: now.toISOString(),
      };
      await record.update({
        backupCodes: records,
        failedAttempts: 0,
        lockedUntil: null,
        lastVerifiedAt: now,
      });

      const remaining = records.filter((r) => r && !r.usedAt).length;
      await SecurityAuditService.record({
        userId,
        eventType: "2FA_RECOVERY_USED",
        sessionId,
        ipAddress,
        metadata: { context, remainingBackupCodesCount: remaining },
      });

      return { usedRecoveryCode: true, remainingBackupCodesCount: remaining };
    }

    const secretBase32 = decryptTotpSecret(userId, {
      encrypted: record.totpSecretEncrypted,
      iv: record.totpSecretIv,
      authTag: record.totpSecretAuthTag,
    });

    const verification = verifyTotpToken(secretBase32, trimmed, {
      window: 1,
      lastUsedStep: record.lastUsedStep,
    });

    if (verification.replayed) {
      throw new BadRequestException(ErrorCodes.AUTH_2FA_CODE_REPLAYED);
    }

    if (!verification.valid) {
      await this._recordFailure(record, { userId, ipAddress, sessionId, context });
      throw new BadRequestException(ErrorCodes.AUTH_2FA_INVALID_CODE);
    }

    await record.update({
      lastUsedStep: verification.matchedStep,
      failedAttempts: 0,
      lockedUntil: null,
      lastVerifiedAt: new Date(),
    });

    return { usedRecoveryCode: false };
  }

  /**
   * Bước 1 bật 2FA: yêu cầu nhập lại mật khẩu hiện tại, sinh secret tạm + QR code (TTL 15 phút).
   */
  static async startSetup({
    userId,
    currentPassword,
    biometricVerified = false,
    ipAddress = null,
    sessionId = null,
  }) {
    const user = await User.findOne({ where: { userId } });
    if (!user) throw new UnauthorizedException(ErrorCodes.USER_NOT_FOUND);

    if (!biometricVerified) {
      const passwordOk = await user.comparePassword(currentPassword);
      if (!passwordOk) {
        throw new BadRequestException(ErrorCodes.AUTH_OLD_PASSWORD_INCORRECT);
      }
    }

    let record = await UserTwoFactor.findOne({ where: { userId } });
    if (record?.isEnabled) {
      throw new ConflictException(ErrorCodes.AUTH_2FA_ALREADY_ENABLED);
    }

    const secretBase32 = generateTotpSecret(20);
    const enc = encryptTotpSecret(userId, secretBase32);
    const expiresAt = new Date(
      Date.now() + (this.config.pendingSetupTtlSeconds || 15 * 60) * 1000,
    );

    if (record) {
      await record.update({
        pendingSecretEncrypted: enc.encrypted,
        pendingSecretIv: enc.iv,
        pendingSecretAuthTag: enc.authTag,
        pendingExpiresAt: expiresAt,
      });
    } else {
      record = await UserTwoFactor.create({
        userId,
        isEnabled: false,
        method: "totp",
        pendingSecretEncrypted: enc.encrypted,
        pendingSecretIv: enc.iv,
        pendingSecretAuthTag: enc.authTag,
        pendingExpiresAt: expiresAt,
        backupCodes: [],
      });
    }

    const otpauthUrl = buildOtpAuthUri({
      secretBase32,
      accountEmail: user.email,
      issuer: this.config.issuer || "Picare Office",
    });
    const qrDataUrl = await QRCode.toDataURL(otpauthUrl, {
      width: 260,
      margin: 1,
      errorCorrectionLevel: "M",
    });

    await SecurityAuditService.record({
      userId,
      eventType: "2FA_SETUP_STARTED",
      sessionId,
      ipAddress,
    });

    return {
      otpauthUrl,
      manualEntryKey: secretBase32,
      qrDataUrl,
      issuer: this.config.issuer || "Picare Office",
      accountEmail: user.email,
      expiresAt: expiresAt.toISOString(),
    };
  }

  /**
   * Kiểm tra thiết bị hiện tại có nằm trong danh sách thiết bị tin cậy 2FA còn hiệu lực hay không.
   * Nếu hợp lệ, cập nhật `lastUsedAt` không chặn luồng và trả về `true` để bỏ qua bước hỏi mã 2FA.
   */
  static async isDeviceTrusted(userId, deviceId) {
    const cleanId =
      typeof deviceId === "string" ? deviceId.trim().slice(0, 128) : "";
    if (!userId || !cleanId) return false;
    try {
      const record = await UserTwoFactor.findOne({
        where: { userId, isEnabled: true },
      });
      if (!record) return false;

      const now = new Date();
      const nowMs = now.getTime();
      const active = normalizeActiveTrustedDevices(record.trustedDevices, nowMs);
      const idx = active.findIndex((entry) => entry.deviceId === cleanId);
      if (idx === -1) return false;

      active[idx] = {
        ...active[idx],
        lastUsedAt: now.toISOString(),
      };
      void record.update({ trustedDevices: active }).catch(() => {});
      return true;
    } catch {
      return false;
    }
  }

  /**
   * Lưu thiết bị hiện tại vào danh sách thiết bị tin cậy 2FA (mặc định 30 ngày, tối đa 10 thiết bị).
   */
  static async trustDevice(userId, device, ttlDays = TRUSTED_DEVICE_TTL_DAYS) {
    const deviceId = extractDeviceId(device);
    if (!userId || !deviceId) return false;
    try {
      const record = await UserTwoFactor.findOne({
        where: { userId, isEnabled: true },
      });
      if (!record) return false;

      const now = new Date();
      const expiresAt = new Date(
        now.getTime() + Math.max(1, Number(ttlDays) || TRUSTED_DEVICE_TTL_DAYS) * 86_400_000,
      );
      const active = normalizeActiveTrustedDevices(
        record.trustedDevices,
        now.getTime(),
      ).filter((entry) => entry.deviceId !== deviceId);

      active.unshift({
        deviceId,
        deviceName: String(device.deviceName || "Thiết bị tin cậy").slice(0, 160),
        platform: String(device.platform || "unknown").slice(0, 20),
        trustedAt: now.toISOString(),
        lastUsedAt: now.toISOString(),
        expiresAt: expiresAt.toISOString(),
      });

      await record.update({
        trustedDevices: active.slice(0, MAX_TRUSTED_DEVICES),
      });
      return true;
    } catch {
      return false;
    }
  }

  /**
   * Thu hồi 1 hoặc nhiều deviceId khỏi danh sách thiết bị tin cậy 2FA (khi đá thiết bị từ xa).
   */
  static async revokeTrustedDevices(userId, deviceIds = []) {
    const targetSet = new Set(
      (Array.isArray(deviceIds) ? deviceIds : [deviceIds])
        .map((id) => String(id || "").trim())
        .filter(Boolean),
    );
    if (!userId || targetSet.size === 0) return;
    try {
      const record = await UserTwoFactor.findOne({ where: { userId } });
      if (!record || !Array.isArray(record.trustedDevices) || record.trustedDevices.length === 0) {
        return;
      }
      const next = normalizeActiveTrustedDevices(record.trustedDevices).filter(
        (entry) => !targetSet.has(entry.deviceId),
      );
      if (next.length !== record.trustedDevices.length) {
        await record.update({ trustedDevices: next });
      }
    } catch {
      // non-blocking
    }
  }

  /**
   * Bước 2 bật 2FA: xác thực mã 6 số đầu tiên từ Authenticator -> kích hoạt & cấp 8 backup codes (trả 1 lần duy nhất).
   */
  static async enable({
    userId,
    code,
    trustDevice = false,
    device = null,
    ipAddress = null,
    sessionId = null,
  }) {
    const record = await UserTwoFactor.findOne({ where: { userId } });
    if (!record) {
      throw new BadRequestException(ErrorCodes.AUTH_2FA_SETUP_NOT_FOUND);
    }
    if (record.isEnabled) {
      throw new ConflictException(ErrorCodes.AUTH_2FA_ALREADY_ENABLED);
    }
    if (
      !record.pendingSecretEncrypted ||
      !record.pendingExpiresAt ||
      new Date(record.pendingExpiresAt).getTime() <= Date.now()
    ) {
      throw new BadRequestException(ErrorCodes.AUTH_2FA_SETUP_NOT_FOUND);
    }

    this._assertNotLocked(record);

    const pendingSecret = decryptTotpSecret(userId, {
      encrypted: record.pendingSecretEncrypted,
      iv: record.pendingSecretIv,
      authTag: record.pendingSecretAuthTag,
    });

    const verification = verifyTotpToken(pendingSecret, code, { window: 1 });
    if (!verification.valid) {
      await this._recordFailure(record, {
        userId,
        ipAddress,
        sessionId,
        context: "enable",
      });
      throw new BadRequestException(ErrorCodes.AUTH_2FA_INVALID_CODE);
    }

    const { plaintextCodes, hashedRecords } = generateBackupRecoveryCodes(
      this.config.backupCodeCount || 8,
    );
    const now = new Date();

    const trustedDevices = [];
    const trustedDeviceId = trustDevice ? extractDeviceId(device) : null;
    if (trustedDeviceId) {
      const expiresAt = new Date(
        now.getTime() + TRUSTED_DEVICE_TTL_DAYS * 86_400_000,
      );
      trustedDevices.push({
        deviceId: trustedDeviceId,
        deviceName: String(device.deviceName || "Thiết bị tin cậy").slice(0, 160),
        platform: String(device.platform || "unknown").slice(0, 20),
        trustedAt: now.toISOString(),
        lastUsedAt: now.toISOString(),
        expiresAt: expiresAt.toISOString(),
      });
    }

    await record.update({
      isEnabled: true,
      method: "totp",
      totpSecretEncrypted: record.pendingSecretEncrypted,
      totpSecretIv: record.pendingSecretIv,
      totpSecretAuthTag: record.pendingSecretAuthTag,
      pendingSecretEncrypted: null,
      pendingSecretIv: null,
      pendingSecretAuthTag: null,
      pendingExpiresAt: null,
      backupCodes: hashedRecords,
      trustedDevices,
      lastUsedStep: verification.matchedStep,
      failedAttempts: 0,
      lockedUntil: null,
      enabledAt: now,
      lastVerifiedAt: now,
    });

    await SecurityAuditService.record({
      userId,
      eventType: "2FA_ENABLED",
      sessionId,
      ipAddress,
      metadata: {
        method: "totp",
        backupCodesCount: plaintextCodes.length,
        deviceTrusted: Boolean(trustedDeviceId),
      },
    });

    return {
      status: record.toSafeStatusJSON(),
      backupCodes: plaintextCodes,
    };
  }

  /**
   * Tắt 2FA: yêu cầu nhập lại mật khẩu + mã TOTP (hoặc 1 mã khôi phục dự phòng).
   */
  static async disable({
    userId,
    currentPassword,
    biometricVerified = false,
    code,
    isRecoveryCode = false,
    ipAddress = null,
    sessionId = null,
  }) {
    const [user, record] = await Promise.all([
      User.findOne({ where: { userId } }),
      UserTwoFactor.findOne({ where: { userId } }),
    ]);
    if (!user) throw new UnauthorizedException(ErrorCodes.USER_NOT_FOUND);
    if (!record || !record.isEnabled) {
      throw new BadRequestException(ErrorCodes.AUTH_2FA_NOT_ENABLED);
    }

    if (!biometricVerified) {
      const passwordOk = await user.comparePassword(currentPassword);
      if (!passwordOk) {
        throw new BadRequestException(ErrorCodes.AUTH_OLD_PASSWORD_INCORRECT);
      }
    }

    await this._verifyActiveFactor(record, {
      userId,
      code,
      isRecoveryCode,
      allowRecoveryCode: true,
      ipAddress,
      sessionId,
      context: "disable",
    });

    await record.update({
      isEnabled: false,
      totpSecretEncrypted: null,
      totpSecretIv: null,
      totpSecretAuthTag: null,
      pendingSecretEncrypted: null,
      pendingSecretIv: null,
      pendingSecretAuthTag: null,
      pendingExpiresAt: null,
      backupCodes: [],
      trustedDevices: [],
      lastUsedStep: null,
      failedAttempts: 0,
      lockedUntil: null,
      enabledAt: null,
    });

    await SecurityAuditService.record({
      userId,
      eventType: "2FA_DISABLED",
      sessionId,
      ipAddress,
    });

    return { status: record.toSafeStatusJSON() };
  }

  /**
   * Tạo lại bộ 8 mã khôi phục dự phòng mới (thu hồi toàn bộ mã cũ).
   */
  static async regenerateRecoveryCodes({
    userId,
    currentPassword,
    biometricVerified = false,
    code,
    ipAddress = null,
    sessionId = null,
  }) {
    const [user, record] = await Promise.all([
      User.findOne({ where: { userId } }),
      UserTwoFactor.findOne({ where: { userId } }),
    ]);
    if (!user) throw new UnauthorizedException(ErrorCodes.USER_NOT_FOUND);
    if (!record || !record.isEnabled) {
      throw new BadRequestException(ErrorCodes.AUTH_2FA_NOT_ENABLED);
    }

    if (!biometricVerified) {
      const passwordOk = await user.comparePassword(currentPassword);
      if (!passwordOk) {
        throw new BadRequestException(ErrorCodes.AUTH_OLD_PASSWORD_INCORRECT);
      }
    }

    await this._verifyActiveFactor(record, {
      userId,
      code,
      isRecoveryCode: false,
      allowRecoveryCode: false,
      ipAddress,
      sessionId,
      context: "regenerate_recovery_codes",
    });

    const { plaintextCodes, hashedRecords } = generateBackupRecoveryCodes(
      this.config.backupCodeCount || 8,
    );

    await record.update({ backupCodes: hashedRecords });

    await SecurityAuditService.record({
      userId,
      eventType: "2FA_RECOVERY_REGENERATED",
      sessionId,
      ipAddress,
      metadata: { backupCodesCount: plaintextCodes.length },
    });

    return {
      status: record.toSafeStatusJSON(),
      backupCodes: plaintextCodes,
    };
  }

  /**
   * Tạo challenge 2FA sau khi xác thực email/password thành công ở bước Login.
   */
  static async createLoginChallenge({ user, ipAddress, device = null, userAgent = null }) {
    const challengeId = crypto.randomUUID();
    const ttlSeconds = this.config.challengeTtlSeconds || 5 * 60;
    const payload = {
      userId: user.userId,
      email: user.email,
      ipAddress,
      device,
      userAgent,
      createdAt: new Date().toISOString(),
    };

    await redis.set(
      `${TWO_FACTOR_CHALLENGE_PREFIX}${challengeId}`,
      JSON.stringify(payload),
      "EX",
      ttlSeconds,
    );

    return {
      challengeId,
      expiresIn: ttlSeconds,
      methods: ["totp", "recovery_code"],
    };
  }

  /**
   * Hoàn tất xác thực bước 2 của Login 2FA (TOTP 6 số hoặc 1 Recovery Code).
   */
  static async verifyLoginChallenge({
    challengeId,
    code,
    isRecoveryCode = false,
    ipAddress = null,
  }) {
    const key = `${TWO_FACTOR_CHALLENGE_PREFIX}${String(challengeId || "")}`;
    const raw = await redis.get(key);
    if (!raw) {
      throw new BadRequestException(ErrorCodes.AUTH_2FA_CHALLENGE_EXPIRED);
    }

    let challenge;
    try {
      challenge = JSON.parse(raw);
    } catch {
      await redis.del(key);
      throw new BadRequestException(ErrorCodes.AUTH_2FA_CHALLENGE_EXPIRED);
    }

    const record = await UserTwoFactor.findOne({
      where: { userId: challenge.userId, isEnabled: true },
    });
    if (!record) {
      await redis.del(key);
      throw new BadRequestException(ErrorCodes.AUTH_2FA_NOT_ENABLED);
    }

    const result = await this._verifyActiveFactor(record, {
      userId: challenge.userId,
      code,
      isRecoveryCode,
      allowRecoveryCode: true,
      ipAddress: ipAddress || challenge.ipAddress,
      context: "login",
    });

    await redis.del(key);

    await SecurityAuditService.record({
      userId: challenge.userId,
      eventType: "LOGIN_2FA_VERIFIED",
      ipAddress: ipAddress || challenge.ipAddress,
      metadata: { usedRecoveryCode: result.usedRecoveryCode },
    });

    return {
      userId: challenge.userId,
      device: challenge.device,
      userAgent: challenge.userAgent,
      usedRecoveryCode: result.usedRecoveryCode,
      remainingBackupCodesCount: result.remainingBackupCodesCount,
    };
  }
}

module.exports = TwoFactorService;
