"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const grpc = require("@grpc/grpc-js");

const AuthService = require("../src/services/auth.service");
const ChatService = require("../src/services/chat.service");
const MailService = require("../src/services/mail.service");
const grpcAuthHandler = require("../src/services/grpc_auth.handler");
const grpcMailHandler = require("../src/services/grpc_mail.handler");
const SocketService = require("../src/services/socket.service");
const { User, Role } = require("../src/models");
const { Conversation, ConversationMember } = require("../src/models/chat");
const { UserRoles } = require("../src/common/enum/role.enum");
const {
  USER_STATUS,
  USER_DEACTIVATION_REASONS,
} = require("../src/common/enum/user.enum");
const {
  PICARE_GROUP_DB_ID,
  PICARE_INTERN_GROUP_DB_ID,
  PICARE_INTERN_GROUP_PUBLIC_ID,
  PERSONAL_SPACE_CONTEXT_TYPE,
  SYSTEM_ADMIN_USER_ID,
} = require("../src/common/chat_constants");

const callGrpc = (fn, request, token = "") =>
  new Promise((resolve) => {
    const metadata = new grpc.Metadata();
    if (token) metadata.set("x-service-token", token);
    fn({ request, metadata }, (err, res) => resolve({ err, res }));
  });

test("AuthService.assertAccountStatusActive differentiates PENDING_SETUP, INTERNSHIP_EXPIRED, INACTIVE, and ACTIVE", () => {
  assert.throws(
    () =>
      AuthService.assertAccountStatusActive({
        status: USER_STATUS.PENDING_SETUP,
        role: UserRoles.INTERN,
      }),
    (err) => err?.statusCode === 403 && err?.errorCode === "ERR_AUTH_017",
  );

  assert.throws(
    () =>
      AuthService.assertAccountStatusActive({
        status: USER_STATUS.INACTIVE,
        role: UserRoles.INTERN,
        deactivatedReason: USER_DEACTIVATION_REASONS.INTERNSHIP_EXPIRED,
      }),
    (err) => err?.statusCode === 403 && err?.errorCode === "ERR_AUTH_018",
  );

  assert.throws(
    () =>
      AuthService.assertAccountStatusActive({
        status: USER_STATUS.INACTIVE,
        role: UserRoles.DEFAULT,
      }),
    (err) => err?.statusCode === 403 && err?.errorCode === "ERR_AUTH_013",
  );

  assert.doesNotThrow(() =>
    AuthService.assertAccountStatusActive({
      status: USER_STATUS.ACTIVE,
      role: UserRoles.INTERN,
    }),
  );
});

test("gRPC ProvisionInternUser validates service token, password strength, duplicate email, and creates/reuses PENDING_SETUP intern", async (t) => {
  const prevToken = process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN;
  process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN = "test-intern-svc-token";
  t.after(() => {
    if (prevToken === undefined) delete process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN;
    else process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN = prevToken;
  });

  // 1. Rejects wrong service token
  const unauth = await callGrpc(
    grpcAuthHandler.provisionInternUser,
    { name: "A", email: "a@picare.vn", tempPassword: "Strong!Password1" },
    "wrong-token",
  );
  assert.equal(unauth.err?.code, grpc.status.UNAUTHENTICATED);

  // 2. Rejects weak temp password
  const weak = await callGrpc(
    grpcAuthHandler.provisionInternUser,
    { name: "A", email: "a@picare.vn", tempPassword: "weak" },
    "test-intern-svc-token",
  );
  assert.equal(weak.err?.code, grpc.status.INVALID_ARGUMENT);

  // 3. Rejects duplicate email owned by another user
  t.mock.method(Role, "findOne", async () => ({ id: 9, name: "intern" }));
  t.mock.method(User.sequelize, "transaction", async (fn) =>
    fn({ LOCK: { UPDATE: "UPDATE" } }),
  );
  t.mock.method(User, "findOne", async ({ where }) => {
    if (where.email === "taken@picare.vn") {
      return { userId: "other-user-1", email: "taken@picare.vn" };
    }
    return null;
  });
  const dup = await callGrpc(
    grpcAuthHandler.provisionInternUser,
    {
      name: "Dup Intern",
      email: "taken@picare.vn",
      tempPassword: "Strong!Password1",
    },
    "test-intern-svc-token",
  );
  assert.equal(dup.err?.code, grpc.status.ALREADY_EXISTS);

  // 4. Creates new PENDING_SETUP intern cleanly
  let createdPayload = null;
  t.mock.method(User, "create", async (data) => {
    createdPayload = data;
    return {
      userId: "core-intern-new-1",
      email: data.email,
      status: data.status,
    };
  });
  const ok = await callGrpc(
    grpcAuthHandler.provisionInternUser,
    {
      name: "Nguyen Thuc Tap",
      email: "new.intern@picare.vn",
      phone: "0909123456",
      tempPassword: "Strong!Password1",
    },
    "test-intern-svc-token",
  );
  assert.equal(ok.err, null);
  assert.equal(ok.res.success, true);
  assert.equal(ok.res.userId, "core-intern-new-1");
  assert.equal(ok.res.status, USER_STATUS.PENDING_SETUP);
  assert.equal(createdPayload.role, UserRoles.INTERN);
  assert.equal(createdPayload.mustChangePassword, true);
});

test("gRPC ActivateInternUser enforces temp password verification, strong distinct new password, and joins picare_intern_group", async (t) => {
  const prevToken = process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN;
  process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN = "test-intern-svc-token";
  t.after(() => {
    if (prevToken === undefined) delete process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN;
    else process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN = prevToken;
  });

  // Same newPassword as tempPassword -> rejected
  const samePw = await callGrpc(
    grpcAuthHandler.activateInternUser,
    {
      userId: "u-intern-1",
      tempPassword: "Temp!Password1",
      newPassword: "Temp!Password1",
    },
    "test-intern-svc-token",
  );
  assert.equal(samePw.err?.code, grpc.status.INVALID_ARGUMENT);

  // Weak newPassword -> rejected
  const weakPw = await callGrpc(
    grpcAuthHandler.activateInternUser,
    {
      userId: "u-intern-1",
      tempPassword: "Temp!Password1",
      newPassword: "password123",
    },
    "test-intern-svc-token",
  );
  assert.equal(weakPw.err?.code, grpc.status.INVALID_ARGUMENT);

  // Wrong temp password -> PERMISSION_DENIED
  t.mock.method(User.sequelize, "transaction", async (fn) =>
    fn({ LOCK: { UPDATE: "UPDATE" } }),
  );
  let updatedFields = null;
  const fakeUser = {
    userId: "u-intern-1",
    email: "intern@picare.vn",
    role: UserRoles.INTERN,
    status: USER_STATUS.PENDING_SETUP,
    phone: null,
    comparePassword: async (candidate) => candidate === "Temp!Password1",
    update: async (fields) => {
      updatedFields = fields;
      fakeUser.status = fields.status;
    },
  };
  t.mock.method(User, "findOne", async ({ where }) =>
    where.userId === "u-intern-1" ? fakeUser : null,
  );

  const wrongTemp = await callGrpc(
    grpcAuthHandler.activateInternUser,
    {
      userId: "u-intern-1",
      tempPassword: "Wrong!Password9",
      newPassword: "BrandNew!Password2",
    },
    "test-intern-svc-token",
  );
  assert.equal(wrongTemp.err?.code, grpc.status.PERMISSION_DENIED);

  // Valid activation -> sets ACTIVE + mustChangePassword=false + joins picare_intern_group
  const addedToInternGroup = [];
  t.mock.method(ChatService, "addUserToInternGroup", async (uid) => {
    addedToInternGroup.push(uid);
  });

  const activated = await callGrpc(
    grpcAuthHandler.activateInternUser,
    {
      userId: "u-intern-1",
      tempPassword: "Temp!Password1",
      newPassword: "BrandNew!Password2",
      name: "Intern Updated",
    },
    "test-intern-svc-token",
  );
  assert.equal(activated.err, null);
  assert.equal(activated.res.success, true);
  assert.equal(activated.res.status, USER_STATUS.ACTIVE);
  assert.equal(updatedFields.mustChangePassword, false);
  assert.equal(updatedFields.status, USER_STATUS.ACTIVE);
  assert.deepEqual(addedToInternGroup, ["u-intern-1"]);
});

test("gRPC DeactivateInternUser & ReactivateInternUser disconnect sockets and guard setup completion", async (t) => {
  const prevToken = process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN;
  process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN = "test-intern-svc-token";
  t.after(() => {
    if (prevToken === undefined) delete process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN;
    else process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN = prevToken;
  });

  const disconnected = [];
  t.mock.method(SocketService, "disconnectUser", (uid, reason) => {
    disconnected.push({ uid, reason });
  });
  t.mock.method(ChatService, "addUserToInternGroup", async () => null);

  const internRecord = {
    userId: "u-intern-lock",
    role: UserRoles.INTERN,
    status: USER_STATUS.ACTIVE,
    mustChangePassword: false,
    update: async (fields) => Object.assign(internRecord, fields),
  };
  t.mock.method(User, "findOne", async () => internRecord);

  const locked = await callGrpc(
    grpcAuthHandler.deactivateInternUser,
    { userId: "u-intern-lock", reason: USER_DEACTIVATION_REASONS.INTERNSHIP_EXPIRED },
    "test-intern-svc-token",
  );
  assert.equal(locked.err, null);
  assert.equal(locked.res.status, USER_STATUS.INACTIVE);
  assert.equal(
    internRecord.deactivatedReason,
    USER_DEACTIVATION_REASONS.INTERNSHIP_EXPIRED,
  );
  assert.deepEqual(disconnected, [
    { uid: "u-intern-lock", reason: "internship_expired" },
  ]);

  // Reactivating works when mustChangePassword === false
  const reactivated = await callGrpc(
    grpcAuthHandler.reactivateInternUser,
    { userId: "u-intern-lock" },
    "test-intern-svc-token",
  );
  assert.equal(reactivated.err, null);
  assert.equal(reactivated.res.status, USER_STATUS.ACTIVE);

  // Reactivating fails if intern never finished first-time setup
  internRecord.mustChangePassword = true;
  const blockedReactivate = await callGrpc(
    grpcAuthHandler.reactivateInternUser,
    { userId: "u-intern-lock" },
    "test-intern-svc-token",
  );
  assert.equal(blockedReactivate.err?.code, grpc.status.FAILED_PRECONDITION);
});

test("gRPC SendInternInvitationMail renders Công ty TNHH Picare Việt Nam email with join key, temp password & setup warning", async (t) => {
  const prevToken = process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN;
  process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN = "test-mail-token";
  t.after(() => {
    if (prevToken === undefined) delete process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN;
    else process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN = prevToken;
  });

  let capturedMail = null;
  t.mock.method(MailService, "sendMail", async (opts) => {
    capturedMail = opts;
    return { accepted: [opts.to], rejected: [], messageId: "msg-intern-1" };
  });

  const badAuth = await callGrpc(
    grpcMailHandler.sendInternInvitationMail,
    {},
    "bad-token",
  );
  assert.equal(badAuth.err?.code, grpc.status.UNAUTHENTICATED);

  const ok = await callGrpc(
    grpcMailHandler.sendInternInvitationMail,
    {
      to: "intern@picare.vn",
      recipientName: "Tran Van Intern",
      departmentName: "Phòng Công nghệ",
      position: "Thực tập sinh Mobile",
      inviterName: "Trưởng phòng IT",
      accountEmail: "intern@picare.vn",
      tempPassword: "Ab12!@Cd34#$",
      encryptedJoinKey: "PIC-INT-SAMPLEKEY1234567890",
      startDate: "2026-03-01",
      endDate: "2026-06-01",
      expiresAt: new Date(Date.now() + 86400 * 1000).toISOString(),
    },
    "test-mail-token",
  );

  assert.equal(ok.err, null);
  assert.equal(ok.res.success, true);
  assert.ok(capturedMail.html.includes("Công ty TNHH Picare Việt Nam"));
  assert.ok(capturedMail.html.includes("PIC-INT-SAMPLEKEY1234567890"));
  assert.ok(capturedMail.html.includes("Ab12!@Cd34#$"));
  assert.ok(capturedMail.html.includes("chưa thể đăng nhập trực tiếp"));
  // Strict editorial monochrome email rules: no tracking, no bold, no colorful boxes
  assert.equal(/letter-spacing/i.test(capturedMail.html), false);
  assert.equal(/text-transform:\s*uppercase/i.test(capturedMail.html), false);
  assert.equal(/<strong|<b\b|font-weight:\s*(?:600|700|bold)/i.test(capturedMail.html), false);
  assert.equal(/#eff6ff|#fffbeb|#0f172a|#2563eb|#d97706/i.test(capturedMail.html), false);
  assert.ok(Array.isArray(capturedMail.attachments));
  assert.equal(capturedMail.attachments.length, 2);
});

test("Core ChatService strictly blocks interns from picare_group and PERSONAL_SPACE and protects picare_intern_group", async (t) => {
  t.mock.method(User, "findOne", async ({ where }) => {
    if (where.userId === "u-intern-chat") {
      return {
        userId: "u-intern-chat",
        role: UserRoles.INTERN,
        status: USER_STATUS.ACTIVE,
      };
    }
    return {
      userId: where.userId,
      role: UserRoles.ECOM_STAFF,
      status: USER_STATUS.ACTIVE,
    };
  });

  // 1. ensurePersonalSpace returns null for intern
  const ps = await ChatService.ensurePersonalSpace("u-intern-chat");
  assert.equal(ps, null);

  // 2. addUserToPicareGroup returns null for intern
  const pg = await ChatService.addUserToPicareGroup("u-intern-chat");
  assert.equal(pg, null);

  // 3. Direct access to picare_group is forbidden for intern
  await assert.rejects(
    () => ChatService.getConversationDetail("picare_group", "u-intern-chat"),
    (err) => err?.statusCode === 403,
  );

  // 4. Direct access to PERSONAL_SPACE messages/send/clear is forbidden for intern
  const personalSpaceConv = {
    id: "ps-conv-1",
    contextType: PERSONAL_SPACE_CONTEXT_TYPE,
    contextId: "u-intern-chat",
    createdBy: "u-intern-chat",
  };
  t.mock.method(Conversation, "findByPk", async (id) => {
    if (id === PICARE_GROUP_DB_ID) {
      return { id: PICARE_GROUP_DB_ID, contextType: "PICARE_GROUP" };
    }
    if (id === "ps-conv-1") return personalSpaceConv;
    return null;
  });
  t.mock.method(ConversationMember, "findOne", async () => ({
    conversationId: "ps-conv-1",
    userId: "u-intern-chat",
    leftAt: null,
  }));

  await assert.rejects(
    () => ChatService.getMessages("picare_group", "u-intern-chat"),
    (err) => err?.statusCode === 403,
  );
  await assert.rejects(
    () =>
      ChatService.sendMessage("picare_group", "u-intern-chat", {
        content: "hello",
      }),
    (err) => err?.statusCode === 403,
  );
  await assert.rejects(
    () =>
      ChatService.sendMessage("ps-conv-1", "u-intern-chat", {
        content: "note",
      }),
    (err) => err?.statusCode === 403,
  );
  await assert.rejects(
    () => ChatService.clearPersonalSpaceData("ps-conv-1", "u-intern-chat"),
    (err) => err?.statusCode === 403,
  );

  // 5. Official picare_intern_group is protected against edit/remove/delete/dissolve
  await assert.rejects(
    () =>
      ChatService.updateConversation(
        PICARE_INTERN_GROUP_PUBLIC_ID,
        "u-admin",
        { name: "Hacked" },
        "admin",
      ),
    (err) => err?.statusCode === 403,
  );
  await assert.rejects(
    () =>
      ChatService.removeMember(
        PICARE_INTERN_GROUP_DB_ID,
        "u-intern-chat",
        "u-intern-chat",
        "intern",
      ),
    (err) => err?.statusCode === 403,
  );
  await assert.rejects(
    () =>
      ChatService.deleteConversationForMe(
        PICARE_INTERN_GROUP_PUBLIC_ID,
        "u-intern-chat",
      ),
    (err) => err?.statusCode === 403,
  );
  await assert.rejects(
    () =>
      ChatService.dissolveGroup(
        PICARE_INTERN_GROUP_PUBLIC_ID,
        SYSTEM_ADMIN_USER_ID,
        "admin",
      ),
    (err) => err?.statusCode === 403,
  );
});

test("gRPC IssueOnboardingSession enforces service token, delegates to AuthService.completeLogin, and returns accessToken", async (t) => {
  const prevToken = process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN;
  process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN = "test-onboarding-session-token";
  t.after(() => {
    if (prevToken === undefined) delete process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN;
    else process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN = prevToken;
  });

  // 1. Rejects missing/invalid service token
  const unauth = await callGrpc(
    grpcAuthHandler.issueOnboardingSession,
    { userId: "u-intern-ready" },
    "wrong-token",
  );
  assert.equal(unauth.err?.code, grpc.status.UNAUTHENTICATED);

  // 2. Rejects empty userId
  const missingUser = await callGrpc(
    grpcAuthHandler.issueOnboardingSession,
    { userId: "   " },
    "test-onboarding-session-token",
  );
  assert.equal(missingUser.err?.code, grpc.status.INVALID_ARGUMENT);

  // 3. Issues real Core session token via AuthService.completeLogin
  let capturedArgs = null;
  t.mock.method(AuthService, "completeLogin", async (args) => {
    capturedArgs = args;
    return {
      token: "core.jwt.onboarding.token",
      sessionId: "sess-onboarding-42",
    };
  });

  const issued = await callGrpc(
    grpcAuthHandler.issueOnboardingSession,
    {
      userId: "u-intern-ready",
      ipAddress: "203.0.113.5",
      userAgent: "PicareOfficeMobile/1.0",
      device: "Picare Office Mobile",
    },
    "test-onboarding-session-token",
  );
  assert.equal(issued.err, null);
  assert.equal(issued.res.success, true);
  assert.equal(issued.res.accessToken, "core.jwt.onboarding.token");
  assert.equal(issued.res.sessionId, "sess-onboarding-42");
  assert.equal(capturedArgs.userId, "u-intern-ready");
  assert.equal(capturedArgs.trustIp, true);
  assert.equal(capturedArgs.device, "Picare Office Mobile");
});
