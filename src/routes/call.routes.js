"use strict";

const express = require("express");
const { body, param } = require("express-validator");
const router = express.Router();
const CallController = require("../controllers/call.controller");
const { protect } = require("../middlewares/auth.middleware");
const { isValidConversationIdentifier } = require("../common/chat_constants");

router.use(protect);

const callIdParam = param("callId")
  .isUUID(4)
  .withMessage("callId không hợp lệ");

const startCallSchema = [
  body("conversationId")
    .custom((value) => isValidConversationIdentifier(value))
    .withMessage("conversationId không hợp lệ"),
  body("mediaType")
    .optional()
    .isIn(["audio", "video"])
    .withMessage("mediaType phải là 'audio' hoặc 'video'"),
  body("deviceId").optional().isString().isLength({ max: 128 }),
  body("idempotencyKey").optional().isString().isLength({ max: 100 }),
];

const declineCallSchema = [
  callIdParam,
  body("reason")
    .optional()
    .isIn(["declined", "busy"])
    .withMessage("reason phải là 'declined' hoặc 'busy'"),
  body("deviceId").optional().isString().isLength({ max: 128 }),
];

const mediaStateSchema = [
  callIdParam,
  body("isMuted").optional().isBoolean(),
  body("isCameraOn").optional().isBoolean(),
  body("upgradeToVideo").optional().isBoolean(),
];

router.get("/active", CallController.getMyActiveCall);
router.get("/history", CallController.listHistory);
router.get(
  "/conversation/:conversationId/active",
  CallController.getConversationActiveCall,
);

router.post("/", startCallSchema, CallController.startCall);
router.post("/:callId/ringing", [callIdParam], CallController.markRinging);
router.post("/:callId/accept", [callIdParam], CallController.acceptCall);
router.post("/:callId/decline", declineCallSchema, CallController.declineCall);
router.post("/:callId/end", [callIdParam], CallController.endCall);
router.post(
  "/:callId/media-state",
  mediaStateSchema,
  CallController.updateMediaState,
);
router.post("/:callId/token", [callIdParam], CallController.refreshToken);
router.post("/:callId/heartbeat", [callIdParam], CallController.heartbeat);

module.exports = router;
