"use strict";

const express = require("express");
const router = express.Router();
const { protect } = require("../middlewares/auth.middleware");
const UserSettingsController = require("../controllers/user_settings.controller");
const {
  updateSettingsSchema,
  resetSettingsSchema,
} = require("../schemas/settings.schema");

router.get("/me", protect, UserSettingsController.getMe);
router.patch("/me", protect, updateSettingsSchema, UserSettingsController.updateMe);
router.post("/me/reset", protect, resetSettingsSchema, UserSettingsController.resetMe);

module.exports = router;
