"use strict";

require("dotenv").config();

const sequelize = require("../src/config/postgres.config");
require("../src/models");
const User = require("../src/models/user.model");
const Role = require("../src/models/role.model");
const UserTwoFactor = require("../src/models/user_two_factor.model");
const ChatService = require("../src/services/chat.service");
const JWTService = require("../src/services/jwt.service");
const { USER_STATUS } = require("../src/common/enum/user.enum");
const { Conversation } = require("../src/models/chat");

const DEFAULT_PASSWORD =
  process.env.IOS_REVIEWER_PASSWORD || "PicareReview@2026";

const REVIEWERS = [
  {
    userId: "99000000-0000-4000-8000-000000000001",
    email: "ios_previewer_1@picare.vn",
    name: "Picare iOS Reviewer 01",
    phone: "0909000101",
    role: "admin",
  },
  {
    userId: "99000000-0000-4000-8000-000000000002",
    email: "ios_previewer_2@picare.vn",
    name: "Picare iOS Reviewer 02",
    phone: "0909000102",
    role: "admin",
  },
];

async function ensureReviewerUser(spec, adminRoleId) {
  let user = await User.findOne({ where: { email: spec.email } });
  if (!user) {
    user = await User.findOne({ where: { userId: spec.userId } });
  }

  if (!user) {
    user = await User.create({
      userId: spec.userId,
      name: spec.name,
      email: spec.email,
      password: DEFAULT_PASSWORD,
      phone: spec.phone,
      role: spec.role,
      roleId: adminRoleId,
      status: USER_STATUS.ACTIVE,
      bypassIpVerification: true,
      deactivatedReason: null,
      deactivatedAt: null,
    });
    console.log(`[SEED_CORE] Created user ${spec.email} (${user.userId})`);
  } else {
    await user.update({
      name: spec.name,
      phone: spec.phone,
      role: spec.role,
      roleId: adminRoleId,
      status: USER_STATUS.ACTIVE,
      bypassIpVerification: true,
      deactivatedReason: null,
      deactivatedAt: null,
      password: DEFAULT_PASSWORD,
    });
    console.log(`[SEED_CORE] Updated user ${spec.email} (${user.userId})`);
  }

  // Ensure 2FA does not block App Store Reviewer login
  await UserTwoFactor.destroy({ where: { userId: user.userId } }).catch(
    () => {},
  );
  await JWTService.invalidateUserCache(user.userId).catch(() => {});

  return user;
}

async function seedReviewerChats(user1, user2) {
  // 1. Direct 1-on-1 conversation between Reviewer 01 & Reviewer 02
  const directConv = await ChatService.createConversation(user1.userId, {
    type: "private",
    memberIds: [user2.userId],
    scopeSystem: "OFFICE",
    companyId: "PIC",
  });

  const directMessages = [
    {
      senderId: user2.userId,
      clientMessageId: "seed-ios-rev-direct-01",
      content:
        "Chào Reviewer 01! Đây là phòng chat trực tiếp 1-1 trên Picare Office để kiểm thử nhắn tin realtime, ghim tin nhắn, thả cảm xúc và gọi VoIP CallKit.",
    },
    {
      senderId: user1.userId,
      clientMessageId: "seed-ios-rev-direct-02",
      content:
        "Xác nhận đã nhận tin! Bạn có thể nhấn giữ vào tin nhắn để trả lời, ghim hoặc báo cáo tin nhắn, và mở phần Thông tin ở góc trên bên phải để kiểm thử chặn/bỏ chặn người dùng.",
    },
    {
      senderId: user2.userId,
      clientMessageId: "seed-ios-rev-direct-03",
      content:
        "Lịch họp đồng bộ Picare Office hôm nay đã được tạo sẵn trong mục Họp trực tuyến. Mình sẵn sàng test gọi thoại / video bất cứ lúc nào!",
    },
  ];

  for (const msg of directMessages) {
    await ChatService.sendMessage(directConv.id, msg.senderId, {
      content: msg.content,
      type: "text",
      clientMessageId: msg.clientMessageId,
    });
  }

  // 2. Dedicated Review Group conversation (isolated so real staff are never spammed)
  let groupConv = await Conversation.findOne({
    where: {
      type: "group",
      contextType: "ios_review_workspace",
      contextId: "picare-ios-review-group-v1",
    },
  });

  if (!groupConv) {
    groupConv = await ChatService.createConversation(user1.userId, {
      type: "group",
      name: "Picare iOS Review Workspace",
      description:
        "Không gian trao đổi nhóm dành cho kiểm thử ứng dụng Picare Office trên iOS.",
      memberIds: [user2.userId],
      scopeSystem: "OFFICE",
      companyId: "PIC",
      contextType: "ios_review_workspace",
      contextId: "picare-ios-review-group-v1",
    });
  }

  const groupMessages = [
    {
      senderId: user1.userId,
      clientMessageId: "seed-ios-rev-group-01",
      content:
        "Chào mừng đến với nhóm Picare iOS Review Workspace! Tại đây có thể kiểm thử nhắn tin nhóm, @mention, ghim tin nhắn, tìm kiếm tin nhắn mã hóa và gọi nhóm.",
    },
    {
      senderId: user2.userId,
      clientMessageId: "seed-ios-rev-group-02",
      content:
        "Đã đồng bộ đầy đủ dữ liệu mẫu: Lịch làm việc, Ghi chú Pinote, Công việc Dự án, Họp trực tuyến, Nghỉ phép và Bảng tin Pisoci@l.",
    },
  ];

  for (const msg of groupMessages) {
    await ChatService.sendMessage(groupConv.id, msg.senderId, {
      content: msg.content,
      type: "text",
      clientMessageId: msg.clientMessageId,
    });
  }

  return { directConversationId: directConv.id, groupConversationId: groupConv.id };
}

async function main() {
  try {
    await sequelize.authenticate();

    const [adminRole] = await Role.findOrCreate({
      where: { name: "admin" },
      defaults: { name: "admin" },
    });

    const user1 = await ensureReviewerUser(REVIEWERS[0], adminRole.id);
    const user2 = await ensureReviewerUser(REVIEWERS[1], adminRole.id);

    const chatInfo = await seedReviewerChats(user1, user2);

    console.log(
      JSON.stringify(
        {
          ok: true,
          reviewers: [
            {
              email: user1.email,
              userId: user1.userId,
              role: user1.role,
              status: user1.status,
              bypassIpVerification: user1.bypassIpVerification,
            },
            {
              email: user2.email,
              userId: user2.userId,
              role: user2.role,
              status: user2.status,
              bypassIpVerification: user2.bypassIpVerification,
            },
          ],
          chatInfo,
        },
        null,
        2,
      ),
    );
    process.exit(0);
  } catch (error) {
    console.error("[SEED_CORE_ERROR]", error);
    process.exit(1);
  }
}

main();
