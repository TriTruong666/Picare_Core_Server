"use strict";

const fs = require("fs");
const http2 = require("http2");
const tls = require("tls");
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
   * Opens an HTTP/2 session to Apple APNs over IPv4 (`family: 4`, `autoSelectFamily: false`).
   * On IPv4-only Docker VPS hosts with >250ms RTT to Apple APNs, Node 20's default Happy
   * Eyeballs (`autoSelectFamilyAttemptTimeout: 250ms`) falls over to unreachable IPv6
   * addresses (`ENETUNREACH`) and cancels pending HTTP/2 streams with `ETIMEDOUT`.
   */
  static _connectApns(host, connectFn = null) {
    if (typeof connectFn === "function") {
      return connectFn(host);
    }
    const client = http2.connect(host, {
      createConnection: (authority) =>
        tls.connect({
          host: authority.hostname,
          port: Number(authority.port || 443),
          servername: authority.hostname,
          ALPNProtocols: ["h2"],
          family: 4,
          autoSelectFamily: false,
        }),
    });
    client.on("error", (err) => {
      client._picareLastSessionError =
        err?.code || err?.message || String(err || "");
    });
    return client;
  }

  /**
   * Sends a single APNs HTTP/2 request over an already-connected `http2.ClientHttp2Session`.
   * Returns `{ ok, statusCode, reason }`.
   */
  static _sendSingleApnsRequest(client, { token, headers, bodyString }) {
    return new Promise((resolve) => {
      let settled = false;
      const finish = (result) => {
        if (!settled) {
          settled = true;
          resolve(result);
        }
      };

      const req = client.request({
        ":method": "POST",
        ":path": `/3/device/${encodeURIComponent(String(token || "").trim())}`,
        ...headers,
      });

      let statusCode = 0;
      let responseText = "";
      req.setTimeout(10000, () => {
        try {
          req.close();
        } catch {}
        finish({ ok: false, statusCode: 0, reason: "timeout" });
      });
      req.on("response", (respHeaders) => {
        statusCode = Number(respHeaders?.[":status"] || 0);
      });
      req.setEncoding("utf8");
      req.on("data", (chunk) => {
        responseText += chunk;
      });
      req.on("end", () => {
        if (statusCode >= 200 && statusCode < 300) {
          finish({ ok: true, statusCode, reason: "" });
          return;
        }
        let reason = "";
        try {
          reason = JSON.parse(responseText || "{}").reason || "";
        } catch {}
        finish({
          ok: false,
          statusCode,
          reason: reason || responseText || "unknown",
        });
      });
      req.on("error", (err) => {
        const sessionHint = client?._picareLastSessionError
          ? ` [${client._picareLastSessionError}]`
          : "";
        finish({
          ok: false,
          statusCode: 0,
          reason: `${err?.message || String(err)}${sessionHint}`,
        });
      });
      req.end(bodyString);
    });
  }

  /**
   * Sends a batch of iOS PushKit VoIP pushes over a single multiplexed APNs HTTP/2 connection.
   * Honors `apns-push-type: voip`, `apns-topic: <bundleId>.voip`, `apns-priority: 10`, and 35s TTL.
   * When targeting `api.push.apple.com` without a custom test `connectFn`, automatically falls back
   * once to `api.sandbox.push.apple.com` on `400 BadDeviceToken` so Xcode dev-signed builds also
   * receive incoming CallKit VoIP pushes seamlessly.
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
    const allowSandboxFallback =
      !options.connectFn && apnsCfg.host === APNS_PROD_HOST;

    const client = this._connectApns(apnsCfg.host, options.connectFn);
    if (options.connectFn) client.on("error", () => {});

    let sent = 0;
    const invalidTokenIds = [];
    const sandboxRetryRows = [];

    try {
      await Promise.all(
        tokenRows.map(async (row) => {
          const topicBundle = String(
            row.appBundleId || apnsCfg.bundleId || "vn.picare.office",
          ).trim();
          const headers = {
            authorization: `bearer ${providerJwt}`,
            "apns-topic": topicBundle.endsWith(".voip")
              ? topicBundle
              : `${topicBundle}.voip`,
            "apns-push-type": "voip",
            "apns-priority": "10",
            "apns-expiration": String(expirationSec),
            "content-type": "application/json",
          };

          const result = await this._sendSingleApnsRequest(client, {
            token: row.token,
            headers,
            bodyString,
          });

          if (result.ok) {
            sent += 1;
          } else if (
            allowSandboxFallback &&
            result.statusCode === 400 &&
            result.reason === "BadDeviceToken"
          ) {
            sandboxRetryRows.push({ row, headers });
          } else if (
            result.statusCode === 410 ||
            APNS_INVALID_REASONS.has(result.reason)
          ) {
            if (row.id) invalidTokenIds.push(row.id);
          } else {
            console.warn(
              `[VOIP_PUSH]: APNs HTTP ${result.statusCode} (${result.reason})`,
            );
          }
        }),
      );
    } finally {
      try {
        client.close();
      } catch {}
    }

    if (sandboxRetryRows.length > 0) {
      const sbClient = this._connectApns(APNS_SANDBOX_HOST);
      try {
        await Promise.all(
          sandboxRetryRows.map(async ({ row, headers }) => {
            const sbRes = await this._sendSingleApnsRequest(sbClient, {
              token: row.token,
              headers,
              bodyString,
            });
            if (sbRes.ok) {
              sent += 1;
            } else if (
              sbRes.statusCode === 410 ||
              APNS_INVALID_REASONS.has(sbRes.reason)
            ) {
              if (row.id) invalidTokenIds.push(row.id);
            } else {
              console.warn(
                `[VOIP_PUSH]: APNs Sandbox HTTP ${sbRes.statusCode} (${sbRes.reason})`,
              );
            }
          }),
        );
      } finally {
        try {
          sbClient.close();
        } catch {}
      }
    }

    return { sent, skipped: 0, invalidTokenIds };
  }

  /**
   * Builds a standard iOS APNs `alert` payload compatible with both native UNUserNotificationCenter
   * and `expo-notifications` (`userInfo.body` + top-level custom keys).
   */
  static buildApnsAlertPayload(entry = {}) {
    const alertObj = {
      title: String(entry.title || "Picare Office"),
      body: String(entry.body || ""),
    };
    if (entry.subtitle) {
      alertObj.subtitle = String(entry.subtitle);
    }

    const aps = {
      alert: alertObj,
      "mutable-content": entry.mutableContent === false ? 0 : 1,
    };
    if (entry.sound) {
      aps.sound = String(entry.sound);
    }
    if (entry.categoryId) {
      aps.category = String(entry.categoryId);
    }
    if (entry.threadId) {
      aps["thread-id"] = String(entry.threadId);
    }
    if (entry.interruptionLevel) {
      aps["interruption-level"] = String(entry.interruptionLevel);
    }
    if (typeof entry.badge === "number" && Number.isFinite(entry.badge)) {
      aps.badge = entry.badge;
    }

    const customData =
      entry.data && typeof entry.data === "object" ? entry.data : {};

    return {
      ...customData,
      body: customData,
      aps,
    };
  }

  /**
   * Sends a batch of standard iOS APNs `alert` pushes directly to Apple HTTP/2 APNs
   * using the configured `.p8` key (zero Expo Push dependency).
   * Automatically retries once on `api.sandbox.push.apple.com` if `api.push.apple.com`
   * responds `400 BadDeviceToken` (handles Xcode-installed dev builds seamlessly).
   */
  static async sendApnsAlertBatch(entries = [], options = {}) {
    if (!Array.isArray(entries) || entries.length === 0) {
      return { sent: 0, skipped: 0, invalidTokenIds: [] };
    }

    const apnsCfg = this.getApnsConfig();
    if (!apnsCfg.configured) {
      console.log(
        `[APNS_PUSH]: Skipping ${entries.length} direct iOS APNs alert(s) — APNS_KEY_ID/APNS_TEAM_ID/APNS_KEY_P8 not configured yet.`,
      );
      return { sent: 0, skipped: entries.length, invalidTokenIds: [] };
    }

    const providerJwt = this.createApnsProviderJwt(apnsCfg);
    const allowSandboxFallback =
      !options.connectFn && apnsCfg.host === APNS_PROD_HOST;

    const client = this._connectApns(apnsCfg.host, options.connectFn);
    if (options.connectFn) client.on("error", () => {});

    let sent = 0;
    const invalidTokenIds = [];
    const sandboxRetryItems = [];

    try {
      await Promise.all(
        entries.map(async (entry) => {
          const topicBundle = String(
            entry.appBundleId || apnsCfg.bundleId || "vn.picare.office",
          )
            .trim()
            .replace(/\.voip$/, "");
          const headers = {
            authorization: `bearer ${providerJwt}`,
            "apns-topic": topicBundle,
            "apns-push-type": "alert",
            "apns-priority": entry.priority === "normal" ? "5" : "10",
            "content-type": "application/json",
          };
          const bodyString = JSON.stringify(this.buildApnsAlertPayload(entry));

          const result = await this._sendSingleApnsRequest(client, {
            token: entry.token,
            headers,
            bodyString,
          });

          if (result.ok) {
            sent += 1;
          } else if (
            allowSandboxFallback &&
            result.statusCode === 400 &&
            result.reason === "BadDeviceToken"
          ) {
            sandboxRetryItems.push({ entry, headers, bodyString });
          } else if (
            result.statusCode === 410 ||
            APNS_INVALID_REASONS.has(result.reason)
          ) {
            if (entry.tokenId) invalidTokenIds.push(entry.tokenId);
          } else {
            console.warn(
              `[APNS_PUSH]: APNs HTTP ${result.statusCode} (${result.reason})`,
            );
          }
        }),
      );
    } finally {
      try {
        client.close();
      } catch {}
    }

    if (sandboxRetryItems.length > 0) {
      const sbClient = this._connectApns(APNS_SANDBOX_HOST);
      try {
        await Promise.all(
          sandboxRetryItems.map(async ({ entry, headers, bodyString }) => {
            const sbRes = await this._sendSingleApnsRequest(sbClient, {
              token: entry.token,
              headers,
              bodyString,
            });
            if (sbRes.ok) {
              sent += 1;
            } else if (
              sbRes.statusCode === 410 ||
              APNS_INVALID_REASONS.has(sbRes.reason)
            ) {
              if (entry.tokenId) invalidTokenIds.push(entry.tokenId);
            } else {
              console.warn(
                `[APNS_PUSH]: APNs Sandbox HTTP ${sbRes.statusCode} (${sbRes.reason})`,
              );
            }
          }),
        );
      } finally {
        try {
          sbClient.close();
        } catch {}
      }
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
      { algorithm: "RS256" },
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
