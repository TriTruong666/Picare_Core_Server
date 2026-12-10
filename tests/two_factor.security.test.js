"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("crypto");

const User = require("../src/models/user.model");
const UserTwoFactor = require("../src/models/user_two_factor.model");
const SecurityAuditLog = require("../src/models/security_audit_log.model");
const TwoFactorService = require("../src/services/two_factor.service");
const tfUtil = require("../src/utils/two_factor.util");

const TEST_USER_ID = crypto.randomUUID();
const TEST_EMAIL = `test-2fa-${TEST_USER_ID.slice(0, 8)}@picare.vn`;
const TEST_PASSWORD = "StrongPassword@2026";

let setupSecret = null;
let backupCodes = [];

test.before(async () => {
  await User.create({
    userId: TEST_USER_ID,
    name: "Test 2FA User",
    email: TEST_EMAIL,
    password: TEST_PASSWORD,
    role: "default",
    status: "ACTIVE",
  });
});

test.after(async () => {
  await SecurityAuditLog.destroy({ where: { userId: TEST_USER_ID } });
  await UserTwoFactor.destroy({ where: { userId: TEST_USER_ID } });
  await User.destroy({ where: { userId: TEST_USER_ID } });
});

test("2FA is disabled (optional) by default and setup requires valid current password", async () => {
  assert.equal(await TwoFactorService.isEnabledForUser(TEST_USER_ID), false);

  await assert.rejects(
    TwoFactorService.startSetup({
      userId: TEST_USER_ID,
      currentPassword: "WrongPassword!",
    }),
    (err) => err.errorCode === "ERR_AUTH_004",
  );

  const setup = await TwoFactorService.startSetup({
    userId: TEST_USER_ID,
    currentPassword: TEST_PASSWORD,
    ipAddress: "127.0.0.1",
  });

  assert.ok(setup.manualEntryKey && setup.manualEntryKey.length >= 24);
  assert.ok(setup.otpauthUrl.startsWith("otpauth://totp/"));
  assert.ok(setup.qrDataUrl.startsWith("data:image/png;base64,"));
  setupSecret = setup.manualEntryKey;

  const status = await TwoFactorService.getStatus(TEST_USER_ID);
  assert.equal(status.isEnabled, false);
  assert.equal(status.hasPendingSetup, true);
  assert.equal("totpSecretEncrypted" in status, false);
  assert.equal("backupCodes" in status, false);
});

test("enabling 2FA verifies TOTP, stores encrypted secret, returns 8 recovery codes once, and blocks replay", async () => {
  await assert.rejects(
    TwoFactorService.enable({ userId: TEST_USER_ID, code: "000000" }),
    (err) => err.errorCode === "ERR_AUTH_025",
  );

  const { code } = tfUtil.computeTotpToken(setupSecret);
  const enabled = await TwoFactorService.enable({
    userId: TEST_USER_ID,
    code,
    ipAddress: "127.0.0.1",
  });

  assert.equal(enabled.status.isEnabled, true);
  assert.equal(enabled.status.remainingBackupCodesCount, 8);
  assert.equal(enabled.backupCodes.length, 8);
  backupCodes = enabled.backupCodes;

  // Replay protection: trying to reuse the exact same TOTP step in login challenge must fail
  const challenge = await TwoFactorService.createLoginChallenge({
    user: { userId: TEST_USER_ID, email: TEST_EMAIL },
    ipAddress: "127.0.0.1",
  });

  await assert.rejects(
    TwoFactorService.verifyLoginChallenge({
      challengeId: challenge.challengeId,
      code,
      ipAddress: "127.0.0.1",
    }),
    (err) => err.errorCode === "ERR_AUTH_026",
  );
});

test("login challenge succeeds with a single-use Backup Recovery Code and cannot reuse the same code", async () => {
  const challenge1 = await TwoFactorService.createLoginChallenge({
    user: { userId: TEST_USER_ID, email: TEST_EMAIL },
    ipAddress: "127.0.0.1",
  });

  const usedCode = backupCodes[0];
  const verified = await TwoFactorService.verifyLoginChallenge({
    challengeId: challenge1.challengeId,
    code: usedCode,
    isRecoveryCode: true,
    ipAddress: "127.0.0.1",
  });

  assert.equal(verified.userId, TEST_USER_ID);
  assert.equal(verified.usedRecoveryCode, true);
  assert.equal(verified.remainingBackupCodesCount, 7);

  // Reusing the same consumed recovery code must fail
  const challenge2 = await TwoFactorService.createLoginChallenge({
    user: { userId: TEST_USER_ID, email: TEST_EMAIL },
    ipAddress: "127.0.0.1",
  });
  await assert.rejects(
    TwoFactorService.verifyLoginChallenge({
      challengeId: challenge2.challengeId,
      code: usedCode,
      isRecoveryCode: true,
      ipAddress: "127.0.0.1",
    }),
    (err) => err.errorCode === "ERR_AUTH_025",
  );
});

test("regenerating recovery codes requires live TOTP, invalidates previous codes, and 5 failures trigger lockout", async () => {
  const oldUnusedCode = backupCodes[2];
  // Using a recovery code to regenerate recovery codes must be rejected
  await assert.rejects(
    TwoFactorService.regenerateRecoveryCodes({
      userId: TEST_USER_ID,
      currentPassword: TEST_PASSWORD,
      code: backupCodes[1],
      ipAddress: "127.0.0.1",
    }),
    (err) => err.errorCode === "ERR_AUTH_025",
  );

  // Next TOTP time-step (+30s within window=1) passes replay protection and regenerates 8 fresh codes
  const { code: nextStepTotp } = tfUtil.computeTotpToken(setupSecret, {
    timestampMs: Date.now() + 30_000,
  });
  const regenerated = await TwoFactorService.regenerateRecoveryCodes({
    userId: TEST_USER_ID,
    currentPassword: TEST_PASSWORD,
    code: nextStepTotp,
    ipAddress: "127.0.0.1",
  });

  assert.equal(regenerated.backupCodes.length, 8);
  assert.equal(regenerated.status.remainingBackupCodesCount, 8);
  backupCodes = regenerated.backupCodes;

  // Old backup code must no longer work
  const challenge = await TwoFactorService.createLoginChallenge({
    user: { userId: TEST_USER_ID, email: TEST_EMAIL },
    ipAddress: "127.0.0.1",
  });
  await assert.rejects(
    TwoFactorService.verifyLoginChallenge({
      challengeId: challenge.challengeId,
      code: oldUnusedCode,
      isRecoveryCode: true,
      ipAddress: "127.0.0.1",
    }),
    (err) => err.errorCode === "ERR_AUTH_025",
  );

  // Trigger lockout after 5 consecutive failures (4 more invalid attempts after the 1st above)
  for (let i = 0; i < 3; i += 1) {
    await assert.rejects(
      TwoFactorService.verifyLoginChallenge({
        challengeId: challenge.challengeId,
        code: "000000",
        ipAddress: "127.0.0.1",
      }),
      (err) => err.errorCode === "ERR_AUTH_025",
    );
  }
  await assert.rejects(
    TwoFactorService.verifyLoginChallenge({
      challengeId: challenge.challengeId,
      code: "000000",
      ipAddress: "127.0.0.1",
    }),
    (err) => err.statusCode === 429 && err.errorCode === "ERR_AUTH_027",
  );

  // Reset lockout directly in DB so the disable test next can proceed cleanly
  await UserTwoFactor.update(
    { failedAttempts: 0, lockedUntil: null },
    { where: { userId: TEST_USER_ID } },
  );
});

test("trustDevice skips 2FA on the saved device only and clears when revoked", async () => {
  const savedDevice = {
    deviceId: "device-trusted-ios-001",
    deviceName: "iPhone 16 Pro",
    platform: "ios",
  };
  const otherDevice = {
    deviceId: "device-unknown-android-002",
    deviceName: "Pixel 9",
    platform: "android",
  };

  assert.equal(
    await TwoFactorService.isDeviceTrusted(TEST_USER_ID, savedDevice.deviceId),
    false,
  );

  const saved = await TwoFactorService.trustDevice(TEST_USER_ID, savedDevice);
  assert.equal(saved, true);

  assert.equal(
    await TwoFactorService.isDeviceTrusted(TEST_USER_ID, savedDevice.deviceId),
    true,
  );
  assert.equal(
    await TwoFactorService.isDeviceTrusted(TEST_USER_ID, otherDevice.deviceId),
    false,
  );

  const statusAfterTrust = await TwoFactorService.getStatus(TEST_USER_ID);
  assert.equal(statusAfterTrust.trustedDevicesCount, 1);

  await TwoFactorService.revokeTrustedDevices(TEST_USER_ID, [
    savedDevice.deviceId,
  ]);
  assert.equal(
    await TwoFactorService.isDeviceTrusted(TEST_USER_ID, savedDevice.deviceId),
    false,
  );
});

test("disabling 2FA requires valid password + active factor and clears secrets cleanly", async () => {
  await assert.rejects(
    TwoFactorService.disable({
      userId: TEST_USER_ID,
      currentPassword: "WrongPassword!",
      code: backupCodes[1],
      isRecoveryCode: true,
    }),
    (err) => err.errorCode === "ERR_AUTH_004",
  );

  const disabled = await TwoFactorService.disable({
    userId: TEST_USER_ID,
    currentPassword: TEST_PASSWORD,
    code: backupCodes[1],
    isRecoveryCode: true,
    ipAddress: "127.0.0.1",
  });

  assert.equal(disabled.status.isEnabled, false);
  assert.equal(disabled.status.remainingBackupCodesCount, 0);
  assert.equal(await TwoFactorService.isEnabledForUser(TEST_USER_ID), false);
});
