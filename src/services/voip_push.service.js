"use strict";

const fs = require("fs");
const http2 = require("http2");
const jwt = require("jsonwebtoken");
const appConfig = require("../config/app.config");

const APNS_PROD_HOST = "https://api.push.apple.com";
const APNS_SANDBOX_HOST = "https://api.sandbox.push.apple.com";
const GOOGLE_OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token";
const FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging";

const APNS_JWT_TTL_MS = 45 * 60 * 1000; // Apple allows up to 60 minutes; refresh at 45m
const APNS_INVALID_REASONS = new Set([
  "BadDeviceToken",
  "Unregistered",
  "DeviceTokenNotForTopic",
]);

let cachedApnsJwt = { token: null, keyFingerprint: "", expiresAtMs: 0 };
let cachedFcmAccess = { token: null, projectId: "", expiresAtMs: 0 };

function loadPemKey(rawValue, filePath) {
  let content = String(rawValue || "").trim();
  if (!content && filePath && fs.existsSync(filePath)) {
    content = fs.readFileSync(filePath, "utf8").trim();
  }
  if (!content) return null;

  // Support single-line env vars with literal "\n"
  if (content.includes("\\n")) {
    content = content.replace(/\\n/g, "\n");
  }
  // Support base64-encoded PEM
  if (!content.includes("-----BEGIN")) {
    try {
      const decoded = Buffer.from(content, "base64").toString("utf8").trim();
      if (decoded.includes("-----BEGIN")) {
        content = decoded;
      }
    } catch {
      // keep raw
    }
  }
  return content.includes("-----BEGIN") ? content : null;
}

function loadFcmServiceAccount(rawJson, filePath) {
  let text = String(rawJson || "").trim();
  if (!text && filePath && fs.existsSync(filePath)) {
    text = fs.readFileSync(filePath, "utf8").trim();
  }
  if (!text) return null;

  try {
    const parsed = text.startsWith("{")
      ? JSON.parse(text)
      : JSON.parse(Buffer.from(text, "base64").toString("utf8"));
    if (!parsed?.project_id || !parsed?.client_email || !parsed?.private_key) {
      return null;
    }
    return {
      projectId: String(parsed.project_id),
      clientEmail: String(parsed.client_email),
      privateKey: String(parsed.private_key).replace(/\\n/g, "\n"),
    };
  } catch {
    return null;
  }
}

class VoipPushService {
  static getApnsConfig() {
    const cfg = appConfig.push?.apns || {};
    const keyId = String(process.env.APNS_KEY_ID || cfg.keyId || "").trim();
    const teamId = String(process.env.APNS_TEAM_ID || cfg.teamId || "").trim();
    const bundleId = String(
      process.env.APNS_BUNDLE_ID || cfg.bundleId || "vn.picare.office",
    ).trim();
    const privateKey = loadPemKey(
      process.env.APNS_KEY_P8 || cfg.privateKeyP8,
      process.env.APNS_KEY_P8_PATH || cfg.privateKeyPath,
    );
    const useSandbox =
      process.env.APNS_USE_SANDBOX !== undefined
        ? String(process.env.APNS_USE_SANDBOX).toLowerCase() === "true"
        : Boolean(cfg.useSandbox);

    return {
      configured: Boolean(keyId && teamId && privateKey),
      keyId,
      teamId,
      bundleId,
      privateKey,
      useSandbox,
      host: useSandbox ? APNS_SANDBOX_HOST : APNS_PROD_HOST,
    };
  }

  static getFcmConfig() {
    const cfg = appConfig.push?.fcm || {};
    const sa = loadFcmServiceAccount(
      process.env.FCM_SERVICE_ACCOUNT_JSON || cfg.serviceAccountJson,
      process.env.FCM_SERVICE_ACCOUNT_PATH || cfg.serviceAccountPath,
    );
    return {
      configured: Boolean(sa),
      serviceAccount: sa,
    };
  }

  /**
   * Builds (and caches) an Apple ES256 provider JWT for APNs HTTP/2 authentication.
   */
  static createApnsProviderJwt(apnsCfg = this.getApnsConfig()) {
    if (!apnsCfg.configured) {
      throw new Error("APNs VoIP credentials are not configured");
    }
    const nowMs = Date.now();
    const fingerprint = `${apnsCfg.teamId}:${apnsCfg.keyId}`;
    if (
      cachedApnsJwt.token &&
      cachedApnsJwt.keyFingerprint === fingerprint &&
      cachedApnsJwt.expiresAtMs > nowMs
    ) {
      return cachedApnsJwt.token;
    }

    const token = jwt.sign(
      { iss: apnsCfg.teamId, iat: Math.floor(nowMs / 1000) },
      apnsCfg.privateKey,
      {
        algorithm: "ES256",
        header: { alg: "ES256", kid: apnsCfg.keyId },
        noTimestamp: true,
      },
    );

    cachedApnsJwt = {
      token,
      keyFingerprint: fingerprint,
      expiresAtMs: nowMs + APNS_JWT_TTL_MS,
    };
    return token;
  }

  /**
   * Builds the exact APNs VoIP payload consumed by `modules/picare-callkit/ios/PicareCallKitRegistry.swift`.
   */
  static buildApnsVoipPayload(callInfo) {
    const mediaType = callInfo.mediaType === "video" ? "video" : "audio";
    return {
      call: {
        callId: String(callInfo.callId || ""),
        conversationId: String(callInfo.conversationId || ""),
        callerId: String(callInfo.callerId || ""),
        callerName: String(callInfo.callerName || "Đồng nghiệp Picare"),
        callerHandle: String(callInfo.callerName || "Picare Office"),
        callerAvatarUrl: callInfo.callerAvatarUrl || null,
        mediaType,
        hasVideo: mediaType === "video",
        scope: callInfo.scope === "group" ? "group" : "private",
      },
    };
  }

  /**
   * Sends a batch of iOS PushKit VoIP pushes over a single multiplexed APNs HTTP/2 connection.
   * Honors `apns-push-type: voip`, `apns-topic: <bundleId>.voip`, `apns-priority: 10`, and 35s TTL.
   */
  static async sendApnsVoipBatch(tokenRows = [], callInfo = {}, options = {}) {
    if (!Array.isArray(tokenRows) || tokenRows.length === 0) {
      return { sent: 0, skipped: 0, invalidTokenIds: [] };
    }

    const apnsCfg = this.getApnsConfig();
    if (!apnsCfg.configured) {
      console.log(
        `[VOIP_PUSH]: Skipping ${tokenRows.length} iOS apns_voip token(s) — APNS_KEY_ID/APNS_TEAM_ID/APNS_KEY_P8 not configured yet.`,
      );
      return { sent: 0, skipped: tokenRows.length, invalidTokenIds: [] };
    }

    const providerJwt = this.createApnsProviderJwt(apnsCfg);
    const bodyString = JSON.stringify(this.buildApnsVoipPayload(callInfo));
    const expirationSec = Math.floor(Date.now() / 1000) + (options.ttlSeconds || 35);
    const connectFn = options.connectFn || http2.connect;

    const client = connectFn(apnsCfg.host);
    client.on("error", () => {});

    let sent = 0;
    const invalidTokenIds = [];

    try {
      await Promise.all(
        tokenRows.map(
          (row) =>
            new Promise((resolve) => {
              const topicBundle = String(
                row.appBundleId || apnsCfg.bundleId || "vn.picare.office",
              ).trim();
              const req = client.request({
                ":method": "POST",
                ":path": `/3/device/${encodeURIComponent(String(row.token || "").trim())}`,
                authorization: `bearer ${providerJwt}`,
                "apns-topic": topicBundle.endsWith(".voip")
                  ? topicBundle
                  : `${topicBundle}.voip`,
                "apns-push-type": "voip",
                "apns-priority": "10",
                "apns-expiration": String(expirationSec),
                "content-type": "application/json",
              });

              let statusCode = 0;
              let responseText = "";
              req.setTimeout(5000, () => {
                try {
                  req.close();
                } catch {}
                resolve();
              });
              req.on("response", (headers) => {
                statusCode = Number(headers?.[":status"] || 0);
              });
              req.setEncoding("utf8");
              req.on("data", (chunk) => {
                responseText += chunk;
              });
              req.on("end", () => {
                if (statusCode >= 200 && statusCode < 300) {
                  sent += 1;
                } else {
                  let reason = "";
                  try {
                    reason = JSON.parse(responseText || "{}").reason || "";
                  } catch {}
                  if (
                    statusCode === 410 ||
                    APNS_INVALID_REASONS.has(reason)
                  ) {
                    if (row.id) invalidTokenIds.push(row.id);
                  } else {
                    console.warn(
                      `[VOIP_PUSH]: APNs HTTP ${statusCode} (${reason || responseText || "unknown"})`,
                    );
                  }
                }
                resolve();
              });
              req.on("error", (err) => {
                console.warn("[VOIP_PUSH]: APNs request error:", err?.message || err);
                resolve();
              });
              req.end(bodyString);
            }),
        ),
      );
    } finally {
      try {
        client.close();
      } catch {}
    }

    return { sent, skipped: 0, invalidTokenIds };
  }

  /**
   * Obtains & caches an OAuth2 access token for Firebase Cloud Messaging HTTP v1 API.
   */
  static async getFcmAccessToken(serviceAccount, fetchFn = global.fetch) {
    const nowMs = Date.now();
    if (
      cachedFcmAccess.token &&
      cachedFcmAccess.projectId === serviceAccount.projectId &&
      cachedFcmAccess.expiresAtMs > nowMs
    ) {
      return cachedFcmAccess.token;
    }

    if (typeof fetchFn !== "function") {
      throw new Error("Global fetch is unavailable for FCM HTTP v1");
    }

    const nowSec = Math.floor(nowMs / 1000);
    const assertion = jwt.sign(
      {
        iss: serviceAccount.clientEmail,
        scope: FCM_SCOPE,
        aud: GOOGLE_OAUTH_TOKEN_URL,
        iat: nowSec,
        exp: nowSec + 3600,
      },
      serviceAccount.privateKey,
      { algorithm: "RS256", noTimestamp: true },
    );

    const res = await fetchFn(GOOGLE_OAUTH_TOKEN_URL, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({
        grant_type: "urn:ietf:params:oauth:grant-type:jwt-bearer",
        assertion,
      }).toString(),
    });

    if (!res.ok) {
      throw new Error(`FCM OAuth2 HTTP ${res.status}`);
    }
    const json = await res.json();
    if (!json?.access_token) {
      throw new Error("FCM OAuth2 response missing access_token");
    }

    const ttlMs = Math.max(60, Number(json.expires_in || 3600) - 300) * 1000;
    cachedFcmAccess = {
      token: json.access_token,
      projectId: serviceAccount.projectId,
      expiresAtMs: nowMs + ttlMs,
    };
    return json.access_token;
  }

  /**
   * Sends high-priority Android data messages via FCM HTTP v1 to wake killed Android devices
   * for `PicareCallForegroundService` / full-screen incoming CallStyle UI.
   */
  static async sendFcmCallBatch(tokenRows = [], callInfo = {}, options = {}) {
    if (!Array.isArray(tokenRows) || tokenRows.length === 0) {
      return { sent: 0, skipped: 0, invalidTokenIds: [] };
    }

    const fcmCfg = this.getFcmConfig();
    if (!fcmCfg.configured) {
      console.log(
        `[VOIP_PUSH]: Skipping ${tokenRows.length} Android FCM token(s) — FCM_SERVICE_ACCOUNT_JSON not configured yet.`,
      );
      return { sent: 0, skipped: tokenRows.length, invalidTokenIds: [] };
    }

    const fetchFn = options.fetchFn || global.fetch;
    if (typeof fetchFn !== "function") {
      return { sent: 0, skipped: tokenRows.length, invalidTokenIds: [] };
    }

    const sa = fcmCfg.serviceAccount;
    const accessToken = await this.getFcmAccessToken(sa, fetchFn);
    const endpoint = `https://fcm.googleapis.com/v1/projects/${encodeURIComponent(sa.projectId)}/messages:send`;
    const mediaType = callInfo.mediaType === "video" ? "video" : "audio";
    const ttl = `${options.ttlSeconds || 35}s`;

    const dataPayload = {
      domain: "call",
      type: "incoming_call",
      callId: String(callInfo.callId || ""),
      conversationId: String(callInfo.conversationId || ""),
      callerId: String(callInfo.callerId || ""),
      callerName: String(callInfo.callerName || "Đồng nghiệp Picare"),
      callerAvatarUrl: String(callInfo.callerAvatarUrl || ""),
      mediaType,
      hasVideo: mediaType === "video" ? "1" : "0",
      scope: callInfo.scope === "group" ? "group" : "private",
    };

    let sent = 0;
    const invalidTokenIds = [];

    await Promise.all(
      tokenRows.map(async (row) => {
        try {
          const response = await fetchFn(endpoint, {
            method: "POST",
            headers: {
              Authorization: `Bearer ${accessToken}`,
              "Content-Type": "application/json",
            },
            body: JSON.stringify({
              message: {
                token: row.token,
                data: dataPayload,
                android: {
                  priority: "HIGH",
                  ttl,
                },
              },
            }),
          });

          if (response.ok) {
            sent += 1;
            return;
          }

          const errJson = await response.json().catch(() => null);
          const errorCode =
            errJson?.error?.details?.find((d) => d?.errorCode)?.errorCode ||
            errJson?.error?.status ||
            "";
          if (
            response.status === 404 ||
            errorCode === "UNREGISTERED" ||
            errorCode === "INVALID_ARGUMENT"
          ) {
            if (row.id) invalidTokenIds.push(row.id);
          } else {
            console.warn(
              `[VOIP_PUSH]: FCM HTTP ${response.status} (${errorCode || "unknown"})`,
            );
          }
        } catch (err) {
          console.warn("[VOIP_PUSH]: FCM request failed:", err?.message || err);
        }
      }),
    );

    return { sent, skipped: 0, invalidTokenIds };
  }

  static _resetCachesForTest() {
    cachedApnsJwt = { token: null, keyFingerprint: "", expiresAtMs: 0 };
    cachedFcmAccess = { token: null, projectId: "", expiresAtMs: 0 };
  }
}

module.exports = VoipPushService;
