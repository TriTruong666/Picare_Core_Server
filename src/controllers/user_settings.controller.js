"use strict";

const { validationResult } = require("express-validator");
const ResponseHandler = require("../common/response.handler");
const { BadRequestException } = require("../common/exceptions/BaseException");
const ErrorCodes = require("../common/exceptions/error_codes");
const UserSettingsService = require("../services/user_settings.service");

class UserSettingsController {
  static validate(req) {
    const errors = validationResult(req);
    if (!errors.isEmpty()) {
      throw new BadRequestException(ErrorCodes.BAD_REQUEST, errors.array());
    }
  }

  static async getMe(req, res, next) {
    try {
      const data = await UserSettingsService.getSettingsWithSummary(
        req.user.userId,
        req.user.sid || null,
      );
      return ResponseHandler.success(res, data, "Lấy cài đặt tài khoản thành công");
    } catch (error) {
      next(error);
    }
  }

  static async updateMe(req, res, next) {
    try {
      UserSettingsController.validate(req);
      const settings = await UserSettingsService.updateSettings(
        req.user.userId,
        req.body || {},
      );
      return ResponseHandler.success(
        res,
        { settings },
        "Cập nhật cài đặt tài khoản thành công",
      );
    } catch (error) {
      next(error);
    }
  }

  static async resetMe(req, res, next) {
    try {
      UserSettingsController.validate(req);
      const settings = await UserSettingsService.resetSettings(
        req.user.userId,
        req.body?.scope || "all",
      );
      return ResponseHandler.success(
        res,
        { settings },
        "Đã khôi phục cài đặt mặc định",
      );
    } catch (error) {
      next(error);
    }
  }
}

module.exports = UserSettingsController;
