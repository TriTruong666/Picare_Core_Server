"use strict";

const crypto = require("crypto");
const appConfig = require("../config/app.config");

const BASE32_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
const RECOVERY_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"; // Không chứa 0/O/1/I/L tránh đọc nhầm
const ENCRYPTION_ALGO = "aes-256-gcm";
const IV_BYTES = 12;
const TOTP_STEP_SECONDS = 30;
const TOTP_DIGITS = 6;

function base32Encode(buffer) {
  const bytes = Buffer.isBuffer(buffer) ? buffer : Buffer.from(buffer);
  let bits = 0;
  let value = 0;
  let output = "";

  for (const byte of bytes) {
    value = (value << 8) | byte;
    bits += 8;
    while (bits >= 5) {
      output += BASE32_ALPHABET[(value >>> (bits - 5)) & 31];
      bits -= 5;
    }
  }
  if (bits > 0) {
    output += BASE32_ALPHABET[(value << (5 - bits)) & 31];
  }
  return output;
}

function base32Decode(base32String) {
  const cleaned = String(base32String || "")
    .toUpperCase()
    .replace(/[\s=-]+/g, "");
  if (!cleaned) {
    throw new Error("Empty Base32 secret");
  }

  let bits = 0;
  let value = 0;
  const output = [];

  for (let i = 0; i < cleaned.length; i += 1) {
    const idx = BASE32_ALPHABET.indexOf(cleaned[i]);
    if (idx === -1) {
      throw new Error("Invalid Base32 character in TOTP secret");
    }
    value = (value << 5) | idx;
    bits += 5;
    if (bits >= 8) {
      output.push((value >>> (bits - 8)) & 255);
      bits -= 8;
    }
  }

  return Buffer.from(output);
}

/**
 * Sinh khoá bí mật TOTP ngẫu nhiên 160-bit (chuẩn khuyến nghị RFC 4226 / RFC 6238).
 */
function generateTotpSecret(byteLength = 20) {
  return base32Encode(crypto.randomBytes(byteLength));
}

/**
 * Tính mã OTP 6 chữ số theo chuẩn RFC 6238 (HMAC-SHA1, 30 giây).
 */
function computeTotpAtStep(secretBase32, counterStep, digits = TOTP_DIGITS) {
  const key = base32Decode(secretBase32);
  const counterBuf = Buffer.alloc(8);
  const high = Math.floor(counterStep / 0x100000000);
  const low = counterStep >>> 0;
  counterBuf.writeUInt32BE(high, 0);
  counterBuf.writeUInt32BE(low, 4);

  const hmac = crypto.createHmac("sha1", key).update(counterBuf).digest();
  const offset = hmac[hmac.length - 1] & 0x0f;
  const binaryCode =
    ((hmac[offset] & 0x7f) << 24) |
    ((hmac[offset + 1] & 0xff) << 16) |
    ((hmac[offset + 2] & 0xff) << 8) |
    (hmac[offset + 3] & 0xff);

  const mod = 10 ** digits;
  return String(binaryCode % mod).padStart(digits, "0");
}

function computeTotpToken(
  secretBase32,
  { timestampMs = Date.now(), stepSeconds = TOTP_STEP_SECONDS, digits = TOTP_DIGITS } = {},
) {
  const step = Math.floor(timestampMs / 1000 / stepSeconds);
  const code = computeTotpAtStep(secretBase32, step, digits);
  return { code, step };
}

function safeEqualString(a, b) {
  const bufA = Buffer.from(String(a || ""), "utf8");
  const bufB = Buffer.from(String(b || ""), "utf8");
  if (bufA.length !== bufB.length) return false;
  return crypto.timingSafeEqual(bufA, bufB);
}

/**
 * Xác thực mã TOTP 6 chữ số với cửa sổ trượt ±window bước (mặc định ±30s)
 * và chặn replay attack nếu `matchedStep <= lastUsedStep`.
 */
function verifyTotpToken(
  secretBase32,
  inputCode,
  {
    window = 1,
    lastUsedStep = null,
    timestampMs = Date.now(),
    stepSeconds = TOTP_STEP_SECONDS,
    digits = TOTP_DIGITS,
  } = {},
) {
  const normalized = String(inputCode || "").replace(/[\s-]+/g, "");
  if (!/^\d{6}$/.test(normalized)) {
    return { valid: false, matchedStep: null, replayed: false };
  }

  const currentStep = Math.floor(timestampMs / 1000 / stepSeconds);
  const minStep = currentStep - Math.max(0, Number(window) || 0);
  const maxStep = currentStep + Math.max(0, Number(window) || 0);
  const lastStepNum =
    lastUsedStep !== null && lastUsedStep !== undefined
      ? Number(lastUsedStep)
      : null;

  for (let step = minStep; step <= maxStep; step += 1) {
    const expected = computeTotpAtStep(secretBase32, step, digits);
    if (safeEqualString(normalized, expected)) {
      if (lastStepNum !== null && Number.isFinite(lastStepNum) && step <= lastStepNum) {
        return { valid: false, matchedStep: step, replayed: true };
      }
      return { valid: true, matchedStep: step, replayed: false };
    }
  }

  return { valid: false, matchedStep: null, replayed: false };
}

function buildOtpAuthUri({
  secretBase32,
  accountEmail,
  issuer = appConfig.auth?.twoFactor?.issuer || "Picare Office",
}) {
  const encodedIssuer = encodeURIComponent(issuer);
  const encodedAccount = encodeURIComponent(String(accountEmail || "user@picare.vn"));
  return `otpauth://totp/${encodedIssuer}:${encodedAccount}?secret=${secretBase32}&issuer=${encodedIssuer}&algorithm=SHA1&digits=${TOTP_DIGITS}&period=${TOTP_STEP_SECONDS}`;
}

function deriveEncryptionKey() {
  const rawSecret =
    appConfig.auth?.twoFactor?.encryptionKey ||
    appConfig.chat?.encryption?.masterKek ||
    appConfig.jwt?.secret ||
    "picare-core-2fa-dev-fallback-key";
  return crypto
    .createHash("sha256")
    .update(`picare-2fa-totp-aes256gcm-v1:${rawSecret}`, "utf8")
    .digest();
}

function buildTotpAad(userId) {
  return Buffer.from(`picare-2fa-totp:${String(userId)}`, "utf8");
}

function encryptTotpSecret(userId, secretBase32) {
  if (!userId || !secretBase32) {
    throw new Error("userId and secretBase32 are required for TOTP encryption");
  }
  const key = deriveEncryptionKey();
  const iv = crypto.randomBytes(IV_BYTES);
  const cipher = crypto.createCipheriv(ENCRYPTION_ALGO, key, iv);
  cipher.setAAD(buildTotpAad(userId));

  const ciphertext = Buffer.concat([
    cipher.update(String(secretBase32), "utf8"),
    cipher.final(),
  ]);
  const authTag = cipher.getAuthTag();

  return {
    encrypted: ciphertext.toString("base64"),
    iv: iv.toString("base64"),
    authTag: authTag.toString("base64"),
  };
}

function decryptTotpSecret(userId, { encrypted, iv, authTag }) {
  if (!userId || !encrypted || !iv || !authTag) {
    throw new Error("Missing encrypted TOTP payload");
  }
  const key = deriveEncryptionKey();
  const decipher = crypto.createDecipheriv(
    ENCRYPTION_ALGO,
    key,
    Buffer.from(iv, "base64"),
  );
  decipher.setAAD(buildTotpAad(userId));
  decipher.setAuthTag(Buffer.from(authTag, "base64"));

  const decrypted = Buffer.concat([
    decipher.update(Buffer.from(encrypted, "base64")),
    decipher.final(),
  ]);
  return decrypted.toString("utf8");
}

function normalizeRecoveryCodeInput(code) {
  return String(code || "")
    .toUpperCase()
    .replace(/[^A-Z0-9]/g, "");
}

function hashRecoveryCode(normalizedCode) {
  const salt = crypto.randomBytes(16).toString("hex");
  const derived = crypto.scryptSync(normalizedCode, salt, 32).toString("hex");
  return `scrypt$${salt}$${derived}`;
}

function verifySingleRecoveryCodeHash(normalizedCode, storedHash) {
  if (typeof storedHash !== "string") return false;
  const parts = storedHash.split("$");
  if (parts.length !== 3 || parts[0] !== "scrypt") return false;
  const [, salt, expectedHex] = parts;
  if (!salt || !expectedHex) return false;
  const actualBuf = crypto.scryptSync(normalizedCode, salt, 32);
  const expectedBuf = Buffer.from(expectedHex, "hex");
  if (actualBuf.length !== expectedBuf.length) return false;
  return crypto.timingSafeEqual(actualBuf, expectedBuf);
}

/**
 * Sinh bộ mã khôi phục dự phòng một lần (mặc định 8 mã định dạng XXXX-XXXX).
 * Chỉ trả plaintext 1 lần duy nhất cho user khi bật/tạo lại; DB chỉ lưu hash scrypt.
 */
function generateBackupRecoveryCodes(count = 8) {
  const safeCount = Math.min(Math.max(4, Number(count) || 8), 16);
  const plaintextCodes = [];
  const hashedRecords = [];
  const seen = new Set();

  while (plaintextCodes.length < safeCount) {
    const rawBytes = crypto.randomBytes(8);
    let raw = "";
    for (let i = 0; i < 8; i += 1) {
      raw += RECOVERY_CODE_ALPHABET[rawBytes[i] % RECOVERY_CODE_ALPHABET.length];
    }
    if (seen.has(raw)) continue;
    seen.add(raw);

    const formatted = `${raw.slice(0, 4)}-${raw.slice(4)}`;
    plaintextCodes.push(formatted);
    hashedRecords.push({
      id: crypto.randomUUID(),
      codeHash: hashRecoveryCode(raw),
      usedAt: null,
    });
  }

  return { plaintextCodes, hashedRecords };
}

function verifyBackupRecoveryCode(inputCode, hashedRecords = []) {
  const normalized = normalizeRecoveryCodeInput(inputCode);
  if (normalized.length < 6 || !Array.isArray(hashedRecords)) {
    return { valid: false, matchedIndex: -1 };
  }

  for (let i = 0; i < hashedRecords.length; i += 1) {
    const rec = hashedRecords[i];
    if (!rec || rec.usedAt || !rec.codeHash) continue;
    if (verifySingleRecoveryCodeHash(normalized, rec.codeHash)) {
      return { valid: true, matchedIndex: i };
    }
  }

  return { valid: false, matchedIndex: -1 };
}

module.exports = {
  TOTP_STEP_SECONDS,
  TOTP_DIGITS,
  base32Encode,
  base32Decode,
  generateTotpSecret,
  computeTotpAtStep,
  computeTotpToken,
  verifyTotpToken,
  buildOtpAuthUri,
  encryptTotpSecret,
  decryptTotpSecret,
  normalizeRecoveryCodeInput,
  generateBackupRecoveryCodes,
  verifyBackupRecoveryCode,
};
