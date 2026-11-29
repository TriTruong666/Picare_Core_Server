"use strict";

const { validationResult } = require("express-validator");
const CallService = require("../services/call.service");
const ResponseHandler = require("../common/response.handler");
const { BadRequestException } = require("../common/exceptions/BaseException");
const ErrorCodes = require("../common/exceptions/error_codes");

class CallController {
  static validate(req) {
    const errors = validationResult(req);
    if (!errors.isEmpty()) {
      throw new BadRequestException(ErrorCodes.BAD_REQUEST, errors.array());
    }
  }

  static async startCall(req, res, next) {
    try {
      CallController.validate(req);
      const {
        conversationId,
        mediaType = "audio",
        deviceId = null,
        idempotencyKey = null,
        participantAvatars = null,
      } = req.body || {};

      const data = await CallService.startCall({
        conversationId,
        initiatorId: req.user.userId,
        mediaType,
        deviceId,
        idempotencyKey,
        participantAvatars,
      });

      return ResponseHandler.created(res, data, "Khởi tạo cuộc gọi thành công");
    } catch (error) {
      next(error);
    }
  }

  static async markRinging(req, res, next) {
    try {
      CallController.validate(req);
      const data = await CallService.markRinging({
        callId: req.params.callId,
        userId: req.user.userId,
        deviceId: req.body?.deviceId || null,
      });
      return ResponseHandler.success(res, data, "Đã xác nhận đổ chuông");
    } catch (error) {
      next(error);
    }
  }

  static async acceptCall(req, res, next) {
    try {
      CallController.validate(req);
      const data = await CallService.acceptCall({
        callId: req.params.callId,
        userId: req.user.userId,
        deviceId: req.body?.deviceId || null,
      });
      return ResponseHandler.success(res, data, "Đã tham gia cuộc gọi");
    } catch (error) {
      next(error);
    }
  }

  static async declineCall(req, res, next) {
    try {
      CallController.validate(req);
      const data = await CallService.declineCall({
        callId: req.params.callId,
        userId: req.user.userId,
        reason: req.body?.reason || "declined",
        deviceId: req.body?.deviceId || null,
      });
      return ResponseHandler.success(res, data, "Đã từ chối cuộc gọi");
    } catch (error) {
      next(error);
    }
  }

  static async endCall(req, res, next) {
    try {
      CallController.validate(req);
      const data = await CallService.endCall({
        callId: req.params.callId,
        userId: req.user.userId,
        reason: req.body?.reason || "hangup",
      });
      return ResponseHandler.success(res, data, "Đã kết thúc cuộc gọi");
    } catch (error) {
      next(error);
    }
  }

  static async updateMediaState(req, res, next) {
    try {
      CallController.validate(req);
      const { isMuted, isCameraOn, upgradeToVideo } = req.body || {};
      const data = await CallService.updateMediaState({
        callId: req.params.callId,
        userId: req.user.userId,
        isMuted,
        isCameraOn,
        upgradeToVideo: Boolean(upgradeToVideo),
      });
      return ResponseHandler.success(
        res,
        data,
        "Đã cập nhật trạng thái thiết bị cuộc gọi",
      );
    } catch (error) {
      next(error);
    }
  }

  static async refreshToken(req, res, next) {
    try {
      CallController.validate(req);
      const data = await CallService.refreshToken({
        callId: req.params.callId,
        userId: req.user.userId,
      });
      return ResponseHandler.success(res, data, "Làm mới token cuộc gọi thành công");
    } catch (error) {
      next(error);
    }
  }

  static async heartbeat(req, res, next) {
    try {
      CallController.validate(req);
      const data = await CallService.heartbeat({
        callId: req.params.callId,
        userId: req.user.userId,
      });
      return ResponseHandler.success(res, data, "OK");
    } catch (error) {
      next(error);
    }
  }

  static async getMyActiveCall(req, res, next) {
    try {
      const data = await CallService.getActiveCallForUser(req.user.userId);
      return ResponseHandler.success(res, data, "Lấy cuộc gọi đang diễn ra thành công");
    } catch (error) {
      next(error);
    }
  }

  static async getConversationActiveCall(req, res, next) {
    try {
      const data = await CallService.getActiveCallForConversation(
        req.params.conversationId,
        req.user.userId,
      );
      return ResponseHandler.success(
        res,
        data,
        "Lấy trạng thái cuộc gọi hội thoại thành công",
      );
    } catch (error) {
      next(error);
    }
  }

  static async listHistory(req, res, next) {
    try {
      const data = await CallService.listCallHistory({
        userId: req.user.userId,
        conversationId: req.query.conversationId || null,
        limit: req.query.limit,
      });
      return ResponseHandler.success(res, data, "Lấy lịch sử cuộc gọi thành công");
    } catch (error) {
      next(error);
    }
  }
}

module.exports = CallController;
