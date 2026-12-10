"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("crypto");

const User = require("../src/models/user.model");
const UserSettings = require("../src/models/user_settings.model");
const UserSettingsService = require("../src/services/user_settings.service");
const { isWithinQuietHours } = require("../src/services/user_settings.service");
const {
  evaluateChatPushPreference,
} = require("../src/services/push_notification.service");

const TEST_USER_ID = crypto.randomUUID();
const TEST_EMAIL = `test-settings-${TEST_USER_ID.slice(0, 8)}@picare.vn`;

test.before(async () => {
  await User.create({
    userId: TEST_USER_ID,
    name: "Test Settings User",
    email: TEST_EMAIL,
    password: "TestPassword@123",
    role: "default",
    status: "ACTIVE",
  });
});

test.after(async () => {
  await UserSettings.destroy({ where: { userId: TEST_USER_ID } });
  await User.destroy({ where: { userId: TEST_USER_ID } });
  await UserSettingsService.invalidateCache(TEST_USER_ID);
});

test("lazy-creates default user settings and preserves sibling fields on partial PATCH", async () => {
  const initial = await UserSettingsService.getSettings(TEST_USER_ID);
  assert.equal(initial.themeMode, "auto");
  assert.equal(initial.notificationPreferences.pushEnabled, true);
  assert.equal(initial.notificationPreferences.showMessagePreview, true);
  assert.equal(initial.chatPreferences.autoDownloadVideos, "wifi");
  assert.equal(initial.securityPreferences.biometricLockTimeoutSeconds, 60);

  const patched = await UserSettingsService.updateSettings(TEST_USER_ID, {
    themeMode: "dark",
    notificationPreferences: {
      showMessagePreview: false,
      quietHours: {
        enabled: true,
        startTime: "23:00",
      },
      channels: {
        chatMentionsOnlyInGroup: true,
      },
      maliciousField: "should_be_stripped",
    },
    chatPreferences: {
      sendReadReceipts: false,
      fontScale: "large",
    },
  });

  assert.equal(patched.themeMode, "dark");
  assert.equal(patched.version, 2);
  // Preserved sibling fields
  assert.equal(patched.notificationPreferences.pushEnabled, true);
  assert.equal(patched.notificationPreferences.quietHours.endTime, "07:00");
  assert.equal(patched.notificationPreferences.channels.chatDirect, true);
  assert.equal(patched.chatPreferences.showOnlineStatus, true);
  // Updated fields
  assert.equal(patched.notificationPreferences.showMessagePreview, false);
  assert.equal(patched.notificationPreferences.quietHours.enabled, true);
  assert.equal(patched.notificationPreferences.quietHours.startTime, "23:00");
  assert.equal(patched.notificationPreferences.channels.chatMentionsOnlyInGroup, true);
  assert.equal(patched.chatPreferences.sendReadReceipts, false);
  assert.equal(patched.chatPreferences.fontScale, "large");
  assert.equal("maliciousField" in patched.notificationPreferences, false);
});

test("resetSettings resets only the requested scope without touching other scopes", async () => {
  const afterReset = await UserSettingsService.resetSettings(
    TEST_USER_ID,
    "notifications",
  );
  assert.equal(afterReset.notificationPreferences.showMessagePreview, true);
  assert.equal(afterReset.notificationPreferences.quietHours.enabled, false);
  // Chat & theme stay intact
  assert.equal(afterReset.themeMode, "dark");
  assert.equal(afterReset.chatPreferences.fontScale, "large");
});

test("isWithinQuietHours handles overnight windows accurately in Asia/Ho_Chi_Minh", () => {
  const overnight = {
    enabled: true,
    startTime: "22:00",
    endTime: "07:00",
    timezone: "Asia/Ho_Chi_Minh",
  };
  assert.equal(
    isWithinQuietHours(overnight, new Date("2026-12-04T23:30:00+07:00")),
    true,
  );
  assert.equal(
    isWithinQuietHours(overnight, new Date("2026-12-04T03:15:00+07:00")),
    true,
  );
  assert.equal(
    isWithinQuietHours(overnight, new Date("2026-12-04T12:00:00+07:00")),
    false,
  );
  assert.equal(
    isWithinQuietHours({ ...overnight, enabled: false }, new Date("2026-12-04T23:30:00+07:00")),
    false,
  );
});

test("evaluateChatPushPreference filters master toggle, DND, channels, mentions-only & lock-screen preview", () => {
  const midday = new Date("2026-12-04T12:00:00+07:00");
  const midnight = new Date("2026-12-04T01:00:00+07:00");

  // 1. Master switch OFF
  assert.equal(
    evaluateChatPushPreference(
      { notificationPreferences: { pushEnabled: false } },
      { isGroup: false, now: midday },
    ).allowed,
    false,
  );

  // 2. Quiet hours active
  assert.equal(
    evaluateChatPushPreference(
      {
        notificationPreferences: {
          pushEnabled: true,
          quietHours: {
            enabled: true,
            startTime: "22:00",
            endTime: "07:00",
            timezone: "Asia/Ho_Chi_Minh",
          },
        },
      },
      { isGroup: false, now: midnight },
    ).allowed,
    false,
  );

  // 3. Group mentions-only
  const mentionsOnlySettings = {
    notificationPreferences: {
      pushEnabled: true,
      showMessagePreview: false,
      soundEnabled: false,
      channels: {
        chatDirect: true,
        chatGroup: true,
        chatMentionsOnlyInGroup: true,
      },
    },
  };
  assert.equal(
    evaluateChatPushPreference(mentionsOnlySettings, {
      isGroup: true,
      isMentioned: false,
      now: midday,
    }).allowed,
    false,
  );
  const mentionedRes = evaluateChatPushPreference(mentionsOnlySettings, {
    isGroup: true,
    isMentioned: true,
    now: midday,
  });
  assert.equal(mentionedRes.allowed, true);
  assert.equal(mentionedRes.hidePreview, true);
  assert.equal(mentionedRes.soundEnabled, false);
});
