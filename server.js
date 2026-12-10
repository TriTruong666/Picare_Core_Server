const express = require("express");
const http = require("http");
const morgan = require("morgan");
const cors = require("cors");
const cookieParser = require("cookie-parser");
const config = require("./src/config/app.config");
const sequelize = require("./src/config/postgres.config");
const { runDatabaseMigrations } = require("./src/config/database_migration");
require("./src/models");

const redis = require("./src/config/redis.config");
const apiRoutes = require("./src/routes");
const globalErrorHandler = require("./src/middlewares/error.handler");
const seedingUsers = require("./src/seeds/user_seed");
const { seedAppConfig } = require("./src/seeds/app_config_seed");
const { loadDynamicConfig } = require("./src/config/app.config");
const socketService = require("./src/services/socket.service");
const { startGrpcServer } = require("./src/services/grpc_server");
const seedingRBAC = require("./src/seeds/rbac_seed");
const seedingHubClients = require("./src/seeds/hub_client_seed");
const { startJobs, stopJobs } = require("./src/jobs");
const { maxFileUploadBytes } = require("./src/config/upload.config");

const app = express();
const server = http.createServer(app);

if (config.server.trustProxy !== false) {
  app.set("trust proxy", config.server.trustProxy);
}

socketService.init(server);

function normalizeTableName(table) {
  if (!table) return "";
  if (typeof table === "string") return table;
  if (typeof table === "object") {
    return table.tableName || table.table_name || table.name || "";
  }
  return String(table);
}

function getProtectedTableSet(protectedTables = []) {
  return new Set(protectedTables.map((table) => normalizeTableName(table)));
}

function logSyncSql(sql) {
  console.log(`[DB-SYNC] ${sql}`);
}

async function logDatabaseSchema(queryInterface) {
  const tables = await queryInterface.showAllTables();

  for (const table of tables) {
    const tableName = normalizeTableName(table);
    const columns = await queryInterface.describeTable(table);
    const schema = Object.fromEntries(
      Object.entries(columns).map(([columnName, column]) => [
        columnName,
        {
          type: column.type,
          allowNull: column.allowNull,
          primaryKey: column.primaryKey,
          defaultValue: column.defaultValue,
        },
      ]),
    );

    console.log(`[DB-SCHEMA] ${tableName}: ${JSON.stringify(schema)}`);
  }
}

app.use(
  morgan(config.app.env === "production" ? "tiny" : "dev", {
    skip: (req) => req.path === "/health",
  }),
);
app.use(cors({ origin: config.cors, credentials: true }));
const maxJsonBodyLimit = process.env.MAX_JSON_BODY_LIMIT || "20mb";
app.use(express.json({ limit: maxJsonBodyLimit }));
app.use(express.urlencoded({ limit: maxJsonBodyLimit, extended: true }));
app.use(cookieParser());

app.get("/health", async (req, res) => {
  const redisStatus = redis.status === "ready" ? "Connected" : "Disconnected";

  res.status(200).json({
    status: "Running",
    app: config.app.name,
    version: config.app.version,
    env: config.app.env,
    database: "Connected",
    redis: redisStatus,
    uptime: process.uptime(),
  });
});

const swaggerUi = require("swagger-ui-express");
const swaggerSpec = require("./src/config/swagger.config");
const restrictLocalhost = require("./src/middlewares/localhostOnly.middleware");

app.use("/api/v1", apiRoutes);

app.use(
  "/api-docs",
  restrictLocalhost,
  swaggerUi.serve,
  swaggerUi.setup(swaggerSpec),
);

app.use(globalErrorHandler);

const startServer = async () => {
  try {
    await sequelize.authenticate();
    console.log("[DATABASE]: Kết nối Database thành công!");

    // Chạy database migrations an toàn trước khi đồng bộ model
    await runDatabaseMigrations(sequelize);

    const isForceReset = config.db.force_reset;

    const isReset = config.db.reset;

    if (config.app.isProduction && (isForceReset || isReset)) {
      throw new Error(
        "[DATABASE]: DB_RESET và DB_FORCE_RESET bị cấm trong production.",
      );
    }

    const protectedTables = config.db.protectedTables || [];
    const protectedTableSet = getProtectedTableSet(protectedTables);
    const queryInterface = sequelize.getQueryInterface();

    if (isForceReset && !isReset) {
      console.log(
        "[WARNING]: Đây là cảnh báo Force Reset DB, vui lòng kiểm tra kỹ Production.",
      );
      console.log("[DATABASE]: Đang khởi tạo lại database...");
      await sequelize.sync({ force: true, logging: logSyncSql });
      console.log("[DATABASE]: Database đã được khởi tạo lại.");

      try {
        await redis.flushall();
        console.log("[REDIS]: Đã dọn dẹp toàn bộ dữ liệu cache.");
      } catch (redisErr) {
        console.error(
          "[REDIS ERROR]: Lỗi khi flushall dữ liệu:",
          redisErr.message,
        );
      }
    } else if (isReset && !isForceReset) {
      console.log(
        "[DATABASE]: Đang khởi tạo lại database (có bảo vệ các bảng quan trọng)...",
      );

      const allTables = await queryInterface.showAllTables();

      for (const table of allTables) {
        const normalizedTableName = normalizeTableName(table);

        if (!protectedTableSet.has(normalizedTableName)) {
          await queryInterface.dropTable(normalizedTableName, {
            cascade: true,
          });
        }
      }

      await sequelize.sync({ alter: true, logging: logSyncSql });

      console.log(
        `[DATABASE]: Database đã được khởi tạo lại (trừ bảng: ${protectedTables.join(
          ", ",
        )}).`,
      );
    } else {
      console.log("[DATABASE]: Đang kiểm tra và đồng bộ cấu trúc database...");
      await sequelize.sync({ logging: logSyncSql });
      console.log("[DATABASE]: Database đã sẵn sàng");
    }

    // await logDatabaseSchema(queryInterface);
    const isDev = process.env.NODE_ENV === "development";

    if (isDev) {
      await seedingRBAC();
      await seedingUsers();
      await seedingHubClients();
    }
    await seedAppConfig();
    await loadDynamicConfig();

    try {
      const ChatService = require("./src/services/chat.service");
      await ChatService.ensurePicareGroup();
      console.log("[CHAT]: Đã khởi tạo & đồng bộ nhóm chính thức picare_group.");
      await ChatService.ensureInternGroup();
      console.log(
        "[CHAT]: Đã khởi tạo & đồng bộ nhóm chính thức picare_intern_group.",
      );
    } catch (chatErr) {
      console.warn(
        "[CHAT]: Không thể khởi tạo nhóm chính thức picare_group khi start server:",
        chatErr?.message || chatErr,
      );
    }

    startGrpcServer(config.app.grpc_port);
    if (process.env.CORE_STORAGE_WORKERS_EXTERNAL !== "true") {
      startJobs();
    }

    const { port, name, version, env } = config.app;

    server.listen(port, () => {
      console.log(`
  _____  _____   _____            _____  ______ __      __ _   _
 |  __ \\|_   _| / ____|    /\\    |  __ \\|  ____|\\ \\    / /| \\ | |
 | |__) | | |  | |        /  \\   | |__) | |__    \\ \\  / / |  \\| |
 |  ___/  | |  | |       / /\\ \\  |  _  /|  __|    \\ \\/ /  | . \` |
 | |     _| |_ | |____  / ____ \\ | | \\ \\| |____    \\  /   | |\\  |
 |_|    |_____| \\_____|/_/    \\_\\|_|  \\_\\______|    \\/    |_| \\_|
      `);
      console.log(`${name} - (${version}) đang chạy...`);
      console.log(`Môi trường: ${env.toUpperCase()}`);
      console.log(`URL: http://localhost:${port}`);
      console.log("------------------------------------------");
    });
  } catch (error) {
    console.error("Không thể khởi động Server:", error);
    process.exit(1);
  }
};

async function shutdownServer() {
  try {
    require("./src/services/call.service").clearAllTimers();
  } catch {
    // ignore
  }
  try {
    const MailService = require("./src/services/mail.service");
    await Promise.race([
      MailService.flushQueue(),
      new Promise((resolve) => setTimeout(resolve, 4000)),
    ]);
    MailService.resetTransporter();
  } catch {
    // ignore
  }
  await stopJobs();
  process.exit(0);
}

process.on("SIGINT", shutdownServer);
process.on("SIGTERM", shutdownServer);

startServer();
