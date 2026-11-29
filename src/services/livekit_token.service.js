"use strict";

const jwt = require("jsonwebtoken");
const appConfig = require("../config/app.config");

/**
 * Lightweight, zero-dependency LiveKit AccessToken generator (RFC 7519 HS256 JWT)
 * compatible with both LiveKit Cloud and self-hosted LiveKit Server (Docker).
 */
class LiveKitTokenService {
  static getConfig() {
    const cfg = appConfig.call?.livekit || {};
    return {
      url: String(process.env.LIVEKIT_URL || cfg.url || "").trim(),
      apiKey: String(process.env.LIVEKIT_API_KEY || cfg.apiKey || "").trim(),
      apiSecret: String(
        process.env.LIVEKIT_API_SECRET || cfg.apiSecret || "",
      ).trim(),
      tokenTtlSeconds:
        parseInt(process.env.LIVEKIT_TOKEN_TTL_SECONDS, 10) ||
        cfg.tokenTtlSeconds ||
        2 * 60 * 60,
    };
  }

  static isConfigured() {
    const { url, apiKey, apiSecret } = this.getConfig();
    return Boolean(url && apiKey && apiSecret);
  }

  /**
   * Build a LiveKit participant JWT + connection descriptor.
   * When LIVEKIT_* env vars are not configured yet (e.g. local signaling/UI testing),
   * returns `{ configured: false, url: null, roomName, token: null }` cleanly instead of throwing.
   */
  static createParticipantToken({
    roomName,
    userId,
    name = "",
    avatarUrl = null,
    canPublish = true,
    canSubscribe = true,
    canPublishData = true,
    ttlSeconds,
  }) {
    const { url, apiKey, apiSecret, tokenTtlSeconds } = this.getConfig();
    const effectiveTtl = Math.max(60, Number(ttlSeconds) || tokenTtlSeconds);

    if (!url || !apiKey || !apiSecret) {
      return {
        provider: "livekit",
        configured: false,
        url: null,
        roomName,
        token: null,
        expiresAt: null,
      };
    }

    const nowSec = Math.floor(Date.now() / 1000);
    const expSec = nowSec + effectiveTtl;
    const identity = String(userId);
    const metadata = JSON.stringify({
      userId: identity,
      name: String(name || ""),
      ...(avatarUrl ? { avatarUrl } : {}),
    });

    const payload = {
      sub: identity,
      jti: identity,
      iss: apiKey,
      nbf: nowSec - 5,
      iat: nowSec,
      exp: expSec,
      name: String(name || identity),
      metadata,
      video: {
        room: String(roomName),
        roomJoin: true,
        roomCreate: true,
        canPublish: Boolean(canPublish),
        canSubscribe: Boolean(canSubscribe),
        canPublishData: Boolean(canPublishData),
      },
    };

    const token = jwt.sign(payload, apiSecret, {
      algorithm: "HS256",
      noTimestamp: true,
    });

    return {
      provider: "livekit",
      configured: true,
      url,
      roomName,
      token,
      expiresAt: new Date(expSec * 1000).toISOString(),
    };
  }
}

module.exports = LiveKitTokenService;
