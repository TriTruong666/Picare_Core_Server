const chatSecurity = require("./chat_security.service");
const { Server } = require("socket.io");
const JWTService = require("./jwt.service");
const config = require("../config/app.config");
const { subscribeToUserEvents } = require("./storage_worker_events.service");
const { subscribeToMeetingEvents } = require("./meeting_event_bridge.service");
const ConversationMember = require("../models/chat/conversation_member.model");
const {
  resolveDbConversationId,
  toPublicConversationId,
} = require("../common/chat_constants");

/**
 * SocketService quản lý việc khởi tạo và tương tác với Socket.io
 */
class SocketService {
  constructor() {
    this.io = null;
    this.connectedUsers = new Map(); // userId -> Set of socketIds
    this.mobileForegroundSockets = new Map(); // userId -> Map<socketId, { platform, state }>
    this.membershipVerifier = null;
  }

  /**
   * Cho phép inject hàm kiểm tra thành viên hội thoại (hoặc mặc định dùng ConversationMember)
   * @param {(conversationId: string, userId: string) => Promise<boolean>} fn
   */
  setMembershipVerifier(fn) {
    this.membershipVerifier = fn;
  }

  async verifyConversationMember(conversationId, userId) {
    if (!conversationId || !userId) return false;
    const dbConversationId = resolveDbConversationId(conversationId);
    if (typeof this.membershipVerifier === "function") {
      return Boolean(await this.membershipVerifier(dbConversationId, userId));
    }
    const membership = await ConversationMember.findOne({
      where: { conversationId: dbConversationId, userId, leftAt: null },
      attributes: ["id"],
    });
    if (membership) return true;

    // Allow Admin / System account to join conversation room
    try {
      const User = require("../models/user.model");
      const user = await User.findByPk(userId, { attributes: ["role", "email"] });
      if (user && (user.role === "admin" || user.email === "admin@picare.vn")) {
        return true;
      }
    } catch {
      // ignore
    }

    return false;
  }

  /**
   * Khởi tạo Socket.io với server HTTP
   * @param {Object} httpServer
   */
  init(httpServer) {
    this.io = new Server(httpServer, {
      cors: {
        origin: config.cors,
        methods: ["GET", "POST"],
        credentials: true,
      },
      pingTimeout: 60000,
    });

    // Middleware xác thực JWT
    this.io.use(async (socket, next) => {
      try {
        let token =
          socket.handshake.auth?.token ||
          socket.handshake.headers?.authorization?.split(" ")[1];

        if (!token && socket.handshake.headers?.cookie) {
          const cookieStr = socket.handshake.headers.cookie;
          const match = cookieStr.match(/(?:^|;\s*)token=([^;]+)/);
          if (match) {
            token = decodeURIComponent(match[1]);
          }
        }

        if (!token) {
          return next(new Error("Authentication error: No token provided"));
        }

        const decoded = await JWTService.verifyUserSession(token);
        if (!decoded) {
          return next(new Error("Authentication error: Invalid token"));
        }

        socket.user = decoded; // { userId, name, role, ... }
        return next();
      } catch (_error) {
        return next(new Error("Authentication error: Invalid token"));
      }
    });

    this.io.on("connection", (socket) => {
      this._handleConnection(socket);
    });

    subscribeToUserEvents(this);
    subscribeToMeetingEvents(this);

    console.log("[SOCKET]: Socket.io đã được khởi tạo.");
    return this.io;
  }

  /**
   * Xử lý sự kiện khi có client kết nối
   * @param {Socket} socket
   */
  _handleConnection(socket) {
    const userId = socket.user.userId;
    console.log(`[SOCKET]: Client connected: ${socket.id} (User: ${userId})`);

    const wasOffline = !this.connectedUsers.has(userId);
    if (wasOffline) {
      this.connectedUsers.set(userId, new Set());
    }
    this.connectedUsers.get(userId).add(socket.id);

    // Track mobile foreground presence (`ios` / `android`) so remote push notifications
    // do not duplicate our custom in-app notification UI while the mobile app is active.
    const handshakeAuth = socket.handshake?.auth || {};
    const initialPlatform = String(handshakeAuth.platform || "")
      .toLowerCase()
      .trim();
    const isMobileClient =
      handshakeAuth.clientType === "mobile" ||
      initialPlatform === "ios" ||
      initialPlatform === "android";
    if (isMobileClient && (initialPlatform === "ios" || initialPlatform === "android")) {
      const initialState =
        String(handshakeAuth.appState || "active").toLowerCase() === "background"
          ? "background"
          : "active";
      this._setMobileSocketState(userId, socket.id, initialPlatform, initialState);
    }

    socket.on("app_state", (payload = {}) => {
      const platform = String(payload?.platform || initialPlatform || "")
        .toLowerCase()
        .trim();
      if (platform !== "ios" && platform !== "android") return;
      const nextState =
        String(payload?.state || "").toLowerCase() === "active"
          ? "active"
          : "background";
      this._setMobileSocketState(userId, socket.id, platform, nextState);
    });

    // Join room cá nhân của user
    socket.join(`user:${userId}`);

    // Tự động join tất cả room conversation của user để nhận tin tức thời
    ConversationMember.findAll({
      where: { userId, leftAt: null },
      attributes: ["conversationId"],
    })
      .then((memberships) => {
        for (const m of memberships) {
          if (m.conversationId) {
            socket.join(
              `conversation:${toPublicConversationId(m.conversationId)}`,
            );
          }
        }
      })
      .catch((err) => {
        console.warn("[SOCKET]: Auto join conversations error:", err.message);
      });

    // Notify CallService on connect/reconnect to cancel disconnect grace & push active call snapshot
    try {
      const CallService = require("./call.service");
      CallService.handleUserReconnected(userId, socket).catch(() => {});
    } catch {
      // ignore during isolated tests
    }

    socket.on("disconnect", () => {
      console.log(
        `[SOCKET]: Client disconnected: ${socket.id} (User: ${userId})`,
      );
      const userSockets = this.connectedUsers.get(userId);
      let wentOffline = false;
      if (userSockets) {
        userSockets.delete(socket.id);
        if (userSockets.size === 0) {
          this.connectedUsers.delete(userId);
          wentOffline = true;
        }
      }
      this._removeMobileSocketState(userId, socket.id);
      if (wentOffline) {
        try {
          const CallService = require("./call.service");
          CallService.handleUserDisconnected(userId).catch(() => {});
        } catch {
          // ignore
        }
      }
    });

    // Client join vào room của một conversation (có kiểm tra tư cách thành viên C0)
    socket.on("join_conversation", async (payload = {}, ack) => {
      const { conversationId } = payload || {};
      if (!conversationId) {
        if (typeof ack === "function") {
          ack({ ok: false, error: "conversationId is required" });
        }
        return;
      }

      try {
        const allowed = await this.verifyConversationMember(
          conversationId,
          userId,
        );
        if (!allowed) {
          socket.emit("conversation_join_denied", {
            conversationId,
            reason: "NOT_CONVERSATION_MEMBER",
          });
          if (typeof ack === "function") {
            ack({ ok: false, error: "NOT_CONVERSATION_MEMBER" });
          }
          return;
        }

        const publicConversationId = toPublicConversationId(
          resolveDbConversationId(conversationId),
        );
        socket.join(`conversation:${publicConversationId}`);
        socket.emit("conversation_joined", {
          conversationId: publicConversationId,
        });
        if (typeof ack === "function") {
          ack({ ok: true, conversationId: publicConversationId });
        }
      } catch (err) {
        console.error(
          `[SOCKET]: Error verifying membership for ${conversationId}:`,
          err.message,
        );
        if (typeof ack === "function") {
          ack({ ok: false, error: "INTERNAL_ERROR" });
        }
      }
    });

    // Client rời khỏi room của một conversation
    socket.on("leave_conversation", ({ conversationId } = {}) => {
      if (!conversationId) return;
      const publicConversationId = toPublicConversationId(
        resolveDbConversationId(conversationId),
      );
      socket.leave(`conversation:${publicConversationId}`);
    });

    // Typing indicators (C2 — respects user's `chatPreferences.sendTypingIndicator`)
    socket.on("typing_start", async ({ conversationId } = {}) => {
      if (!conversationId) return;
      const publicConversationId = toPublicConversationId(
        resolveDbConversationId(conversationId),
      );
      if (!socket.rooms.has(`conversation:${publicConversationId}`)) return;
      try {
        const UserSettingsService = require("./user_settings.service");
        const map = await UserSettingsService.getEffectiveSettingsBatch([userId]);
        if (map.get(String(userId))?.chatPreferences?.sendTypingIndicator === false) {
          return;
        }
      } catch {
        // non-blocking
      }
      socket.to(`conversation:${publicConversationId}`).emit("user_typing", {
        conversationId: publicConversationId,
        userId,
        name: socket.user.name || null,
        isTyping: true,
        timestamp: new Date().toISOString(),
      });
    });

    socket.on("typing_stop", ({ conversationId } = {}) => {
      if (!conversationId) return;
      const publicConversationId = toPublicConversationId(
        resolveDbConversationId(conversationId),
      );
      if (!socket.rooms.has(`conversation:${publicConversationId}`)) return;
      socket.to(`conversation:${publicConversationId}`).emit("user_typing", {
        conversationId: publicConversationId,
        userId,
        name: socket.user.name || null,
        isTyping: false,
        timestamp: new Date().toISOString(),
      });
    });

    // Low-latency Call Signaling events over Socket.IO (zero HTTP overhead on hot path)
    socket.on("call:ringing", async ({ callId, deviceId } = {}, ack) => {
      if (!callId) return;
      try {
        const CallService = require("./call.service");
        const result = await CallService.markRinging({
          callId,
          userId,
          deviceId: deviceId || null,
        });
        if (typeof ack === "function") ack({ ok: true, ...result });
      } catch (err) {
        if (typeof ack === "function") ack({ ok: false, error: err.message });
      }
    });

    socket.on(
      "call:media_state",
      async ({ callId, isMuted, isCameraOn, upgradeToVideo } = {}, ack) => {
        if (!callId) return;
        try {
          const CallService = require("./call.service");
          const result = await CallService.updateMediaState({
            callId,
            userId,
            isMuted,
            isCameraOn,
            upgradeToVideo: Boolean(upgradeToVideo),
          });
          if (typeof ack === "function") ack({ ok: true, ...result });
        } catch (err) {
          if (typeof ack === "function") ack({ ok: false, error: err.message });
        }
      },
    );

    socket.on("call:heartbeat", async ({ callId } = {}, ack) => {
      if (!callId) return;
      try {
        const CallService = require("./call.service");
        const result = await CallService.heartbeat({ callId, userId });
        if (typeof ack === "function") ack({ ok: true, ...result });
      } catch (err) {
        if (typeof ack === "function") ack({ ok: false, error: err.message });
      }
    });

    socket.on("error", (err) => {
      console.error(`[SOCKET ERROR] Socket ${socket.id}:`, err);
    });
  }

  /**
   * Kiểm tra một user có đang kết nối Socket hay không
   * @param {string} userId
   */
  isUserOnline(userId) {
    const sockets = this.connectedUsers.get(userId);
    return Boolean(sockets && sockets.size > 0);
  }

  /**
   * Gửi event cho tất cả client
   * @param {string} event
   * @param {any} data
   */
  emitToAll(event, data) {
    data = chatSecurity.event(data);
    if (this.io) {
      this.io.emit(event, data);
    }
  }

  /**
   * Gửi event cho một user cụ thể (tất cả các socket của user đó)
   * @param {string} userId
   * @param {string} event
   * @param {any} data
   */
  emitToUser(userId, event, data) {
    data = chatSecurity.event(data);
    if (this.io) {
      this.io.to(`user:${userId}`).emit(event, data);
    }
  }

  /**
   * Gửi event tới nhiều user cùng lúc
   * @param {string[]} userIds
   * @param {string} event
   * @param {any} data
   */
  emitToUsers(userIds, event, data) {
    data = chatSecurity.event(data);
    if (!this.io || !Array.isArray(userIds) || userIds.length === 0) return;
    const rooms = [...new Set(userIds.filter(Boolean))].map(
      (uid) => `user:${uid}`,
    );
    if (rooms.length > 0) {
      this.io.to(rooms).emit(event, data);
    }
  }

  /**
   * Gửi event tới một room
   * @param {string} room
   * @param {string} event
   * @param {any} data
   */
  emitToRoom(room, event, data) {
    data = chatSecurity.event(data);
    if (this.io) {
      this.io.to(room).emit(event, data);
    }
  }

  /**
   * Gửi event đồng thời tới room conversation và room cá nhân của các thành viên
   * (Socket.IO tự khử trùng lặp nếu 1 socket nằm trong cả 2 room, đảm bảo user đang mở tab khác vẫn nhận real-time)
   * @param {string} conversationId
   * @param {string[]} userIds
   * @param {string} event
   * @param {any} data
   */
  emitToConversationAndUsers(conversationId, userIds = [], event, data) {
    data = chatSecurity.event(data);
    if (!this.io) return;
    const rooms = [];
    if (conversationId) {
      rooms.push(
        `conversation:${toPublicConversationId(resolveDbConversationId(conversationId))}`,
      );
    }
    if (Array.isArray(userIds)) {
      for (const uid of userIds) {
        if (uid) rooms.push(`user:${uid}`);
      }
    }
    const uniqueRooms = [...new Set(rooms)];
    if (uniqueRooms.length > 0) {
      this.io.to(uniqueRooms).emit(event, data);
    }
  }

  /**
   * Cho các socket đang online của danh sách user tham gia vào room conversation mới
   * @param {string[]} userIds
   * @param {string} conversationId
   */
  addUsersToConversationRoom(userIds = [], conversationId) {
    if (!this.io || !conversationId || !Array.isArray(userIds)) return;
    const publicConversationId = toPublicConversationId(
      resolveDbConversationId(conversationId),
    );
    const uniqueIds = [...new Set(userIds.filter(Boolean))];
    for (const uid of uniqueIds) {
      this.io
        .in(`user:${uid}`)
        .socketsJoin(`conversation:${publicConversationId}`);
    }
  }

  /**
   * Đưa các socket đang online của danh sách user rời khỏi room conversation (khi rời nhóm hoặc bị kick)
   * @param {string[]} userIds
   * @param {string} conversationId
   */
  removeUsersFromConversationRoom(userIds = [], conversationId) {
    if (!this.io || !conversationId || !Array.isArray(userIds)) return;
    const publicConversationId = toPublicConversationId(
      resolveDbConversationId(conversationId),
    );
    const uniqueIds = [...new Set(userIds.filter(Boolean))];
    for (const uid of uniqueIds) {
      this.io
        .in(`user:${uid}`)
        .socketsLeave(`conversation:${publicConversationId}`);
    }
  }

  /**
   * Immediately close every active socket for a user after their session is revoked.
   */
  disconnectUser(userId, reason = "session_revoked") {
    if (!this.io || !userId) return 0;

    const socketIds = [...(this.connectedUsers.get(userId) || [])];
    for (const socketId of socketIds) {
      const socket = this.io.sockets.sockets.get(socketId);
      if (!socket) continue;
      socket.emit("session_revoked", { reason });
      socket.disconnect(true);
    }

    return socketIds.length;
  }

  /**
   * Immediately close only sockets belonging to a specific revoked device session (`sid`).
   */
  disconnectSession(userId, sessionId, reason = "session_revoked") {
    if (!this.io || !userId || !sessionId) return 0;

    const targetSid = String(sessionId);
    const socketIds = [...(this.connectedUsers.get(userId) || [])];
    let closedCount = 0;

    for (const socketId of socketIds) {
      const socket = this.io.sockets.sockets.get(socketId);
      if (!socket) continue;
      if (String(socket.user?.sid || "") !== targetSid) continue;
      socket.emit("session_revoked", { reason, sessionId: targetSid });
      socket.disconnect(true);
      closedCount += 1;
    }

    return closedCount;
  }

  _setMobileSocketState(userId, socketId, platform, state) {
    if (!userId || !socketId) return;
    let map = this.mobileForegroundSockets.get(userId);
    if (!map) {
      map = new Map();
      this.mobileForegroundSockets.set(userId, map);
    }
    map.set(socketId, { platform, state });
  }

  _removeMobileSocketState(userId, socketId) {
    const map = this.mobileForegroundSockets.get(userId);
    if (!map) return;
    map.delete(socketId);
    if (map.size === 0) {
      this.mobileForegroundSockets.delete(userId);
    }
  }

  /**
   * Returns the set of mobile platforms (`"ios"` | `"android"`) where `userId` currently
   * has an actively connected foreground app session receiving real-time Socket.IO events.
   * @param {string} userId
   * @returns {Set<string>}
   */
  getForegroundMobilePlatforms(userId) {
    const result = new Set();
    if (!userId) return result;
    const map = this.mobileForegroundSockets.get(userId);
    if (!map) return result;
    for (const entry of map.values()) {
      if (entry && entry.state === "active" && entry.platform) {
        result.add(entry.platform);
      }
    }
    return result;
  }

  /**
   * Lấy instance của io
   */
  getIO() {
    return this.io;
  }
}

// Export singleton instance
const socketService = new SocketService();
module.exports = socketService;
module.exports.SocketService = SocketService;
