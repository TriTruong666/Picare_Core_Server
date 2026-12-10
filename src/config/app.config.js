const path = require("path");
const fs = require("fs");

const preferredEnvPath = path.join(
  __dirname,
  "../../",
  process.env.NODE_ENV === "production"
    ? ".env.production"
    : ".env.development",
);
require("dotenv").config({
  path: fs.existsSync(preferredEnvPath)
    ? preferredEnvPath
    : path.join(__dirname, "../../", ".env"),
});

const ALLOWED_CLIENT_URL_1 =
  process.env.ALLOWED_CLIENT_URL_1 || "http://localhost:1234";

const ALLOWED_CLIENT_URL_2 =
  process.env.ALLOWED_CLIENT_URL_2 || "http://localhost:2345";

const ALLOWED_CLIENT_URL_3 =
  process.env.ALLOWED_CLIENT_URL_3 || "http://localhost:2345";

const ALLOWED_CLIENT_URL_4 =
  process.env.ALLOWED_CLIENT_URL_4 || "http://localhost:2345";

const ALLOWED_CLIENT_URL_5 =
  process.env.ALLOWED_CLIENT_URL_5 || "http://localhost:2345";

const ALLOWED_CLIENT_URL_6 =
  process.env.ALLOWED_CLIENT_URL_6 || "http://localhost:2345";

const ALLOWED_CLIENT_URL_7 =
  process.env.ALLOWED_CLIENT_URL_7 || "http://localhost:2345";

const parseTrustProxy = (value) => {
  if (value === undefined || value === null || value === "") return false;
  if (String(value).toLowerCase() === "true") return true;
  if (String(value).toLowerCase() === "false") return false;

  const hopCount = Number(value);
  return Number.isInteger(hopCount) && hopCount >= 0 ? hopCount : value;
};

const parseBoolean = (value, defaultValue = false) => {
  if (value === undefined || value === null || value === "") {
    return defaultValue;
  }

  return String(value).toLowerCase() === "true";
};

const appConfig = {
  app: {
    name: "Picare Core Hub",
    version: "1.0.0",
    env: process.env.NODE_ENV || "development",
    port: parseInt(process.env.SERVER_PORT, 10) || 1905,
    grpc_port: parseInt(process.env.GRPC_PORT, 10) || 50051,
    isProduction: process.env.NODE_ENV === "production",
  },

  client: {
    baseUrl:
      process.env.NODE_ENV === "production"
        ? "https://hub.picare.vn"
        : "http://localhost:5173",
  },

  server: {
    baseUrl:
      process.env.SERVER_BASE_URL ||
      (process.env.NODE_ENV === "production"
        ? "https://core.picare.vn"
        : "http://localhost:1905"),
    trustProxy: parseTrustProxy(process.env.TRUST_PROXY),
  },

  auth: {
    loginRateLimit: {
      enabled: parseBoolean(process.env.AUTH_LOGIN_RATE_LIMIT_ENABLED, true),
      windowSeconds:
        parseInt(process.env.AUTH_LOGIN_RATE_LIMIT_WINDOW_SECONDS, 10) ||
        15 * 60,
      maxAttemptsPerIp:
        parseInt(process.env.AUTH_LOGIN_RATE_LIMIT_MAX_PER_IP, 10) || 300,
      maxAttemptsPerAccount:
        parseInt(process.env.AUTH_LOGIN_RATE_LIMIT_MAX_PER_ACCOUNT, 10) || 10,
    },
    loginVerification: {
      enabled: parseBoolean(process.env.AUTH_LOGIN_VERIFICATION_ENABLED, true),
      ttlSeconds:
        parseInt(process.env.AUTH_LOGIN_OTP_TTL_SECONDS, 10) || 5 * 60,
      maxAttempts: parseInt(process.env.AUTH_LOGIN_OTP_MAX_ATTEMPTS, 10) || 5,
      resendCooldownSeconds:
        parseInt(process.env.AUTH_LOGIN_OTP_RESEND_COOLDOWN_SECONDS, 10) || 60,
      maxResends: parseInt(process.env.AUTH_LOGIN_OTP_MAX_RESENDS, 10) || 3,
      otpSecret: process.env.AUTH_OTP_SECRET || process.env.JWT_SECRET || "",
      trustedIpTtlDays:
        parseInt(process.env.AUTH_TRUSTED_IP_TTL_DAYS, 10) || 30,
      maxTrustedIps:
        parseInt(process.env.AUTH_TRUSTED_IP_MAX_RECORDS, 10) || 10,
    },
    twoFactor: {
      issuer: process.env.AUTH_2FA_ISSUER || "Picare Office",
      encryptionKey:
        process.env.TWO_FACTOR_ENCRYPTION_KEY ||
        process.env.AUTH_OTP_SECRET ||
        process.env.JWT_SECRET ||
        "",
      pendingSetupTtlSeconds:
        parseInt(process.env.AUTH_2FA_PENDING_TTL_SECONDS, 10) || 15 * 60,
      challengeTtlSeconds:
        parseInt(process.env.AUTH_2FA_CHALLENGE_TTL_SECONDS, 10) || 5 * 60,
      maxFailedAttempts:
        parseInt(process.env.AUTH_2FA_MAX_FAILED_ATTEMPTS, 10) || 5,
      lockoutMinutes:
        parseInt(process.env.AUTH_2FA_LOCKOUT_MINUTES, 10) || 15,
      backupCodeCount:
        parseInt(process.env.AUTH_2FA_BACKUP_CODE_COUNT, 10) || 8,
    },
  },

  db: {
    host: process.env.DB_HOST || "localhost",
    port: parseInt(process.env.DB_PORT, 10) || 5432,
    name: process.env.DB_NAME,
    user: process.env.DB_USER,
    password: process.env.DB_PASSWORD,
    reset: parseBoolean(process.env.DB_RESET),
    force_reset: parseBoolean(process.env.DB_FORCE_RESET),
    protectedTables: [
      "users",
      "roles",
      "permissions",
      "role_permissions",
      "hub_clients",
      "s3_folders",
      "s3_assets",
      "app_configs",
      "contract",
      "contract_detail",
      "contract_document",
      "contract_signature",
      "product_qr",
      "license_software",
      "license_tickets",
      "licenses",
      "catalogue",
      "catalogue_detail",
      "conversations",
      "conversation_members",
      "messages",
      "message_attachments",
      "pinned_messages",
      "message_reactions",
    ],
  },

  redis: {
    host: process.env.REDIS_HOST || "localhost",
    port: parseInt(process.env.REDIS_PORT, 10) || 6379,
    password: process.env.REDIS_PASSWORD || null,
  },

  redis_event_bus: {
    host:
      process.env.REDIS_EVENT_BUS_HOST || process.env.REDIS_HOST || "localhost",
    port:
      parseInt(process.env.REDIS_EVENT_BUS_PORT, 10) ||
      parseInt(process.env.REDIS_PORT, 10) ||
      6379,
    password:
      process.env.REDIS_EVENT_BUS_PASSWORD ||
      process.env.REDIS_PASSWORD ||
      null,
  },

  logging: {
    level: process.env.LOG_LEVEL || "info",
  },

  cors: [
    ALLOWED_CLIENT_URL_1,
    ALLOWED_CLIENT_URL_2,
    ALLOWED_CLIENT_URL_3,
    ALLOWED_CLIENT_URL_4,
    ALLOWED_CLIENT_URL_5,
    ALLOWED_CLIENT_URL_6,
    ALLOWED_CLIENT_URL_7,
  ],

  jwt: {
    secret: process.env.JWT_SECRET || null,
    expiresIn: process.env.JWT_EXPIRES_IN || "1d",
  },

  s3: {
    accessKeyId: process.env.AWS_ACCESS_KEY_ID || "",
    secretAccessKey: process.env.AWS_SECRET_ACCESS_KEY || "",
    region: process.env.AWS_REGION || "",
    bucketName: process.env.AWS_S3_BUCKET_NAME || "",
  },

  grpc: {
    storageAuthEnabled:
      String(process.env.GRPC_STORAGE_AUTH_ENABLED || "false").toLowerCase() ===
      "true",
    storageServiceToken: process.env.GRPC_STORAGE_SERVICE_TOKEN || "",
    storageAllowedPrefixes: (
      process.env.GRPC_STORAGE_ALLOWED_PREFIXES ||
      "picare-intelligent/,chat-attachments/"
    )
      .split(",")
      .map((prefix) => prefix.trim().replace(/^\/+|\/+$/g, ""))
      .filter(Boolean)
      .map((prefix) => `${prefix}/`),
    chatAuthEnabled:
      String(process.env.GRPC_CHAT_AUTH_ENABLED || "false").toLowerCase() ===
      "true",
    chatServiceToken:
      process.env.GRPC_CHAT_SERVICE_TOKEN ||
      process.env.GRPC_STORAGE_SERVICE_TOKEN ||
      "",
  },

  chat: {
    encryption: {
      enabled: parseBoolean(process.env.CHAT_ENCRYPTION_ENABLED, true),
      currentKeyVersion:
        parseInt(process.env.CHAT_MASTER_KEK_VERSION, 10) || 1,
      masterKek:
        process.env.CHAT_MASTER_KEK ||
        process.env.CHAT_MASTER_KEK_V1 ||
        process.env.JWT_SECRET ||
        "picare-core-default-chat-master-kek-dev",
      keyring: {
        1:
          process.env.CHAT_MASTER_KEK_V1 ||
          process.env.CHAT_MASTER_KEK ||
          process.env.JWT_SECRET ||
          "picare-core-default-chat-master-kek-dev",
        ...(process.env.CHAT_MASTER_KEK_V2
          ? { 2: process.env.CHAT_MASTER_KEK_V2 }
          : {}),
      },
      dekCacheTtlMs:
        parseInt(process.env.CHAT_DEK_CACHE_TTL_MS, 10) || 10 * 60 * 1000,
      dekCacheMaxSize:
        parseInt(process.env.CHAT_DEK_CACHE_MAX_SIZE, 10) || 2000,
    },
    maxPinsPerConversation:
      parseInt(process.env.CHAT_MAX_PINS_PER_CONVERSATION, 10) || 20,
    presignedUrlExpiresIn:
      parseInt(process.env.CHAT_PRESIGNED_URL_EXPIRES_IN, 10) || 3600,
    attachmentFolderPrefix:
      process.env.CHAT_ATTACHMENT_FOLDER_PREFIX || "chat-attachments",
    systemUrls: {
      CORE:
        process.env.CORE_WEB_URL ||
        (process.env.NODE_ENV === "production"
          ? "https://hub.picare.vn"
          : "http://localhost:5173"),
      OFFICE:
        process.env.OFFICE_WEB_URL ||
        (process.env.NODE_ENV === "production"
          ? "https://office.picare.vn"
          : "http://localhost:3001"),
      OMS:
        process.env.OMS_WEB_URL ||
        (process.env.NODE_ENV === "production"
          ? "https://oms.picare.vn"
          : "http://localhost:3002"),
      WMS:
        process.env.WMS_WEB_URL ||
        (process.env.NODE_ENV === "production"
          ? "https://wms.picare.vn"
          : "http://localhost:3003"),
      SFA:
        process.env.SFA_WEB_URL ||
        (process.env.NODE_ENV === "production"
          ? "https://sfa.picare.vn"
          : "http://localhost:3004"),
    },
  },

  call: {
    ringTimeoutMs:
      parseInt(process.env.CALL_RING_TIMEOUT_MS, 10) || 40 * 1000,
    disconnectGraceMs:
      parseInt(process.env.CALL_DISCONNECT_GRACE_MS, 10) || 20 * 1000,
    maxCallDurationSeconds:
      parseInt(process.env.CALL_MAX_DURATION_SECONDS, 10) || 4 * 60 * 60,
    maxGroupParticipants:
      parseInt(process.env.CALL_MAX_GROUP_PARTICIPANTS, 10) || 16,
    livekit: {
      url: String(process.env.LIVEKIT_URL || "").trim(),
      apiKey: String(process.env.LIVEKIT_API_KEY || "").trim(),
      apiSecret: String(process.env.LIVEKIT_API_SECRET || "").trim(),
      tokenTtlSeconds:
        parseInt(process.env.LIVEKIT_TOKEN_TTL_SECONDS, 10) || 2 * 60 * 60,
    },
  },

  push: {
    apns: {
      keyId: String(process.env.APNS_KEY_ID || "").trim(),
      teamId: String(process.env.APNS_TEAM_ID || "").trim(),
      bundleId: String(process.env.APNS_BUNDLE_ID || "vn.picare.office").trim(),
      privateKeyP8: String(process.env.APNS_KEY_P8 || "").trim(),
      privateKeyPath: String(process.env.APNS_KEY_P8_PATH || "").trim(),
      useSandbox: parseBoolean(
        process.env.APNS_USE_SANDBOX,
        process.env.NODE_ENV !== "production",
      ),
    },
    fcm: {
      serviceAccountJson: String(process.env.FCM_SERVICE_ACCOUNT_JSON || "").trim(),
      serviceAccountPath: String(process.env.FCM_SERVICE_ACCOUNT_PATH || "").trim(),
    },
  },

  fptAi: {
    apiKey:
      process.env.FPT_AI_API_KEY || process.env.ID_RECOGNITION_API_KEY || "",
    idRecognitionUrl:
      process.env.FPT_AI_ID_RECOGNITION_URL ||
      "https://api.fpt.ai/vision/idr/vnm/",
  },

  mail: {
    host: process.env.SMTP_HOST || "",
    port: parseInt(process.env.SMTP_PORT, 10) || 587,
    secure: String(process.env.SMTP_SECURE || "false").toLowerCase() === "true",
    pass: process.env.SMTP_PASS || "",
    senders: {
      office: {
        user: process.env.OFFICE_SMTP_USER || "",
        pass: process.env.OFFICE_SMTP_PASS || "",
        from: process.env.OFFICE_MAIL_FROM || "",
        name: process.env.OFFICE_MAIL_FROM_NAME || "Picare Office",
      },
      auth: {
        user:
          process.env.AUTH_SMTP_USER || process.env.ECONTRACT_SMTP_USER || "",
        from:
          process.env.AUTH_MAIL_FROM || process.env.ECONTRACT_MAIL_FROM || "",
        name: process.env.AUTH_MAIL_FROM_NAME || "Picare Client",
      },
      econtract: {
        user: process.env.ECONTRACT_SMTP_USER || "",
        from: process.env.ECONTRACT_MAIL_FROM || "",
        name: process.env.ECONTRACT_MAIL_FROM_NAME || "Picare E-Contract",
      },
      license: {
        user: process.env.LICENSE_SMTP_USER || "",
        from: process.env.LICENSE_MAIL_FROM || "",
        name: process.env.LICENSE_MAIL_FROM_NAME || "Picare License",
      },
      salesforce: {
        user: process.env.SALEFORCE_MAIL_USER || "",
        from: process.env.SALEFORCE_MAIL_FROM || "",
        name: process.env.SALEFORCE_MAIL_FROM_NAME || "Picare Salesforce",
      },
    },
    rejectUnauthorized:
      String(process.env.SMTP_REJECT_UNAUTHORIZED || "true").toLowerCase() ===
      "true",
  },
};

async function loadDynamicConfig() {
  const AppConfigService = require("../services/app_config.service");

  try {
    const record = await AppConfigService.getConfig();
    const cfg = record.appConfig || {};

    if (record.appName) appConfig.app.name = record.appName;
    if (record.appVersion) appConfig.app.version = record.appVersion;

    if (cfg.jwt) {
      appConfig.jwt.secret = cfg.jwt.secret || appConfig.jwt.secret;
      appConfig.jwt.expiresIn = cfg.jwt.expiresIn || appConfig.jwt.expiresIn;
      if (!process.env.AUTH_OTP_SECRET) {
        appConfig.auth.loginVerification.otpSecret =
          appConfig.auth.loginVerification.otpSecret ||
          appConfig.jwt.secret ||
          "";
      }
    }

    console.log("[CONFIG]: Đã load cấu hình động từ DB thành công.");
  } catch (err) {
    console.warn("[CONFIG]: Sử dụng cấu hình từ .env (Fallback).");
  }
}

module.exports = appConfig;
module.exports.loadDynamicConfig = loadDynamicConfig;
