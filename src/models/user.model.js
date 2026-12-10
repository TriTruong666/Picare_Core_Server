const { DataTypes } = require("sequelize");
const sequelize = require("../config/postgres.config");
const { UserRoles } = require("../common/enum/role.enum");
const { USER_STATUS, USER_STATUS_VALUES } = require("../common/enum/user.enum");
const bcrypt = require("bcrypt");

const User = sequelize.define(
  "User",
  {
    id: {
      type: DataTypes.INTEGER,
      primaryKey: true,
      autoIncrement: true,
    },
    userId: {
      type: DataTypes.UUID,
      defaultValue: DataTypes.UUIDV4,
      allowNull: false,
      field: "user_id",
    },
    name: {
      type: DataTypes.STRING,
      allowNull: false,
    },
    email: {
      type: DataTypes.STRING,
      allowNull: false,
    },
    password: {
      type: DataTypes.STRING,
      allowNull: false,
    },
    phone: {
      type: DataTypes.STRING,
      allowNull: true,
    },
    isOnline: {
      type: DataTypes.BOOLEAN,
      defaultValue: false,
    },
    status: {
      type: DataTypes.STRING(20),
      allowNull: false,
      defaultValue: USER_STATUS.ACTIVE,
      validate: {
        isIn: [USER_STATUS_VALUES],
      },
      field: "status",
    },
    mustChangePassword: {
      type: DataTypes.BOOLEAN,
      allowNull: false,
      defaultValue: false,
      field: "must_change_password",
      comment: "Bắt buộc đặt lại mật khẩu (áp dụng cho tài khoản Thực tập sinh mới cấp)",
    },
    passwordChangedAt: {
      type: DataTypes.DATE,
      allowNull: true,
      field: "password_changed_at",
    },
    deactivatedReason: {
      type: DataTypes.STRING(64),
      allowNull: true,
      field: "deactivated_reason",
      comment: "Lý do khoá tài khoản: INTERNSHIP_EXPIRED, MANUAL_DEACTIVATION, INVITATION_REVOKED, POLICY_VIOLATION",
    },
    deactivatedAt: {
      type: DataTypes.DATE,
      allowNull: true,
      field: "deactivated_at",
    },
    loginAt: {
      type: DataTypes.DATE,
      allowNull: true,
      field: "login_at",
    },
    logoutAt: {
      type: DataTypes.DATE,
      allowNull: true,
      field: "logout_at",
    },
    loginIp: {
      type: DataTypes.STRING(100),
      allowNull: true,
      field: "login_ip",
    },
    trustedIps: {
      type: DataTypes.ARRAY(DataTypes.STRING),
      defaultValue: [],
      allowNull: false,
      field: "trusted_ips",
    },
    trustedIpRecords: {
      type: DataTypes.JSONB,
      defaultValue: [],
      allowNull: false,
      field: "trusted_ip_records",
    },
    bypassIpVerification: {
      type: DataTypes.BOOLEAN,
      defaultValue: false,
      allowNull: false,
      field: "bypass_ip_verification",
    },
    sessionVersion: {
      type: DataTypes.INTEGER,
      defaultValue: 0,
      allowNull: false,
      field: "session_version",
    },
    role: {
      type: DataTypes.STRING,
      allowNull: false,
      defaultValue: UserRoles.DEFAULT,
    },
    note: {
      type: DataTypes.TEXT,
    },
    roleId: {
      type: DataTypes.INTEGER,
      field: "role_id",
      references: {
        model: "roles",
        key: "id",
      },
      allowNull: true,
    },
  },
  {
    tableName: "users",
    timestamps: true,
    indexes: [
      { name: "users_user_id_key", unique: true, fields: ["user_id"] },
      { name: "users_email_key", unique: true, fields: ["email"] },
      { name: "users_phone_key", unique: true, fields: ["phone"] },
      { name: "idx_users_role_status", fields: ["role", "status"] },
    ],
    hooks: {
      beforeCreate: async (user) => {
        if (user.password) {
          const salt = await bcrypt.genSalt(12);
          user.password = await bcrypt.hash(user.password, salt);
        }
      },

      afterCreate: (user) => {
        if (user?.userId && (!user.status || user.status === USER_STATUS.ACTIVE)) {
          const normalizedRole = String(user.role || "")
            .trim()
            .toLowerCase();
          setImmediate(() => {
            try {
              const ChatService = require("../services/chat.service");
              if (normalizedRole === UserRoles.INTERN) {
                // Thực tập sinh TUYỆT ĐỐI KHÔNG tự động vào picare_group nội bộ;
                // chỉ tự động tham gia nhóm picare_intern_group khi trạng thái ACTIVE.
                if (typeof ChatService.addUserToInternGroup === "function") {
                  ChatService.addUserToInternGroup(user.userId).catch((err) => {
                    console.warn(
                      `[User.afterCreate] Could not auto-add intern ${user.userId} to picare_intern_group:`,
                      err?.message || err,
                    );
                  });
                }
                return;
              }

              ChatService.addUserToPicareGroup(user.userId).catch((err) => {
                console.warn(
                  `[User.afterCreate] Could not auto-add user ${user.userId} to picare_group:`,
                  err?.message || err,
                );
              });

              if (
                (normalizedRole === UserRoles.ADMIN ||
                  normalizedRole === UserRoles.HR) &&
                typeof ChatService.addUserToInternGroup === "function"
              ) {
                ChatService.addUserToInternGroup(user.userId).catch((err) => {
                  console.warn(
                    `[User.afterCreate] Could not auto-add ${normalizedRole} ${user.userId} to picare_intern_group:`,
                    err?.message || err,
                  );
                });
              }
            } catch (err) {
              console.warn(
                `[User.afterCreate] Could not load ChatService for group auto-join:`,
                err?.message || err,
              );
            }
          });
        }
      },

      beforeUpdate: async (user) => {
        if (user.changed("password")) {
          const salt = await bcrypt.genSalt(12);
          user.password = await bcrypt.hash(user.password, salt);
          if (!user.changed("passwordChangedAt")) {
            user.passwordChangedAt = new Date();
          }
        }

        if (user.changed("status")) {
          if (user.status === USER_STATUS.INACTIVE && !user.deactivatedAt) {
            user.deactivatedAt = new Date();
          } else if (user.status === USER_STATUS.ACTIVE) {
            user.deactivatedAt = null;
            user.deactivatedReason = null;
          }
        }

        const invalidatesSessions = [
          "password",
          "status",
          "role",
          "roleId",
          "email",
          "bypassIpVerification",
        ].some((field) => user.changed(field));

        if (invalidatesSessions && !user.changed("sessionVersion")) {
          user.sessionVersion = Number(user.sessionVersion || 0) + 1;
        }
      },

      afterUpdate: (user) => {
        if (!user?.userId) return;
        try {
          const JWTService = require("../services/jwt.service");
          void JWTService.invalidateUserCache(user.userId);
        } catch {
          // Ignore cache invalidation error
        }
      },

      afterDestroy: (user) => {
        if (!user?.userId) return;
        try {
          const JWTService = require("../services/jwt.service");
          void JWTService.invalidateUserCache(user.userId);
        } catch {
          // Ignore cache invalidation error
        }
      },

      afterBulkUpdate: (options) => {
        const rawUserId = options?.where?.userId;
        if (!rawUserId) return;
        try {
          const JWTService = require("../services/jwt.service");
          if (typeof rawUserId === "string") {
            void JWTService.invalidateUserCache(rawUserId);
          } else if (Array.isArray(rawUserId)) {
            for (const uid of rawUserId) {
              void JWTService.invalidateUserCache(uid);
            }
          }
        } catch {
          // Ignore cache invalidation error
        }
      },
    },
  },
);

User.prototype.comparePassword = async function (candidatePassword) {
  return await bcrypt.compare(candidatePassword, this.password);
};

User.associate = (models) => {
  if (models.Role) {
    User.belongsTo(models.Role, { foreignKey: "role_id" });
  }
  if (models.UserSettings) {
    User.hasOne(models.UserSettings, {
      foreignKey: "userId",
      sourceKey: "userId",
      as: "settings",
    });
  }
  if (models.UserTwoFactor) {
    User.hasOne(models.UserTwoFactor, {
      foreignKey: "userId",
      sourceKey: "userId",
      as: "twoFactor",
    });
  }
  if (models.UserSession) {
    User.hasMany(models.UserSession, {
      foreignKey: "userId",
      sourceKey: "userId",
      as: "sessions",
    });
  }
};

module.exports = User;
