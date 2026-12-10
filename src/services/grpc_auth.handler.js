const grpc = require("@grpc/grpc-js");
const { timingSafeEqual } = require("node:crypto");
const JWTService = require("./jwt.service");
const { Op } = require("sequelize");
const { User, Role, Permission } = require("../models");
const { UserRoles } = require("../common/enum/role.enum");
const {
  USER_STATUS,
  USER_DEACTIVATION_REASONS,
} = require("../common/enum/user.enum");
const SocketService = require("./socket.service");

const isStrongPassword = (password) => {
  const value = String(password || "");
  return (
    value.length >= 8 &&
    value.length <= 128 &&
    /[a-z]/.test(value) &&
    /[A-Z]/.test(value) &&
    /[0-9]/.test(value) &&
    /[^A-Za-z0-9\s]/.test(value)
  );
};

const verifyInternServiceToken = (call, callback) => {
  const expectedToken = String(
    process.env.GRPC_OFFICE_MAIL_SERVICE_TOKEN ||
      process.env.GRPC_CHAT_SERVICE_TOKEN ||
      process.env.GRPC_STORAGE_SERVICE_TOKEN ||
      "",
  ).trim();
  if (!expectedToken) return true;

  const providedToken = String(
    call.metadata?.get("x-service-token")?.[0] || "",
  );
  const expectedBuf = Buffer.from(expectedToken);
  const providedBuf = Buffer.from(providedToken);
  if (
    expectedBuf.length !== providedBuf.length ||
    !timingSafeEqual(expectedBuf, providedBuf)
  ) {
    callback({
      code: grpc.status.UNAUTHENTICATED,
      details: "Service token không hợp lệ cho thao tác tài khoản Thực tập sinh",
    });
    return false;
  }
  return true;
};

const toHubUser = (user) => ({
  userId: user.userId,
  name: user.name,
  email: user.email,
  phone: user.phone || "",
  role: user.role,
  isOnline: Boolean(user.isOnline),
  note: user.note || "",
});

/**
 * Handler cho các RPC của AuthService
 */
const grpcAuthHandler = {
  /**
   * RPC: VerifyToken
   */
  verifyToken: async (call, callback) => {
    try {
      const { token } = call.request;

      if (!token) {
        return callback(null, { valid: false });
      }

      const decoded = await JWTService.verifyUserSession(token);

      if (!decoded) {
        return callback(null, { valid: false });
      }

      return callback(null, {
        valid: true,
        userId: decoded.userId,
        name: decoded.name,
        role: decoded.role,
      });
    } catch (error) {
      console.error("[gRPC Auth]: Token verification failed:", error.message);
      return callback(null, { valid: false });
    }
  },

  /**
   * RPC: CheckPermission
   */
  checkPermission: async (call, callback) => {
    try {
      const { userId, permission } = call.request;

      if (!userId || !permission) {
        return callback(null, { allowed: false });
      }

      // 1. Tìm user cùng với Role và các Permission liên kết
      // Chúng ta kiểm tra quyền cụ thể HOẶC quyền admin (*)
      const user = await User.findOne({
        where: { userId },
        include: [
          {
            model: Role,
            include: [
              {
                model: Permission,
                where: {
                  name: [permission, "*"], // Tìm một trong hai permission này
                },
                required: false,
              },
            ],
          },
        ],
      });

      if (!user) {
        console.log(`[gRPC Auth]: User ${userId} không tồn tại.`);
        return callback(null, { allowed: false });
      }

      // Kiểm tra logic: Nếu User có Role gắn với Permission hợp lệ
      const hasPermission =
        user.Role && user.Role.Permissions && user.Role.Permissions.length > 0;

      // Fallback cho legacy system: Kiểm tra role string "admin"
      const isLegacyAdmin = user.role === "admin";

      const isAllowed = hasPermission || isLegacyAdmin;

      return callback(null, { allowed: isAllowed });
    } catch (error) {
      console.error("[gRPC Auth]: Lỗi khi kiểm tra quyền:", error.message);
      return callback(error);
    }
  },

  /**
   * RPC: ListUsers
   * Chỉ trả dữ liệu an toàn để service khác tham chiếu userId, không lộ password.
   */
  listUsers: async (call, callback) => {
    try {
      const page = Math.max(Number(call.request.page) || 1, 1);
      const limit = Math.min(
        Math.max(Number(call.request.limit) || 20, 1),
        100,
      );
      const search = String(call.request.search || "").trim();
      const role = String(call.request.role || "").trim();
      const where = {};

      if (role) where.role = role;
      if (search) {
        where[Op.or] = [
          { name: { [Op.iLike]: `%${search}%` } },
          { email: { [Op.iLike]: `%${search}%` } },
          { phone: { [Op.iLike]: `%${search}%` } },
        ];
      }

      const { count, rows } = await User.findAndCountAll({
        where,
        order: [["createdAt", "DESC"]],
        limit,
        offset: (page - 1) * limit,
      });

      return callback(null, {
        users: rows.map(toHubUser),
        totalRecords: count,
        totalPages: Math.ceil(count / limit),
        currentPage: page,
        pageSize: limit,
      });
    } catch (error) {
      return callback(error);
    }
  },

  /** RPC: GetUser */
  getUser: async (call, callback) => {
    try {
      const userId = String(call.request.userId || "").trim();
      if (!userId) return callback(null, { found: false });

      const user = await User.findOne({ where: { userId } });
      return callback(null, {
        found: Boolean(user),
        user: user ? toHubUser(user) : undefined,
      });
    } catch (error) {
      return callback(error);
    }
  },

  /** RPC: GetUsersByIds - batched safe user references for other services. */
  getUsersByIds: async (call, callback) => {
    try {
      const userIds = [
        ...new Set(
          (call.request.userIds || [])
            .map((userId) => String(userId).trim())
            .filter(Boolean),
        ),
      ];
      if (!userIds.length)
        return callback(null, { users: [], missingUserIds: [] });
      const users = await User.findAll({
        where: { userId: { [Op.in]: userIds } },
      });
      const foundUserIds = new Set(users.map((user) => user.userId));
      return callback(null, {
        users: users.map(toHubUser),
        missingUserIds: userIds.filter((userId) => !foundUserIds.has(userId)),
      });
    } catch (error) {
      return callback(error);
    }
  },

  /**
   * RPC: ProvisionInternUser
   * Tạo (hoặc cập nhật lại nếu đang PENDING_SETUP) tài khoản Core cho Thực tập sinh.
   * Tài khoản ở trạng thái PENDING_SETUP sẽ bị chặn đăng nhập cho đến khi hoàn tất Setup qua Encrypted Join Key.
   */
  provisionInternUser: async (call, callback) => {
    try {
      if (!verifyInternServiceToken(call, callback)) return;
      const req = call.request || {};
      const name = String(req.name || "").trim();
      const email = String(req.email || "")
        .trim()
        .toLowerCase();
      const phone = String(req.phone || "").trim() || null;
      const tempPassword = String(req.tempPassword || "");
      const existingUserId = String(req.existingUserId || "").trim() || null;

      if (!name || !email || !/^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$/.test(email)) {
        return callback({
          code: grpc.status.INVALID_ARGUMENT,
          details: "Họ tên và email hợp lệ là bắt buộc",
        });
      }
      if (!isStrongPassword(tempPassword)) {
        return callback({
          code: grpc.status.INVALID_ARGUMENT,
          details:
            "Mật khẩu khởi tạo phải tối thiểu 8 ký tự gồm chữ thường, chữ hoa, số và ký tự đặc biệt",
        });
      }

      const internRole = await Role.findOne({
        where: { name: UserRoles.INTERN },
      });

      const result = await User.sequelize.transaction(async (transaction) => {
        let targetUser = null;
        if (existingUserId) {
          targetUser = await User.findOne({
            where: { userId: existingUserId },
            transaction,
            lock: transaction.LOCK.UPDATE,
          });
          if (targetUser) {
            if (targetUser.role !== UserRoles.INTERN) {
              throw Object.assign(
                new Error("Tài khoản liên kết không thuộc vai trò Thực tập sinh"),
                { grpcCode: grpc.status.FAILED_PRECONDITION },
              );
            }
            if (targetUser.status === USER_STATUS.ACTIVE) {
              throw Object.assign(
                new Error("Thực tập sinh đã kích hoạt tài khoản trước đó"),
                { grpcCode: grpc.status.ALREADY_EXISTS },
              );
            }
          }
        }

        const emailOwner = await User.findOne({
          where: { email },
          transaction,
        });
        if (
          emailOwner &&
          (!targetUser || emailOwner.userId !== targetUser.userId)
        ) {
          throw Object.assign(
            new Error("Email này đã được sử dụng cho một tài khoản khác trong hệ thống"),
            { grpcCode: grpc.status.ALREADY_EXISTS },
          );
        }

        if (phone) {
          const phoneOwner = await User.findOne({
            where: { phone },
            transaction,
          });
          if (
            phoneOwner &&
            (!targetUser || phoneOwner.userId !== targetUser.userId)
          ) {
            throw Object.assign(
              new Error(
                "Số điện thoại này đã được sử dụng cho một tài khoản khác trong hệ thống",
              ),
              { grpcCode: grpc.status.ALREADY_EXISTS },
            );
          }
        }

        if (targetUser) {
          await targetUser.update(
            {
              name,
              email,
              phone,
              password: tempPassword,
              status: USER_STATUS.PENDING_SETUP,
              mustChangePassword: true,
              deactivatedReason: null,
              deactivatedAt: null,
              role: UserRoles.INTERN,
              ...(internRole ? { roleId: internRole.id } : {}),
            },
            { transaction },
          );
          return { user: targetUser, reused: true };
        }

        const created = await User.create(
          {
            name,
            email,
            phone,
            password: tempPassword,
            role: UserRoles.INTERN,
            roleId: internRole ? internRole.id : null,
            status: USER_STATUS.PENDING_SETUP,
            mustChangePassword: true,
          },
          { transaction },
        );
        return { user: created, reused: false };
      });

      return callback(null, {
        success: true,
        userId: result.user.userId,
        email: result.user.email,
        status: result.user.status,
        reused: result.reused,
        message: result.reused
          ? "Đã cập nhật lại tài khoản Thực tập sinh chờ kích hoạt"
          : "Đã khởi tạo tài khoản Thực tập sinh chờ kích hoạt",
      });
    } catch (error) {
      return callback({
        code: error.grpcCode || grpc.status.INTERNAL,
        details:
          error.message || "Không thể khởi tạo tài khoản Thực tập sinh",
      });
    }
  },

  /**
   * RPC: ActivateInternUser
   * Xác thực mật khẩu tạm trong email, bắt buộc đặt mật khẩu mới mạnh hơn và khác mật khẩu cũ,
   * kích hoạt tài khoản ACTIVE và tự động thêm vào nhóm picare_intern_group.
   */
  activateInternUser: async (call, callback) => {
    try {
      if (!verifyInternServiceToken(call, callback)) return;
      const req = call.request || {};
      const userId = String(req.userId || "").trim();
      const tempPassword = String(req.tempPassword || "");
      const newPassword = String(req.newPassword || "");
      const name = String(req.name || "").trim() || null;
      const phone = String(req.phone || "").trim() || null;

      if (!userId || !tempPassword || !newPassword) {
        return callback({
          code: grpc.status.INVALID_ARGUMENT,
          details: "Thiếu thông tin userId, mật khẩu tạm hoặc mật khẩu mới",
        });
      }
      if (!isStrongPassword(newPassword)) {
        return callback({
          code: grpc.status.INVALID_ARGUMENT,
          details:
            "Mật khẩu mới phải dài tối thiểu 8 ký tự, bao gồm chữ thường, chữ in hoa, chữ số và ký tự đặc biệt",
        });
      }
      if (newPassword === tempPassword) {
        return callback({
          code: grpc.status.INVALID_ARGUMENT,
          details: "Mật khẩu mới không được trùng với mật khẩu khởi tạo trong email",
        });
      }

      const activatedUser = await User.sequelize.transaction(
        async (transaction) => {
          const user = await User.findOne({
            where: { userId },
            transaction,
            lock: transaction.LOCK.UPDATE,
          });
          if (!user) {
            throw Object.assign(
              new Error("Không tìm thấy tài khoản Thực tập sinh trên hệ thống"),
              { grpcCode: grpc.status.NOT_FOUND },
            );
          }
          if (user.role !== UserRoles.INTERN) {
            throw Object.assign(
              new Error("Tài khoản này không thuộc vai trò Thực tập sinh"),
              { grpcCode: grpc.status.FAILED_PRECONDITION },
            );
          }
          if (user.status === USER_STATUS.ACTIVE) {
            throw Object.assign(
              new Error("Tài khoản Thực tập sinh đã được kích hoạt trước đó"),
              { grpcCode: grpc.status.ALREADY_EXISTS },
            );
          }
          if (user.status !== USER_STATUS.PENDING_SETUP) {
            throw Object.assign(
              new Error("Tài khoản Thực tập sinh đã bị thu hồi hoặc vô hiệu hoá"),
              { grpcCode: grpc.status.FAILED_PRECONDITION },
            );
          }

          const matchesTemp = await user.comparePassword(tempPassword);
          if (!matchesTemp) {
            throw Object.assign(
              new Error("Mật khẩu khởi tạo trong email không chính xác"),
              { grpcCode: grpc.status.PERMISSION_DENIED },
            );
          }

          if (phone && phone !== user.phone) {
            const phoneOwner = await User.findOne({
              where: { phone },
              transaction,
            });
            if (phoneOwner && phoneOwner.userId !== user.userId) {
              throw Object.assign(
                new Error("Số điện thoại đã được sử dụng cho tài khoản khác"),
                { grpcCode: grpc.status.ALREADY_EXISTS },
              );
            }
          }

          await user.update(
            {
              password: newPassword,
              mustChangePassword: false,
              passwordChangedAt: new Date(),
              status: USER_STATUS.ACTIVE,
              deactivatedReason: null,
              deactivatedAt: null,
              ...(name ? { name } : {}),
              ...(phone ? { phone } : {}),
            },
            { transaction },
          );
          return user;
        },
      );

      // Tự động thêm Thực tập sinh mới kích hoạt vào nhóm picare_intern_group (KHÔNG BAO GIỜ vào picare_group)
      try {
        const ChatService = require("./chat.service");
        if (typeof ChatService.addUserToInternGroup === "function") {
          await ChatService.addUserToInternGroup(activatedUser.userId);
        }
      } catch (chatErr) {
        console.warn(
          "[gRPC Auth.activateInternUser] Không thể thêm vào picare_intern_group:",
          chatErr?.message || chatErr,
        );
      }

      return callback(null, {
        success: true,
        userId: activatedUser.userId,
        email: activatedUser.email,
        status: activatedUser.status,
        message: "Kích hoạt tài khoản Thực tập sinh thành công",
      });
    } catch (error) {
      return callback({
        code: error.grpcCode || grpc.status.INTERNAL,
        details: error.message || "Không thể kích hoạt tài khoản Thực tập sinh",
      });
    }
  },

  /**
   * RPC: DeactivateInternUser
   * Khoá tài khoản Thực tập sinh (do hết hạn thực tập, thu hồi lời mời, hoặc HR kết thúc) và đá phiên socket ngay lập tức.
   */
  deactivateInternUser: async (call, callback) => {
    try {
      if (!verifyInternServiceToken(call, callback)) return;
      const userId = String(call.request?.userId || "").trim();
      const rawReason = String(call.request?.reason || "").trim();
      const reason = Object.values(USER_DEACTIVATION_REASONS).includes(rawReason)
        ? rawReason
        : USER_DEACTIVATION_REASONS.MANUAL_DEACTIVATION;

      if (!userId) {
        return callback({
          code: grpc.status.INVALID_ARGUMENT,
          details: "userId là bắt buộc",
        });
      }

      const user = await User.findOne({ where: { userId } });
      if (!user) {
        return callback({
          code: grpc.status.NOT_FOUND,
          details: "Không tìm thấy tài khoản Thực tập sinh",
        });
      }
      if (user.role !== UserRoles.INTERN) {
        return callback({
          code: grpc.status.FAILED_PRECONDITION,
          details: "Chỉ áp dụng khoá qua RPC này cho tài khoản Thực tập sinh",
        });
      }

      await user.update({
        status: USER_STATUS.INACTIVE,
        deactivatedReason: reason,
        deactivatedAt: new Date(),
      });

      try {
        SocketService.disconnectUser(user.userId, reason.toLowerCase());
      } catch (_err) {
        // ignore if socket server not initialized in test context
      }

      return callback(null, {
        success: true,
        userId: user.userId,
        status: user.status,
        message: "Đã khoá tài khoản Thực tập sinh",
      });
    } catch (error) {
      return callback({
        code: grpc.status.INTERNAL,
        details: error.message || "Không thể khoá tài khoản Thực tập sinh",
      });
    }
  },

  /**
   * RPC: ReactivateInternUser
   * Mở khoá lại tài khoản Thực tập sinh khi HR/Admin gia hạn kỳ thực tập.
   */
  reactivateInternUser: async (call, callback) => {
    try {
      if (!verifyInternServiceToken(call, callback)) return;
      const userId = String(call.request?.userId || "").trim();
      if (!userId) {
        return callback({
          code: grpc.status.INVALID_ARGUMENT,
          details: "userId là bắt buộc",
        });
      }

      const user = await User.findOne({ where: { userId } });
      if (!user) {
        return callback({
          code: grpc.status.NOT_FOUND,
          details: "Không tìm thấy tài khoản Thực tập sinh",
        });
      }
      if (user.role !== UserRoles.INTERN) {
        return callback({
          code: grpc.status.FAILED_PRECONDITION,
          details: "Tài khoản không thuộc vai trò Thực tập sinh",
        });
      }
      if (user.mustChangePassword) {
        return callback({
          code: grpc.status.FAILED_PRECONDITION,
          details:
            "Tài khoản chưa hoàn tất thiết lập lần đầu, vui lòng gửi lại lời mời kích hoạt",
        });
      }

      await user.update({
        status: USER_STATUS.ACTIVE,
        deactivatedReason: null,
        deactivatedAt: null,
      });

      try {
        const ChatService = require("./chat.service");
        if (typeof ChatService.addUserToInternGroup === "function") {
          await ChatService.addUserToInternGroup(user.userId);
        }
      } catch (_err) {
        // non-blocking
      }

      return callback(null, {
        success: true,
        userId: user.userId,
        status: user.status,
        message: "Đã mở khoá tài khoản Thực tập sinh",
      });
    } catch (error) {
      return callback({
        code: grpc.status.INTERNAL,
        details: error.message || "Không thể mở khoá tài khoản Thực tập sinh",
      });
    }
  },

  /**
   * RPC: IssueOnboardingSession
   * Cấp phiên đăng nhập Core chính thức ngay sau khi nhân sự / thực tập sinh hoàn tất thiết lập Pre-Auth.
   * Chỉ gọi nội bộ từ Picare-Office-Server với x-service-token hợp lệ; AuthService.completeLogin
   * vẫn xác minh tài khoản đang ACTIVE và tạo UserSession + audit log đầy đủ.
   */
  issueOnboardingSession: async (call, callback) => {
    try {
      if (!verifyInternServiceToken(call, callback)) return;
      const req = call.request || {};
      const userId = String(req.userId || "").trim();
      if (!userId) {
        return callback({
          code: grpc.status.INVALID_ARGUMENT,
          details: "userId là bắt buộc",
        });
      }

      const AuthService = require("./auth.service");
      const { normalizeIpAddress } = require("../utils/ip.util");
      const ipAddress = normalizeIpAddress(req.ipAddress || "unknown");
      const userAgent = String(req.userAgent || "").trim() || null;
      const device = String(req.device || "Picare Office Mobile").trim();

      const loginResult = await AuthService.completeLogin({
        userId,
        ipAddress,
        trustIp: true,
        device,
        userAgent,
      });

      return callback(null, {
        success: true,
        accessToken: loginResult.token || "",
        sessionId: loginResult.sessionId ? String(loginResult.sessionId) : "",
        message: "Đã cấp phiên đăng nhập sau khi hoàn tất thiết lập",
      });
    } catch (error) {
      return callback({
        code:
          error.statusCode === 403
            ? grpc.status.FAILED_PRECONDITION
            : error.statusCode === 401
              ? grpc.status.NOT_FOUND
              : grpc.status.INTERNAL,
        details: error.message || "Không thể cấp phiên đăng nhập tự động",
      });
    }
  },
};

module.exports = grpcAuthHandler;
