"use strict";

const { validationResult } = require("express-validator");
const ResponseHandler = require("../common/response.handler");
const { BadRequestException } = require("../common/exceptions/BaseException");
const ErrorCodes = require("../common/exceptions/error_codes");
const { getRequestIp } = require("../utils/ip.util");
const { getRequestDevice } = require("../utils/trusted_ip.util");
const AuthController = require("./auth.controller");
const AuthService = require("../services/auth.service");
const UserSessionService = require("../services/user_session.service");
const TwoFactorService = require("../services/two_factor.service");
const SecurityAuditService = require("../services/security_audit.service");

class SecurityController {
  static validate(req) {
    const errors = validationResult(req);
    if (!errors.isEmpty()) {
      throw new BadRequestException(ErrorCodes.BAD_REQUEST, errors.array());
    }
  }

  // ===== SESSIONS & DEVICES =====

  static async listSessions(req, res, next) {
    try {
      const data = await UserSessionService.listActiveSessions(
        req.user.userId,
        req.user.sid || null,
      );
      return ResponseHandler.success(
        res,
        data,
        "Lấy danh sách thiết bị đang đăng nhập thành công",
      );
    } catch (error) {
      next(error);
    }
  }

  static async updateCurrentBiometric(req, res, next) {
    try {
      SecurityController.validate(req);
      const session = await UserSessionService.updateCurrentSessionBiometric({
        userId: req.user.userId,
        sessionId: req.user.sid || null,
        enabled: req.body.enabled,
        biometricType: req.body.biometricType ?? null,
        ipAddress: getRequestIp(req),
      });
      return ResponseHandler.success(
        res,
        { session },
        req.body.enabled
          ? "Đã bật bảo mật sinh trắc học cho thiết bị này"
          : "Đã tắt bảo mật sinh trắc học cho thiết bị này",
      );
    } catch (error) {
      next(error);
    }
  }

  static async revokeOtherSessions(req, res, next) {
    try {
      const result = await UserSessionService.revokeOtherSessions({
        userId: req.user.userId,
        currentSessionId: req.user.sid || null,
        reason: "REMOTE_REVOKE",
        ipAddress: getRequestIp(req),
      });
      return ResponseHandler.success(
        res,
        result,
        "Đã đăng xuất tất cả thiết bị khác",
      );
    } catch (error) {
      next(error);
    }
  }

  static async revokeSession(req, res, next) {
    try {
      SecurityController.validate(req);
      const result = await UserSessionService.revokeSession({
        userId: req.user.userId,
        sessionId: req.params.sessionId,
        currentSessionId: req.user.sid || null,
        reason: "REMOTE_REVOKE",
        ipAddress: getRequestIp(req),
      });
      return ResponseHandler.success(res, result, "Đã đăng xuất thiết bị từ xa");
    } catch (error) {
      next(error);
    }
  }

  // ===== TWO-FACTOR AUTHENTICATION (OPTIONAL TOTP + 8 BACKUP CODES) =====

  static async getTwoFactorStatus(req, res, next) {
    try {
      const status = await TwoFactorService.getStatus(req.user.userId);
      return ResponseHandler.success(
        res,
        status,
        "Lấy trạng thái xác thực 2 yếu tố thành công",
      );
    } catch (error) {
      next(error);
    }
  }

  static isMobileBiometricAuth(req) {
    return (
      req.body?.authMethod === "biometric" &&
      String(req.headers["x-client-platform"] || "").toLowerCase() === "mobile"
    );
  }

  static async setupTwoFactor(req, res, next) {
    try {
      SecurityController.validate(req);
      const result = await TwoFactorService.startSetup({
        userId: req.user.userId,
        currentPassword: req.body.currentPassword,
        biometricVerified: SecurityController.isMobileBiometricAuth(req),
        ipAddress: getRequestIp(req),
        sessionId: req.user.sid || null,
      });
      return ResponseHandler.success(
        res,
        result,
        "Đã tạo mã QR thiết lập xác thực 2 yếu tố",
      );
    } catch (error) {
      next(error);
    }
  }

  static async enableTwoFactor(req, res, next) {
    try {
      SecurityController.validate(req);
      const result = await TwoFactorService.enable({
        userId: req.user.userId,
        code: req.body.code,
        trustDevice: Boolean(req.body.trustDevice),
        device: req.body.device || null,
        ipAddress: getRequestIp(req),
        sessionId: req.user.sid || null,
      });
      return ResponseHandler.success(
        res,
        result,
        "Đã bật xác thực 2 yếu tố thành công. Vui lòng lưu lại 8 mã khôi phục dự phòng.",
      );
    } catch (error) {
      next(error);
    }
  }

  static async disableTwoFactor(req, res, next) {
    try {
      SecurityController.validate(req);
      const result = await TwoFactorService.disable({
        userId: req.user.userId,
        currentPassword: req.body.currentPassword,
        biometricVerified: SecurityController.isMobileBiometricAuth(req),
        code: req.body.code,
        isRecoveryCode: Boolean(req.body.isRecoveryCode),
        ipAddress: getRequestIp(req),
        sessionId: req.user.sid || null,
      });
      return ResponseHandler.success(res, result, "Đã tắt xác thực 2 yếu tố");
    } catch (error) {
      next(error);
    }
  }

  static async regenerateRecoveryCodes(req, res, next) {
    try {
      SecurityController.validate(req);
      const result = await TwoFactorService.regenerateRecoveryCodes({
        userId: req.user.userId,
        currentPassword: req.body.currentPassword,
        biometricVerified: SecurityController.isMobileBiometricAuth(req),
        code: req.body.code,
        ipAddress: getRequestIp(req),
        sessionId: req.user.sid || null,
      });
      return ResponseHandler.success(
        res,
        result,
        "Đã tạo mới bộ 8 mã khôi phục dự phòng",
      );
    } catch (error) {
      next(error);
    }
  }

  static async verifyLoginTwoFactor(req, res, next) {
    try {
      SecurityController.validate(req);
      const result = await AuthService.verifyTwoFactorLogin({
        challengeId: req.body.challengeId,
        code: req.body.code,
        isRecoveryCode: Boolean(req.body.isRecoveryCode),
        trustDevice: Boolean(req.body.trustDevice),
        ipAddress: getRequestIp(req),
        device: req.body.device || getRequestDevice(req),
        userAgent: req.headers?.["user-agent"] || null,
      });

      if (result.token) {
        AuthController.setAuthCookie(res, result.token);
      }

      const { token, message, ...data } = result;
      const payload =
        token && AuthController.isMobileClient(req)
          ? { ...data, accessToken: token }
          : data;
      return ResponseHandler.success(res, payload, message);
    } catch (error) {
      next(error);
    }
  }

  // ===== SECURITY AUDIT LOGS =====

  static async listSecurityLogs(req, res, next) {
    try {
      SecurityController.validate(req);
      const logs = await SecurityAuditService.listRecent(
        req.user.userId,
        req.query?.limit,
      );
      return ResponseHandler.success(
        res,
        { logs },
        "Lấy nhật ký bảo mật thành công",
      );
    } catch (error) {
      next(error);
    }
  }
}

module.exports = SecurityController;
