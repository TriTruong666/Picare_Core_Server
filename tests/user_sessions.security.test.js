"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("crypto");

const User = require("../src/models/user.model");
const UserSession = require("../src/models/user_session.model");
const SecurityAuditLog = require("../src/models/security_audit_log.model");
const JWTService = require("../src/services/jwt.service");
const AuthService = require("../src/services/auth.service");
const UserSessionService = require("../src/services/user_session.service");
const SocketService = require("../src/services/socket.service");

const TEST_USER_ID = crypto.randomUUID();
const TEST_EMAIL = `test-sess-${TEST_USER_ID.slice(0, 8)}@picare.vn`;
const INITIAL_PASSWORD = "InitialPassword@123";
const NEXT_PASSWORD = "RotatedPassword@456";

let sessionA = null;
let sessionB = null;
let tokenA = null;
let tokenB = null;

test.before(async () => {
  await User.create({
    userId: TEST_USER_ID,
    name: "Test Session User",
    email: TEST_EMAIL,
    password: INITIAL_PASSWORD,
    role: "default",
    status: "ACTIVE",
  });
});

test.after(async () => {
  await SecurityAuditLog.destroy({ where: { userId: TEST_USER_ID } });
  await UserSession.destroy({ where: { userId: TEST_USER_ID } });
  await User.destroy({ where: { userId: TEST_USER_ID } });
});

test("creates independent per-device sessions, embeds sid in JWT, and isolates Face ID per device", async () => {
  sessionA = await UserSessionService.createSession({
    userId: TEST_USER_ID,
    device: {
      deviceId: "iphone-16-pro-a",
      deviceName: "iPhone 16 Pro",
      platform: "ios",
      osVersion: "iOS 18.4",
    },
    ipAddress: "127.0.0.1",
  });
  sessionB = await UserSessionService.createSession({
    userId: TEST_USER_ID,
    device: {
      deviceId: "chrome-macbook-b",
      deviceName: "Chrome · macOS",
      platform: "web",
    },
    ipAddress: "127.0.0.1",
  });

  tokenA = JWTService.signUser("Test Session User", "default", TEST_USER_ID, 0, {
    sid: sessionA.id,
  });
  tokenB = JWTService.signUser("Test Session User", "default", TEST_USER_ID, 0, {
    sid: sessionB.id,
  });

  const verifiedA = await JWTService.verifyUserSession(tokenA);
  const verifiedB = await JWTService.verifyUserSession(tokenB);
  assert.equal(verifiedA.sid, sessionA.id);
  assert.equal(verifiedB.sid, sessionB.id);

  // Enable Face ID ONLY on Device A -> Device B must remain biometricEnabled = false
  const updatedA = await UserSessionService.updateCurrentSessionBiometric({
    userId: TEST_USER_ID,
    sessionId: sessionA.id,
    enabled: true,
    biometricType: "face_id",
    ipAddress: "127.0.0.1",
  });
  assert.equal(updatedA.biometricEnabled, true);
  assert.equal(updatedA.biometricType, "face_id");

  const list = await UserSessionService.listActiveSessions(
    TEST_USER_ID,
    sessionA.id,
  );
  assert.equal(list.total, 2);
  assert.equal(list.sessions[0].sessionId, sessionA.id);
  assert.equal(list.sessions[0].isCurrent, true);
  assert.equal(list.sessions[0].biometricEnabled, true);
  assert.equal(list.sessions[1].sessionId, sessionB.id);
  assert.equal(list.sessions[1].biometricEnabled, false);
});

test("revoking another device invalidates ONLY its JWT and disconnects ONLY its socket", async () => {
  // Cannot remote-revoke current session
  await assert.rejects(
    UserSessionService.revokeSession({
      userId: TEST_USER_ID,
      sessionId: sessionA.id,
      currentSessionId: sessionA.id,
    }),
    (err) => err.errorCode === "ERR_AUTH_030",
  );

  // Attach mock sockets for both sessions
  const disconnectedSids = [];
  SocketService.io = {
    sockets: {
      sockets: new Map([
        [
          "sock-a",
          {
            user: { userId: TEST_USER_ID, sid: sessionA.id },
            emit() {},
            disconnect() {
              disconnectedSids.push(sessionA.id);
            },
          },
        ],
        [
          "sock-b",
          {
            user: { userId: TEST_USER_ID, sid: sessionB.id },
            emit() {},
            disconnect() {
              disconnectedSids.push(sessionB.id);
            },
          },
        ],
      ]),
    },
  };
  SocketService.connectedUsers = new Map([
    [TEST_USER_ID, new Set(["sock-a", "sock-b"])],
  ]);

  try {
    await UserSessionService.revokeSession({
      userId: TEST_USER_ID,
      sessionId: sessionB.id,
      currentSessionId: sessionA.id,
      reason: "REMOTE_REVOKE",
      ipAddress: "127.0.0.1",
    });

    assert.deepEqual(disconnectedSids, [sessionB.id]);
    assert.equal(await JWTService.verifyUserSession(tokenB), null);
    assert.notEqual(await JWTService.verifyUserSession(tokenA), null);
  } finally {
    SocketService.io = null;
    SocketService.connectedUsers.clear();
  }
});

test("changePassword with keepCurrentSession issues a fresh valid token and revokes prior sessions", async () => {
  const result = await AuthService.changePassword({
    userId: TEST_USER_ID,
    oldPassword: INITIAL_PASSWORD,
    newPassword: NEXT_PASSWORD,
    keepCurrentSession: true,
    device: {
      deviceId: "iphone-16-pro-a",
      deviceName: "iPhone 16 Pro",
      platform: "ios",
    },
    ipAddress: "127.0.0.1",
  });

  assert.ok(result.token);
  assert.ok(result.sessionId);
  assert.equal(await JWTService.verifyUserSession(tokenA), null);
  const freshDecoded = await JWTService.verifyUserSession(result.token);
  assert.equal(freshDecoded.userId, TEST_USER_ID);
  assert.equal(freshDecoded.sid, result.sessionId);
});
