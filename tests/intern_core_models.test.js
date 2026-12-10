const test = require("node:test");
const assert = require("node:assert/strict");

const { UserRoles, ROLES } = require("../src/common/enum/role.enum");
const {
  USER_STATUS,
  USER_STATUS_VALUES,
  USER_DEACTIVATION_REASONS,
} = require("../src/common/enum/user.enum");
const chatConstants = require("../src/common/chat_constants");
const User = require("../src/models/user.model");

test("Core Role & Status enums include intern and PENDING_SETUP", () => {
  assert.equal(UserRoles.INTERN, "intern");
  assert.equal(UserRoles.HR, "hr");
  assert.equal(UserRoles.ADMIN, "admin");
  assert.ok(ROLES.includes("intern"));

  assert.equal(USER_STATUS.ACTIVE, "ACTIVE");
  assert.equal(USER_STATUS.INACTIVE, "INACTIVE");
  assert.equal(USER_STATUS.PENDING_SETUP, "PENDING_SETUP");
  assert.deepEqual(USER_STATUS_VALUES, ["ACTIVE", "INACTIVE", "PENDING_SETUP"]);
  assert.equal(
    USER_DEACTIVATION_REASONS.INTERNSHIP_EXPIRED,
    "INTERNSHIP_EXPIRED",
  );
});

test("Chat constants resolve and identify picare_intern_group cleanly without clashing with picare_group", () => {
  assert.equal(chatConstants.PICARE_INTERN_GROUP_PUBLIC_ID, "picare_intern_group");
  assert.notEqual(
    chatConstants.PICARE_INTERN_GROUP_DB_ID,
    chatConstants.PICARE_GROUP_DB_ID,
  );
  assert.equal(
    chatConstants.resolveDbConversationId("picare_intern_group"),
    chatConstants.PICARE_INTERN_GROUP_DB_ID,
  );
  assert.equal(
    chatConstants.toPublicConversationId(chatConstants.PICARE_INTERN_GROUP_DB_ID),
    "picare_intern_group",
  );
  assert.equal(
    chatConstants.resolveDbConversationId("picare_group"),
    chatConstants.PICARE_GROUP_DB_ID,
  );
  assert.equal(
    chatConstants.toPublicConversationId(chatConstants.PICARE_GROUP_DB_ID),
    "picare_group",
  );
  assert.equal(chatConstants.isValidConversationIdentifier("picare_intern_group"), true);
  assert.equal(chatConstants.isValidConversationIdentifier("picare_group"), true);
  assert.equal(
    chatConstants.isValidConversationIdentifier(chatConstants.PICARE_INTERN_GROUP_DB_ID),
    true,
  );
  assert.equal(chatConstants.isInternGroupIdentifier("picare_intern_group"), true);
  assert.equal(
    chatConstants.isInternGroupIdentifier(chatConstants.PICARE_INTERN_GROUP_DB_ID),
    true,
  );
  assert.equal(chatConstants.isInternGroupIdentifier("picare_group"), false);
  assert.equal(chatConstants.isPicareGroupIdentifier("picare_group"), true);
  assert.equal(chatConstants.isPicareGroupIdentifier("picare_intern_group"), false);
});

test("User model validates PENDING_SETUP intern accounts and rejects invalid statuses", async () => {
  const internUser = User.build({
    name: "Nguyen Van Thuc Tap",
    email: "intern.test@picare.vn",
    password: "StrongPassword!123",
    role: UserRoles.INTERN,
    status: USER_STATUS.PENDING_SETUP,
    mustChangePassword: true,
  });

  await internUser.validate();
  assert.equal(internUser.role, "intern");
  assert.equal(internUser.status, "PENDING_SETUP");
  assert.equal(internUser.mustChangePassword, true);

  const invalidStatusUser = User.build({
    name: "Invalid Status",
    email: "invalid@picare.vn",
    password: "StrongPassword!123",
    role: UserRoles.INTERN,
    status: "DELETED_FAKE",
  });
  await assert.rejects(() => invalidStatusUser.validate());
});

test("User beforeUpdate hook tracks passwordChangedAt, deactivatedAt, and bumps sessionVersion", async () => {
  const buildPersistedIntern = (overrides = {}) => {
    const u = User.build(
      {
        userId: "424e7bd7-8f7f-46a0-8848-fb6bfa70c199",
        name: "Intern Hook Test",
        email: "intern.hook@picare.vn",
        password: "already-hashed-password",
        role: UserRoles.INTERN,
        status: USER_STATUS.ACTIVE,
        sessionVersion: 0,
        ...overrides,
      },
      { isNewRecord: false },
    );
    u._previousDataValues = { ...u.dataValues };
    u._changed.clear();
    return u;
  };

  // 1. Deactivating sets deactivatedAt and bumps sessionVersion
  const internUser = buildPersistedIntern();
  internUser.status = USER_STATUS.INACTIVE;
  internUser.deactivatedReason = USER_DEACTIVATION_REASONS.INTERNSHIP_EXPIRED;
  await User.runHooks("beforeUpdate", internUser);
  assert.ok(internUser.deactivatedAt instanceof Date);
  assert.equal(internUser.sessionVersion, 1);

  // 2. Reactivating clears deactivatedAt & deactivatedReason and bumps sessionVersion
  internUser._previousDataValues = { ...internUser.dataValues };
  internUser._changed.clear();
  internUser.status = USER_STATUS.ACTIVE;
  await User.runHooks("beforeUpdate", internUser);
  assert.equal(internUser.deactivatedAt, null);
  assert.equal(internUser.deactivatedReason, null);
  assert.equal(internUser.sessionVersion, 2);

  // 3. Password reset hashes password, records passwordChangedAt, and bumps sessionVersion
  const pendingIntern = buildPersistedIntern({
    status: USER_STATUS.PENDING_SETUP,
    mustChangePassword: true,
  });
  pendingIntern.password = "NewStrongPass!2026";
  pendingIntern.status = USER_STATUS.ACTIVE;
  pendingIntern.mustChangePassword = false;
  await User.runHooks("beforeUpdate", pendingIntern);
  assert.notEqual(pendingIntern.password, "NewStrongPass!2026");
  assert.ok(pendingIntern.passwordChangedAt instanceof Date);
  assert.equal(pendingIntern.sessionVersion, 1);
});

test("User afterCreate hook never adds intern or PENDING_SETUP users to picare_group", async () => {
  const chatServicePath = require.resolve("../src/services/chat.service");
  const originalCache = require.cache[chatServicePath];
  const calls = { picareGroup: [], internGroup: [] };

  require.cache[chatServicePath] = {
    id: chatServicePath,
    filename: chatServicePath,
    loaded: true,
    exports: {
      addUserToPicareGroup: async (uid) => {
        calls.picareGroup.push(uid);
      },
      addUserToInternGroup: async (uid) => {
        calls.internGroup.push(uid);
      },
    },
  };

  try {
    const afterCreateHooks = User.options.hooks.afterCreate;
    const hook = Array.isArray(afterCreateHooks)
      ? afterCreateHooks[0]
      : afterCreateHooks;

    // 1. PENDING_SETUP intern -> neither group
    hook({
      userId: "u-intern-pending",
      role: UserRoles.INTERN,
      status: USER_STATUS.PENDING_SETUP,
    });
    // 2. ACTIVE intern -> ONLY picare_intern_group, NEVER picare_group
    hook({
      userId: "u-intern-active",
      role: UserRoles.INTERN,
      status: USER_STATUS.ACTIVE,
    });
    // 3. ACTIVE HR -> BOTH picare_group AND picare_intern_group
    hook({
      userId: "u-hr-active",
      role: UserRoles.HR,
      status: USER_STATUS.ACTIVE,
    });
    // 4. ACTIVE regular employee -> ONLY picare_group
    hook({
      userId: "u-staff-active",
      role: UserRoles.ECOM_STAFF,
      status: USER_STATUS.ACTIVE,
    });

    await new Promise((resolve) => setImmediate(resolve));

    assert.deepEqual(calls.picareGroup, ["u-hr-active", "u-staff-active"]);
    assert.deepEqual(calls.internGroup, ["u-intern-active", "u-hr-active"]);
  } finally {
    if (originalCache) require.cache[chatServicePath] = originalCache;
    else delete require.cache[chatServicePath];
  }
});
