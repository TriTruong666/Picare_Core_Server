"use strict";

const crypto = require("crypto");
const nodemailer = require("nodemailer");
const appConfig = require("../config/app.config");
const ErrorCodes = require("../common/exceptions/error_codes");
const {
  BadRequestException,
  BaseException,
} = require("../common/exceptions/BaseException");

const cachedTransporters = new Map();
const pendingMailJobs = [];
let activeMailJobs = 0;
const queueDrainWaiters = [];

const MAIL_QUEUE_CONCURRENCY =
  Number.parseInt(process.env.MAIL_QUEUE_CONCURRENCY || "5", 10) || 5;
const MAIL_QUEUE_MAX_ATTEMPTS =
  Number.parseInt(process.env.MAIL_QUEUE_MAX_ATTEMPTS || "3", 10) || 3;
const MAIL_QUEUE_BASE_BACKOFF_MS =
  Number.parseInt(process.env.MAIL_QUEUE_BASE_BACKOFF_MS || "500", 10) || 500;

const TRANSIENT_SMTP_ERROR_CODES = new Set([
  "ECONNRESET",
  "ETIMEDOUT",
  "EPIPE",
  "ESOCKET",
  "ECONNECTION",
  "ECONNREFUSED",
  "EHOSTUNREACH",
  "ENETUNREACH",
]);

function isTransientSmtpError(error) {
  if (!error) return false;
  if (TRANSIENT_SMTP_ERROR_CODES.has(error.code)) return true;
  if (typeof error.responseCode === "number" && error.responseCode >= 400 && error.responseCode < 500) {
    return true;
  }
  return /socket close|connection closed|timed out|timeout|econnreset|epipe/i.test(
    String(error.message || ""),
  );
}

function isNonRetryableMailError(error) {
  if (!error) return false;
  if (error instanceof BadRequestException) return true;
  if (error.errorCode === "ERR_MAIL_004") return true;
  if (typeof error.responseCode === "number" && error.responseCode >= 500) {
    return true;
  }
  return false;
}

function notifyDrainWaitersIfIdle() {
  if (pendingMailJobs.length === 0 && activeMailJobs === 0) {
    while (queueDrainWaiters.length > 0) {
      const resolve = queueDrainWaiters.shift();
      resolve();
    }
  }
}

function scheduleDrainMailQueue() {
  while (activeMailJobs < MAIL_QUEUE_CONCURRENCY && pendingMailJobs.length > 0) {
    const job = pendingMailJobs.shift();
    activeMailJobs += 1;

    Promise.resolve()
      .then(() => runQueuedMailJob(job))
      .finally(() => {
        activeMailJobs -= 1;
        scheduleDrainMailQueue();
        notifyDrainWaitersIfIdle();
      });
  }
}

async function runQueuedMailJob(job) {
  let lastError = null;

  for (let attempt = 1; attempt <= job.maxAttempts; attempt += 1) {
    try {
      await job.run();
      return;
    } catch (error) {
      lastError = error;
      const shouldRetry =
        attempt < job.maxAttempts && !isNonRetryableMailError(error);
      console.error(
        `[MAIL-QUEUE] ${job.label} failed (attempt ${attempt}/${job.maxAttempts}):`,
        error?.message || error,
      );
      if (!shouldRetry) break;
      const backoffMs = MAIL_QUEUE_BASE_BACKOFF_MS * Math.pow(3, attempt - 1);
      await new Promise((resolve) => setTimeout(resolve, backoffMs));
    }
  }

  if (typeof job.onFailure === "function") {
    try {
      await job.onFailure(lastError);
    } catch (hookError) {
      console.error(
        `[MAIL-QUEUE] ${job.label} onFailure hook error:`,
        hookError?.message || hookError,
      );
    }
  }
}

function getSenderConfig(sender, overrides = {}) {
  const configured = appConfig.mail.senders?.[sender] || {};
  return {
    user: overrides.smtpUser || configured.user,
    pass: configured.pass || appConfig.mail.pass,
    from: overrides.mailFrom || configured.from,
    name: overrides.mailFromName || configured.name,
  };
}

function assertMailConfig(sender, overrides) {
  const { host, port } = appConfig.mail;
  const { user, from, pass } = getSenderConfig(sender, overrides);
  const userEnvName =
    sender === "salesforce"
      ? "SALEFORCE_MAIL_USER"
      : `${sender.toUpperCase()}_SMTP_USER`;
  const missingFields = [
    !host && "SMTP_HOST",
    !port && "SMTP_PORT",
    !user && userEnvName,
    !pass && (sender === "office" ? "OFFICE_SMTP_PASS or SMTP_PASS" : "SMTP_PASS"),
    !from && `${sender.toUpperCase()}_MAIL_FROM`,
  ].filter(Boolean);

  if (missingFields.length > 0) {
    throw new BaseException(ErrorCodes.MAIL_SMTP_CONFIG_MISSING(missingFields));
  }
}

function buildTransporter(sender, overrides) {
  assertMailConfig(sender, overrides);

  const { host, port, secure, rejectUnauthorized } = appConfig.mail;
  const { user, pass } = getSenderConfig(sender, overrides);

  return nodemailer.createTransport({
    host,
    port,
    secure,
    pool: true,
    maxConnections:
      Number.parseInt(process.env.SMTP_POOL_MAX_CONNECTIONS || "5", 10) || 5,
    maxMessages:
      Number.parseInt(process.env.SMTP_POOL_MAX_MESSAGES || "100", 10) || 100,
    connectionTimeout:
      Number.parseInt(process.env.SMTP_CONNECTION_TIMEOUT_MS || "10000", 10) ||
      10000,
    greetingTimeout:
      Number.parseInt(process.env.SMTP_GREETING_TIMEOUT_MS || "10000", 10) ||
      10000,
    socketTimeout:
      Number.parseInt(process.env.SMTP_SOCKET_TIMEOUT_MS || "20000", 10) ||
      20000,
    auth: {
      user,
      pass,
    },
    tls: {
      rejectUnauthorized,
    },
  });
}

class MailService {
  static getTransporterCacheKey(sender = "econtract", overrides = {}) {
    const senderConfig = getSenderConfig(sender, overrides);
    return `${sender}:${senderConfig.user}`;
  }

  static getTransporter(sender = "econtract", overrides = {}) {
    const cacheKey = this.getTransporterCacheKey(sender, overrides);
    if (!cachedTransporters.has(cacheKey)) {
      cachedTransporters.set(cacheKey, buildTransporter(sender, overrides));
    }

    return cachedTransporters.get(cacheKey);
  }

  static evictTransporter(sender = "econtract", overrides = {}) {
    const cacheKey = this.getTransporterCacheKey(sender, overrides);
    const existing = cachedTransporters.get(cacheKey);
    if (existing) {
      cachedTransporters.delete(cacheKey);
      if (typeof existing.close === "function") {
        try {
          existing.close();
        } catch {
          // ignore close errors on evicted pooled transport
        }
      }
    }
  }

  static enqueueTask({
    label = "mail",
    run,
    maxAttempts = MAIL_QUEUE_MAX_ATTEMPTS,
    onFailure,
  }) {
    const jobId = crypto.randomUUID();
    pendingMailJobs.push({
      jobId,
      label,
      run,
      maxAttempts: Math.max(1, Number(maxAttempts) || 1),
      onFailure,
    });
    // Start draining asynchronously on next tick so callers return in <1ms without waiting for SMTP
    setImmediate(scheduleDrainMailQueue);
    return { queued: true, jobId };
  }

  static flushQueue() {
    if (pendingMailJobs.length === 0 && activeMailJobs === 0) {
      return Promise.resolve();
    }
    return new Promise((resolve) => {
      queueDrainWaiters.push(resolve);
    });
  }

  static getQueueStats() {
    return {
      pending: pendingMailJobs.length,
      active: activeMailJobs,
      concurrency: MAIL_QUEUE_CONCURRENCY,
    };
  }

  static async verifyConnection(sender = "econtract") {
    const transporter = this.getTransporter(sender);
    await transporter.verify();
    const senderConfig = getSenderConfig(sender);

    return {
      host: appConfig.mail.host,
      port: appConfig.mail.port,
      secure: appConfig.mail.secure,
      sender,
      from: senderConfig.from,
    };
  }

  static async sendMail({
    to,
    cc,
    bcc,
    subject,
    text,
    html,
    attachments,
    replyTo,
    sender = "econtract",
    smtpUser,
    mailFrom,
    mailFromName,
  }) {
    if (!to) {
      throw new BadRequestException(ErrorCodes.MAIL_TO_REQUIRED);
    }

    if (!subject) {
      throw new BadRequestException(ErrorCodes.MAIL_SUBJECT_REQUIRED);
    }

    if (!text && !html) {
      throw new BadRequestException(ErrorCodes.MAIL_CONTENT_REQUIRED);
    }

    const senderOverrides = { smtpUser, mailFrom, mailFromName };
    const senderConfig = getSenderConfig(sender, senderOverrides);
    const mailOptions = {
      from: `"${senderConfig.name}" <${senderConfig.from}>`,
      to,
      cc,
      bcc,
      subject,
      text,
      html,
      attachments,
      replyTo,
    };

    const attemptSend = async (isRetry = false) => {
      const transporter = this.getTransporter(sender, senderOverrides);
      try {
        const info = await transporter.sendMail(mailOptions);
        return {
          messageId: info.messageId,
          accepted: info.accepted || [],
          rejected: info.rejected || [],
          response: info.response || "",
        };
      } catch (error) {
        if (!isRetry && isTransientSmtpError(error)) {
          this.evictTransporter(sender, senderOverrides);
          return attemptSend(true);
        }
        throw new BaseException(ErrorCodes.MAIL_SEND_FAILED(error.message));
      }
    };

    return attemptSend(false);
  }

  static async sendEcontractTemplateMail({
    to,
    subject,
    title,
    intro,
    bodyLines = [],
    actionLabel,
    actionUrl,
    footer,
    replyTo,
    cc,
    bcc,
    smtpUser,
    mailFrom,
    mailFromName,
  }) {
    const safeLines = bodyLines.filter(Boolean);
    const html = [
      '<div style="font-family:Arial,sans-serif;line-height:1.6;color:#111827;max-width:680px">',
      title ? `<h2 style="margin:0 0 16px">${title}</h2>` : "",
      intro ? `<p style="margin:0 0 16px">${intro}</p>` : "",
      ...safeLines.map((line) => `<p style="margin:0 0 12px">${line}</p>`),
      actionUrl && actionLabel
        ? `<p style="margin:24px 0"><a href="${actionUrl}" style="display:inline-block;padding:12px 18px;background:#111827;color:#ffffff;text-decoration:none;border-radius:8px">${actionLabel}</a></p>`
        : "",
      footer
        ? `<p style="margin:24px 0 0;color:#6b7280;font-size:13px">${footer}</p>`
        : "",
      "</div>",
    ].join("");
    const textLines = [
      title,
      intro,
      ...safeLines,
      actionUrl && actionLabel ? `${actionLabel}: ${actionUrl}` : "",
      footer,
    ].filter(Boolean);

    return this.sendMail({
      to,
      cc,
      bcc,
      replyTo,
      subject,
      text: textLines.join("\n\n"),
      html,
      sender: "econtract",
      smtpUser,
      mailFrom,
      mailFromName,
    });
  }

  static isOfficeMobileClient(clientApp) {
    const normalized = String(clientApp || "")
      .trim()
      .toLowerCase();
    return (
      normalized === "office-mobile" || normalized === "picare-office-mobile"
    );
  }

  static isOfficeClient(clientApp) {
    const normalized = String(clientApp || "")
      .trim()
      .toLowerCase();
    return (
      this.isOfficeMobileClient(normalized) ||
      normalized === "office" ||
      normalized === "office-web" ||
      normalized === "picare-office"
    );
  }

  static getOfficeMobileAutofillDomain() {
    return String(process.env.OFFICE_MOBILE_OTP_AUTOFILL_DOMAIN || "")
      .trim()
      .replace(/^@+/, "")
      .replace(/^https?:\/\//i, "")
      .replace(/\/.*$/, "");
  }

  static getOfficeMobileAppScheme() {
    return (
      String(process.env.OFFICE_MOBILE_APP_SCHEME || "picareoffice")
        .trim()
        .replace(/:\/\/.*$/, "") || "picareoffice"
    );
  }

  static extractInvitationTokenFromUrl(actionUrl) {
    const raw = String(actionUrl || "").trim();
    const match = raw.match(/(?:[#?&]invitation=)([a-f0-9]{64})/i);
    return match ? match[1].toLowerCase() : "";
  }

  static buildOfficeInvitationLinks(actionUrl) {
    const webUrl = String(actionUrl || "").trim();
    const token = this.extractInvitationTokenFromUrl(webUrl);
    const scheme = this.getOfficeMobileAppScheme();

    let mobileOpenUrl = webUrl;
    let mobileAppDeepLink = `${scheme}://member/setup`;

    if (token) {
      mobileAppDeepLink = `${scheme}://member/setup?invitation=${token}`;
      try {
        const bridge = new URL(webUrl);
        bridge.searchParams.set("openApp", "1");
        // Keep invitation token in #fragment so it never appears in server access logs or Referer headers
        bridge.hash = `invitation=${token}`;
        mobileOpenUrl = bridge.toString();
      } catch {
        mobileOpenUrl = webUrl;
      }
    }

    return { webUrl, mobileOpenUrl, mobileAppDeepLink, token };
  }

  static buildOtpSecurityMail({
    subject,
    textTitle,
    heading,
    intro,
    code,
    expiresInMinutes,
    ipAddress,
    warningText,
    brandName = "Picare Office",
    autofillDomain = "",
  }) {
    const escape = this.escapeHtml;
    const safeCode = escape(code);
    const safeIpAddress = escape(ipAddress || "unknown");
    const safeExpiresInMinutes = escape(expiresInMinutes);
    const safeBrandName = escape(brandName);
    const cleanDomain = String(autofillDomain || "").trim();
    const year = new Date().getFullYear();

    // AutoFill-first preheader and plain-text layout for iOS 17+ Mail & Android Keyboard 1-tap OTP fill
    const preheaderText = `Mã xác thực của bạn là ${code} (Verification code: ${code}). Hiệu lực trong ${expiresInMinutes} phút.`;
    const textParts = [
      `Mã xác thực OTP (verification code): ${code}`,
      textTitle,
      `Mã xác thực của bạn là ${code}. Nhập mã gồm 6 chữ số này trên ${brandName} để tiếp tục.`,
      `Thời gian hiệu lực: ${expiresInMinutes} phút`,
      `Địa chỉ IP yêu cầu: ${ipAddress || "unknown"}`,
      `Lưu ý: ${warningText}`,
      `© ${year} ${brandName} — Email tự động, vui lòng không phản hồi.`,
    ];
    // Only append Apple domain-bound footer (@domain #code) when Associated Domains (AASA)
    // is explicitly configured; otherwise iOS blocks autofill on unbound apps.
    if (cleanDomain) {
      textParts.push(`@${cleanDomain} #${code}`);
    }
    const text = textParts.join("\n\n");

    // Flat minimalist monochrome editorial layout: single white canvas, crisp hairlines,
    // no nested cards, no box-shadow, no excessive letter-spacing, no dot UI.
    const html = [
      '<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>',
      '<body style="margin:0;padding:0;background-color:#ffffff;color:#18181b">',
      `<div style="display:none;font-size:1px;line-height:1px;max-height:0;max-width:0;opacity:0;overflow:hidden;mso-hide:all">${escape(preheaderText)}</div>`,
      "<div style=\"max-width:520px;margin:0 auto;padding:36px 24px;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#18181b;line-height:1.6\">",
      `<div style="padding-bottom:16px;margin-bottom:28px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:600;color:#111827">${safeBrandName}</div>`,
      `<h1 style="margin:0 0 10px;font-size:21px;font-weight:600;line-height:1.35;color:#111827">${escape(heading)}</h1>`,
      `<p style="margin:0 0 24px;font-size:14.5px;line-height:1.65;color:#52525b">${escape(intro)}</p>`,
      '<div style="padding:22px 0;margin:0 0 24px;border-top:1px solid #e5e7eb;border-bottom:1px solid #e5e7eb">',
      '<div style="font-size:12.5px;color:#71717a;margin:0 0 8px">Mã xác thực (Verification code)</div>',
      `<div style="font-family:ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,monospace;font-size:34px;font-weight:700;letter-spacing:1px;line-height:1.2;color:#111827;font-variant-numeric:tabular-nums;user-select:all;-webkit-user-select:all">${safeCode}</div>`,
      "</div>",
      '<table role="presentation" style="width:100%;border-collapse:collapse;margin:0 0 24px;font-size:13.5px">',
      "<tr>",
      '<td style="padding:6px 0;color:#71717a">Thời gian hiệu lực</td>',
      `<td style="padding:6px 0;text-align:right;font-weight:600;color:#111827">${safeExpiresInMinutes} phút</td>`,
      "</tr>",
      "<tr>",
      '<td style="padding:6px 0;color:#71717a;border-top:1px solid #f4f4f5">Địa chỉ IP</td>',
      `<td style="padding:6px 0;text-align:right;font-weight:500;font-family:ui-monospace,SFMono-Regular,monospace;color:#111827;border-top:1px solid #f4f4f5">${safeIpAddress}</td>`,
      "</tr>",
      "</table>",
      `<div style="padding-left:12px;border-left:2px solid #d4d4d8;font-size:12.5px;line-height:1.6;color:#71717a;margin:0 0 28px"><span style="font-weight:600;color:#3f3f46">Lưu ý:</span> ${escape(warningText)}</div>`,
      `<div style="padding-top:18px;border-top:1px solid #e5e7eb;font-size:12px;line-height:1.6;color:#a1a1aa">© ${year} ${safeBrandName} — Email tự động, vui lòng không phản hồi.</div>`,
      "</div>",
      "</body></html>",
    ].join("");

    return { subject, text, html };
  }

  static async sendLoginVerificationMail({
    to,
    code,
    expiresInMinutes,
    ipAddress,
    clientApp = "",
  }) {
    const isOffice = this.isOfficeClient(clientApp);
    const brandName = isOffice ? "Picare Office" : "Picare";
    const mail = this.buildOtpSecurityMail({
      subject: `${code} là mã xác thực đăng nhập ${brandName}`,
      textTitle: `${brandName} — Xác thực đăng nhập`,
      heading: `Xác thực đăng nhập ${brandName}`,
      intro: isOffice
        ? "Sử dụng mã xác thực gồm 6 chữ số dưới đây để hoàn tất đăng nhập vào Picare Office:"
        : "Sử dụng mã xác thực gồm 6 chữ số dưới đây để hoàn tất đăng nhập vào hệ thống Picare:",
      code,
      expiresInMinutes,
      ipAddress,
      warningText:
        "Không chia sẻ mã này với bất kỳ ai. Nếu bạn không thực hiện đăng nhập, hãy đổi mật khẩu ngay để bảo vệ tài khoản.",
      brandName,
      autofillDomain: this.isOfficeMobileClient(clientApp)
        ? this.getOfficeMobileAutofillDomain()
        : "",
    });

    return this.sendMail({
      to,
      ...mail,
      sender: "auth",
    });
  }

  static dispatchLoginVerificationMail(payload, options = {}) {
    return this.enqueueTask({
      label: `login-otp:${payload?.to || "unknown"}`,
      run: () => this.sendLoginVerificationMail(payload),
      onFailure: options.onFailure,
      maxAttempts: options.maxAttempts,
    });
  }

  static async sendPasswordResetMail({
    to,
    code,
    expiresInMinutes,
    ipAddress,
    clientApp = "",
  }) {
    const isOffice = this.isOfficeClient(clientApp);
    const brandName = isOffice ? "Picare Office" : "Picare";
    const mail = this.buildOtpSecurityMail({
      subject: `${code} là mã xác thực đổi mật khẩu ${brandName}`,
      textTitle: `${brandName} — Xác thực đổi mật khẩu`,
      heading: `Xác thực đổi mật khẩu ${brandName}`,
      intro: isOffice
        ? "Sử dụng mã xác thực gồm 6 chữ số dưới đây để xác nhận yêu cầu thay đổi hoặc khôi phục mật khẩu trên Picare Office:"
        : "Sử dụng mã xác thực gồm 6 chữ số dưới đây để xác nhận yêu cầu thay đổi hoặc khôi phục mật khẩu tài khoản Picare:",
      code,
      expiresInMinutes,
      ipAddress,
      warningText:
        "Không chia sẻ mã này với bất kỳ ai. Nếu bạn không yêu cầu thay đổi mật khẩu, hãy bỏ qua email này.",
      brandName,
      autofillDomain: this.isOfficeMobileClient(clientApp)
        ? this.getOfficeMobileAutofillDomain()
        : "",
    });

    return this.sendMail({
      to,
      ...mail,
      sender: "auth",
    });
  }

  static dispatchPasswordResetMail(payload, options = {}) {
    return this.enqueueTask({
      label: `password-otp:${payload?.to || "unknown"}`,
      run: () => this.sendPasswordResetMail(payload),
      onFailure: options.onFailure,
      maxAttempts: options.maxAttempts,
    });
  }

  static async sendPasswordChangeVerificationMail(payload) {
    return this.sendPasswordResetMail(payload);
  }

  static async sendOrderReturnSigningMail({
    to,
    signerName,
    returnId,
    orderId,
    actionUrl,
    expiresAt,
  }) {
    const escape = this.escapeHtml;
    const expiresText = new Intl.DateTimeFormat("vi-VN", {
      timeZone: "Asia/Ho_Chi_Minh",
      dateStyle: "full",
      timeStyle: "short",
    }).format(new Date(expiresAt));
    const subject = `Yêu cầu ký biên bản trả hàng ${returnId}`;
    const text = [
      `Kính gửi ${signerName},`,
      `Picare gửi Quý khách biên bản trả hàng ${returnId} của đơn hàng ${orderId}.`,
      "Vui lòng mở liên kết, kiểm tra danh sách hàng, nhập lý do trả và ký tay để hoàn tất yêu cầu.",
      `Ký biên bản: ${actionUrl}`,
      `Liên kết có hiệu lực đến ${expiresText} và chỉ dành cho yêu cầu này.`,
      "Nếu Quý khách không thực hiện yêu cầu trả hàng, vui lòng bỏ qua email và liên hệ nhân viên phụ trách.",
    ].join("\n\n");
    const html = [
      '<div style="font-family:Arial,sans-serif;line-height:1.65;color:#111827;max-width:680px">',
      '<h2 style="margin:0 0 16px">Ký biên bản trả hàng</h2>',
      `<p style="margin:0 0 12px">Kính gửi <strong>${escape(signerName)}</strong>,</p>`,
      `<p style="margin:0 0 12px">Picare gửi Quý khách biên bản trả hàng <strong>${escape(returnId)}</strong> của đơn hàng <strong>${escape(orderId)}</strong>.</p>`,
      '<p style="margin:0 0 12px">Vui lòng kiểm tra danh sách hàng, nhập lý do trả và ký tay để hoàn tất yêu cầu.</p>',
      `<p style="margin:24px 0"><a href="${escape(actionUrl)}" style="display:inline-block;padding:12px 20px;background:#111827;color:#fff;text-decoration:none;border-radius:8px;font-weight:600">Mở và ký biên bản</a></p>`,
      `<p style="margin:0 0 8px;color:#4b5563">Liên kết có hiệu lực đến <strong>${escape(expiresText)}</strong> và chỉ dành cho yêu cầu này.</p>`,
      '<p style="margin:20px 0 0;color:#6b7280;font-size:13px">Nếu Quý khách không thực hiện yêu cầu trả hàng, vui lòng bỏ qua email và liên hệ nhân viên phụ trách.</p>',
      "</div>",
    ].join("");
    return this.sendMail({ to, subject, text, html, sender: "salesforce" });
  }

  static escapeHtml(value) {
    return String(value ?? "").replace(
      /[&<>"']/g,
      (character) =>
        ({
          "&": "&amp;",
          "<": "&lt;",
          ">": "&gt;",
          '"': "&quot;",
          "'": "&#039;",
        })[character],
    );
  }

  static async sendOfficeInvitationMail({
    to,
    recipientName,
    companyName,
    accountEmail,
    actionUrl,
    expiresAt,
    encryptedJoinKey = "",
    departmentName = "",
    position = "",
    inviterName = "",
    iosAppUrl = "",
    androidAppUrl = "",
  }) {
    const QRCode = require("qrcode");
    const escape = this.escapeHtml;
    const expires = new Intl.DateTimeFormat("vi-VN", {
      timeZone: "Asia/Ho_Chi_Minh",
      dateStyle: "long",
      timeStyle: "short",
    }).format(new Date(expiresAt));
    const { webUrl, mobileOpenUrl, mobileAppDeepLink, token } =
      this.buildOfficeInvitationLinks(actionUrl);
    const cleanJoinKey = String(encryptedJoinKey || "").trim();
    const displayJoinKey = cleanJoinKey || token;

    const resolvedIosUrl = String(
      iosAppUrl || process.env.MOBILE_IOS_APP_URL || "https://apps.apple.com",
    ).trim();
    const resolvedAndroidUrl = String(
      androidAppUrl ||
        process.env.MOBILE_ANDROID_APP_URL ||
        "https://play.google.com",
    ).trim();

    const attachments = [];
    let hasIosQr = false;
    let hasAndroidQr = false;
    try {
      const [iosBuf, androidBuf] = await Promise.all([
        QRCode.toBuffer(resolvedIosUrl, {
          type: "png",
          width: 168,
          margin: 1,
          color: { dark: "#111827", light: "#FFFFFF" },
        }),
        QRCode.toBuffer(resolvedAndroidUrl, {
          type: "png",
          width: 168,
          margin: 1,
          color: { dark: "#111827", light: "#FFFFFF" },
        }),
      ]);
      attachments.push(
        {
          filename: "picare-ios-qr.png",
          content: iosBuf,
          cid: "picare-office-qr-ios",
          contentType: "image/png",
        },
        {
          filename: "picare-android-qr.png",
          content: androidBuf,
          cid: "picare-office-qr-android",
          contentType: "image/png",
        },
      );
      hasIosQr = true;
      hasAndroidQr = true;
    } catch (qrErr) {
      console.warn(
        "[MAIL] Could not generate office app QR buffers:",
        qrErr.message,
      );
    }

    const subject = "Lời mời tham gia Picare Office";
    const year = new Date().getFullYear();
    const preheader = `${companyName} mời Anh/Chị thiết lập hồ sơ và tham gia Picare Office bằng mã khóa kích hoạt.`;
    const footer = `© ${year} Picare Office — Bảo lưu mọi quyền. Đây là email tự động, vui lòng không trả lời email này.`;

    const qrBlockHtml =
      hasIosQr && hasAndroidQr
        ? [
            '<table role="presentation" style="width:100%;border-collapse:collapse;margin:16px 0 22px">',
            "<tr>",
            '<td style="width:50%;padding:12px;text-align:center;border:1px solid #e4e4e7;border-radius:10px">',
            '<img src="cid:picare-office-qr-ios" alt="QR Tải ứng dụng Picare Office trên iOS" width="132" height="132" style="display:block;margin:0 auto 8px;border:0" />',
            '<div style="font-size:13px;font-weight:500;color:#111827">Tải ứng dụng iOS</div>',
            `<a href="${escape(resolvedIosUrl)}" style="font-size:12px;color:#52525b;text-decoration:underline">App Store</a>`,
            "</td>",
            '<td style="width:12px"></td>',
            '<td style="width:50%;padding:12px;text-align:center;border:1px solid #e4e4e7;border-radius:10px">',
            '<img src="cid:picare-office-qr-android" alt="QR Tải ứng dụng Picare Office trên Android" width="132" height="132" style="display:block;margin:0 auto 8px;border:0" />',
            '<div style="font-size:13px;font-weight:500;color:#111827">Tải ứng dụng Android</div>',
            `<a href="${escape(resolvedAndroidUrl)}" style="font-size:12px;color:#52525b;text-decoration:underline">Google Play</a>`,
            "</td>",
            "</tr>",
            "</table>",
          ].join("")
        : "";

    const joinKeyBlockHtml = displayJoinKey
      ? [
          '<p style="margin:0 0 10px">Sau khi mở ứng dụng, Anh/Chị vui lòng chọn mục <span style="color:#111827">Nhân viên mới / Thực tập sinh</span> và dán mã khóa bảo mật bên dưới (chưa cần đăng nhập trước):</p>',
          `<div style="margin:0 0 22px;padding:14px 16px;background-color:#f4f4f5;border:1px solid #d4d4d8;border-radius:10px;font-family:'SFMono-Regular',Consolas,'Liberation Mono',Menlo,monospace;font-size:13px;line-height:1.55;color:#111827;word-break:break-all;user-select:all;-webkit-user-select:all">${escape(displayJoinKey)}</div>`,
        ].join("")
      : "";

    // Flat minimalist editorial layout 1-to-1 with sendInternInvitationMail:
    // single white column, hairline rules, zero letter-spacing, zero bold, zero box-shadow, zero dot UI.
    const html = [
      '<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>',
      '<body style="margin:0;padding:0;background-color:#ffffff;color:#18181b">',
      `<div style="display:none;font-size:1px;line-height:1px;max-height:0;max-width:0;opacity:0;overflow:hidden;mso-hide:all">${escape(preheader)}</div>`,
      "<div style=\"max-width:580px;margin:0 auto;padding:36px 24px;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;font-size:14.5px;line-height:1.68;color:#3f3f46\">",
      '<div style="padding-bottom:16px;margin-bottom:26px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:500;color:#111827">Picare Việt Nam · Picare Office</div>',
      `<h1 style="margin:0 0 18px;font-size:21px;font-weight:500;line-height:1.35;color:#111827">${escape(subject)}</h1>`,
      `<p style="margin:0 0 14px">Kính gửi Anh/Chị <span style="color:#111827">${escape(recipientName)}</span>,</p>`,
      `<p style="margin:0 0 18px"><span style="color:#111827">${escape(companyName)}</span> trân trọng mời Anh/Chị tham gia hệ thống Picare Office để hoàn tất thiết lập hồ sơ nhân sự và phối hợp công việc trong đơn vị.</p>`,
      '<table role="presentation" style="width:100%;border-collapse:collapse;margin:0 0 22px;border-top:1px solid #e5e7eb;border-bottom:1px solid #e5e7eb;font-size:13.5px">',
      "<tr>",
      '<td style="padding:10px 0;color:#71717a;width:38%">Đơn vị</td>',
      `<td style="padding:10px 0;text-align:right;color:#111827">${escape(companyName)}</td>`,
      "</tr>",
      departmentName
        ? `<tr><td style="padding:10px 0;color:#71717a;border-top:1px solid #f4f4f5">Phòng ban</td><td style="padding:10px 0;text-align:right;color:#111827;border-top:1px solid #f4f4f5">${escape(departmentName)}</td></tr>`
        : "",
      position
        ? `<tr><td style="padding:10px 0;color:#71717a;border-top:1px solid #f4f4f5">Vị trí</td><td style="padding:10px 0;text-align:right;color:#111827;border-top:1px solid #f4f4f5">${escape(position)}</td></tr>`
        : "",
      inviterName
        ? `<tr><td style="padding:10px 0;color:#71717a;border-top:1px solid #f4f4f5">Người gửi lời mời</td><td style="padding:10px 0;text-align:right;color:#111827;border-top:1px solid #f4f4f5">${escape(inviterName)}</td></tr>`
        : "",
      "<tr>",
      '<td style="padding:10px 0;color:#71717a;border-top:1px solid #f4f4f5">Tài khoản đăng nhập</td>',
      `<td style="padding:10px 0;text-align:right;color:#111827;border-top:1px solid #f4f4f5">${escape(accountEmail)}</td>`,
      "</tr>",
      "<tr>",
      '<td style="padding:10px 0;color:#71717a;border-top:1px solid #f4f4f5">Thời hạn hiệu lực</td>',
      `<td style="padding:10px 0;text-align:right;color:#111827;border-top:1px solid #f4f4f5">03 ngày (đến ${escape(expires)})</td>`,
      "</tr>",
      "</table>",
      `<p style="margin:0 0 18px">Lời mời này được cấp riêng cho tài khoản <span style="color:#111827">${escape(accountEmail)}</span>. Anh/Chị chỉ cần dán mã khóa kích hoạt vào ứng dụng Picare Office để hoàn tất thiết lập hồ sơ một lần duy nhất, sau đó đăng nhập bằng tài khoản trên.</p>`,
      '<p style="margin:0 0 8px">Để thiết lập trên điện thoại, vui lòng quét mã QR bên dưới để tải ứng dụng <span style="color:#111827">Picare Office</span> (iOS / Android):</p>',
      qrBlockHtml,
      joinKeyBlockHtml,
      '<table role="presentation" style="width:100%;border-collapse:collapse;margin:0 0 22px">',
      "<tr>",
      '<td style="padding:0 0 10px">',
      `<a href="${escape(mobileOpenUrl)}" style="display:block;width:100%;box-sizing:border-box;padding:13px 20px;background-color:#141416;color:#ffffff;text-decoration:none;text-align:center;font-size:14.5px;font-weight:500;border-radius:10px">Mở trên ứng dụng Picare Office</a>`,
      "</td>",
      "</tr>",
      "<tr>",
      '<td style="padding:0">',
      `<a href="${escape(webUrl)}" style="display:block;width:100%;box-sizing:border-box;padding:12px 20px;background-color:#ffffff;color:#141416;text-decoration:none;text-align:center;font-size:14.5px;font-weight:500;border:1px solid #d4d4d8;border-radius:10px">Thiết lập trên trình duyệt Web</a>`,
      "</td>",
      "</tr>",
      "</table>",
      `<p style="margin:0 0 14px;font-size:13px;line-height:1.65;color:#71717a">Mã khóa và liên kết có hiệu lực trong 03 ngày, đến ${escape(expires)} (giờ Việt Nam). Sau thời điểm này, Anh/Chị vui lòng liên hệ người quản lý để được gửi lại lời mời.</p>`,
      '<div style="padding-left:12px;border-left:2px solid #d4d4d8;font-size:12.5px;line-height:1.6;color:#71717a;margin:0 0 24px">Mã khóa này được mã hóa định danh riêng cho Anh/Chị và chỉ sử dụng một lần. Vui lòng không chia sẻ hoặc chuyển tiếp email này cho người khác.</div>',
      '<p style="margin:0 0 24px;color:#18181b">Trân trọng,<br><span style="color:#111827">Bộ phận Nhân sự — Picare Office</span></p>',
      `<div style="padding-top:18px;border-top:1px solid #e5e7eb;font-size:12px;line-height:1.6;color:#a1a1aa">${escape(footer)}</div>`,
      "</div></body></html>",
    ].join("");

    const text = [
      `Kính gửi Anh/Chị ${recipientName},`,
      `${companyName} trân trọng mời Anh/Chị tham gia hệ thống Picare Office để hoàn tất thiết lập hồ sơ nhân sự và phối hợp công việc trong đơn vị.`,
      departmentName ? `Phòng ban: ${departmentName}` : "",
      position ? `Vị trí: ${position}` : "",
      inviterName ? `Người gửi lời mời: ${inviterName}` : "",
      `Tài khoản đăng nhập: ${accountEmail}`,
      `Lời mời này được cấp riêng cho tài khoản ${accountEmail}. Anh/Chị vui lòng mở ứng dụng Picare Office, chọn mục Nhân viên mới / Thực tập sinh và dán mã khóa bên dưới để hoàn tất thiết lập hồ sơ (chưa cần đăng nhập trước), sau đó đăng nhập vào hệ thống.`,
      displayJoinKey
        ? `Mã khóa kích hoạt (chỉ sử dụng một lần):\n${displayJoinKey}`
        : "",
      `Mở trên ứng dụng Picare Office: ${mobileOpenUrl}`,
      `Liên kết trực tiếp ứng dụng di động: ${mobileAppDeepLink}`,
      `Thiết lập trên trình duyệt Web: ${webUrl}`,
      `Tải ứng dụng Picare Office:\n- iOS: ${resolvedIosUrl}\n- Android: ${resolvedAndroidUrl}`,
      `Mã khóa và liên kết có hiệu lực trong 03 ngày, đến ${expires} (giờ Việt Nam). Sau thời điểm này, Anh/Chị vui lòng liên hệ người quản lý để được gửi lại lời mời.`,
      "Để bảo mật tài khoản, vui lòng không chia sẻ hoặc chuyển tiếp mã khóa hoặc liên kết này cho người khác.",
      "Trân trọng,\nBộ phận Nhân sự — Picare Office",
      footer,
    ]
      .filter(Boolean)
      .join("\n\n");

    return this.sendMail({
      to,
      subject,
      html,
      text,
      attachments,
      sender: "office",
    });
  }

  static _formatIcsUtc(dateValue) {
    const d = new Date(dateValue);
    return d.toISOString().replace(/[-:]/g, "").replace(/\.\d{3}Z$/, "Z");
  }

  static _escapeIcsText(value) {
    return String(value ?? "")
      .replace(/\\/g, "\\\\")
      .replace(/\n/g, "\\n")
      .replace(/,/g, "\\,")
      .replace(/;/g, "\\;");
  }

  static async sendInterviewInvitationMail({
    to,
    candidateName,
    positionTitle,
    departmentName = "",
    levelLabel = "",
    scheduledStartAt,
    expiresAt,
    durationMinutes = 90,
    accessKey,
    webJoinUrl = "",
    iosAppUrl = "",
    androidAppUrl = "",
    introNote = "",
    sessionCode = "",
  }) {
    const QRCode = require("qrcode");
    const escape = this.escapeHtml;

    const startDate = new Date(scheduledStartAt);
    const endDate = new Date(expiresAt);
    const safeDuration = Math.max(15, Number(durationMinutes) || 90);
    const hours = Math.floor(safeDuration / 60);
    const mins = safeDuration % 60;
    const durationLabel =
      hours > 0 && mins > 0
        ? `${hours} tiếng ${mins} phút`
        : hours > 0
          ? `${hours} tiếng`
          : `${mins} phút`;

    const dateFmt = new Intl.DateTimeFormat("vi-VN", {
      timeZone: "Asia/Ho_Chi_Minh",
      weekday: "long",
      day: "2-digit",
      month: "2-digit",
      year: "numeric",
    });
    const timeFmt = new Intl.DateTimeFormat("vi-VN", {
      timeZone: "Asia/Ho_Chi_Minh",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });

    const dateText = dateFmt.format(startDate);
    const startTimeText = timeFmt.format(startDate);
    const endTimeText = timeFmt.format(endDate);

    const resolvedIosUrl =
      String(iosAppUrl || process.env.MOBILE_IOS_APP_URL || "https://apps.apple.com").trim();
    const resolvedAndroidUrl =
      String(androidAppUrl || process.env.MOBILE_ANDROID_APP_URL || "https://play.google.com").trim();
    const cleanWebUrl = String(webJoinUrl || "").trim();

    const attachments = [];
    let hasIosQr = false;
    let hasAndroidQr = false;
    try {
      const [iosBuf, androidBuf] = await Promise.all([
        QRCode.toBuffer(resolvedIosUrl, {
          type: "png",
          width: 168,
          margin: 1,
          color: { dark: "#111827", light: "#FFFFFF" },
        }),
        QRCode.toBuffer(resolvedAndroidUrl, {
          type: "png",
          width: 168,
          margin: 1,
          color: { dark: "#111827", light: "#FFFFFF" },
        }),
      ]);
      attachments.push(
        {
          filename: "picare-ios-qr.png",
          content: iosBuf,
          cid: "picare-qr-ios",
          contentType: "image/png",
        },
        {
          filename: "picare-android-qr.png",
          content: androidBuf,
          cid: "picare-qr-android",
          contentType: "image/png",
        },
      );
      hasIosQr = true;
      hasAndroidQr = true;
    } catch (qrErr) {
      console.warn("[MAIL] Could not generate interview app QR buffers:", qrErr.message);
    }

    // Standard RFC 5545 calendar invite (.ics) so candidate saves the slot in 1 click
    const icsDescription = [
      `Thư mời phỏng vấn vị trí ${positionTitle} tại Công ty Picare Việt Nam.`,
      `Mã khóa phỏng vấn (dán tại mục "Bạn là ứng viên phỏng vấn?" trên ứng dụng Picare Office): ${accessKey}`,
      cleanWebUrl ? `Liên kết trình duyệt Web: ${cleanWebUrl}` : "",
      `Lưu ý: Vui lòng tham gia đúng giờ. Sau ${endTimeText} (giờ Việt Nam), phòng phỏng vấn sẽ tự động đóng.`,
    ]
      .filter(Boolean)
      .join("\n");

    const icsContent = [
      "BEGIN:VCALENDAR",
      "VERSION:2.0",
      "PRODID:-//Picare Viet Nam//Recruitment Interview//VI",
      "CALSCALE:GREGORIAN",
      "METHOD:REQUEST",
      "BEGIN:VEVENT",
      `UID:${sessionCode || crypto.randomUUID()}@picare.vn`,
      `DTSTAMP:${this._formatIcsUtc(new Date())}`,
      `DTSTART:${this._formatIcsUtc(startDate)}`,
      `DTEND:${this._formatIcsUtc(endDate)}`,
      `SUMMARY:${this._escapeIcsText(`Phỏng vấn Picare Việt Nam — ${positionTitle}`)}`,
      `DESCRIPTION:${this._escapeIcsText(icsDescription)}`,
      `LOCATION:${this._escapeIcsText(cleanWebUrl || "Ứng dụng Picare Office")}`,
      "STATUS:CONFIRMED",
      "END:VEVENT",
      "END:VCALENDAR",
    ].join("\r\n");

    attachments.push({
      filename: "phong-van-picare.ics",
      content: Buffer.from(icsContent, "utf8"),
      contentType: "text/calendar; charset=utf-8; method=REQUEST",
    });

    const subject = "Thư mời phỏng vấn công ty Picare Việt Nam";
    const year = new Date().getFullYear();
    const preheader = `Picare Việt Nam mời ${candidateName} tham gia phỏng vấn vị trí ${positionTitle} lúc ${startTimeText} ngày ${dateText}.`;
    const footer = `© ${year} Công ty TNHH Picare Việt Nam — Đây là email tự động từ hệ thống Tuyển dụng Picare Office.`;

    const qrBlockHtml =
      hasIosQr && hasAndroidQr
        ? [
            '<table role="presentation" style="width:100%;border-collapse:collapse;margin:16px 0 22px">',
            "<tr>",
            '<td style="width:50%;padding:12px;text-align:center;border:1px solid #e4e4e7;border-radius:10px">',
            '<img src="cid:picare-qr-ios" alt="QR Tải ứng dụng Picare Office trên iOS" width="132" height="132" style="display:block;margin:0 auto 8px;border:0" />',
            '<div style="font-size:13px;font-weight:600;color:#111827">Tải ứng dụng iOS</div>',
            `<a href="${escape(resolvedIosUrl)}" style="font-size:12px;color:#52525b;text-decoration:underline">App Store</a>`,
            "</td>",
            '<td style="width:12px"></td>',
            '<td style="width:50%;padding:12px;text-align:center;border:1px solid #e4e4e7;border-radius:10px">',
            '<img src="cid:picare-qr-android" alt="QR Tải ứng dụng Picare Office trên Android" width="132" height="132" style="display:block;margin:0 auto 8px;border:0" />',
            '<div style="font-size:13px;font-weight:600;color:#111827">Tải ứng dụng Android</div>',
            `<a href="${escape(resolvedAndroidUrl)}" style="font-size:12px;color:#52525b;text-decoration:underline">Google Play</a>`,
            "</td>",
            "</tr>",
            "</table>",
          ].join("")
        : "";

    const webCtaHtml = cleanWebUrl
      ? [
          '<table role="presentation" style="width:100%;border-collapse:collapse;margin:0 0 20px">',
          "<tr><td>",
          `<a href="${escape(cleanWebUrl)}" style="display:block;width:100%;box-sizing:border-box;padding:13px 20px;background-color:#141416;color:#ffffff;text-decoration:none;text-align:center;font-size:14.5px;font-weight:600;border-radius:10px">Tham gia phỏng vấn qua trình duyệt Web</a>`,
          "</td></tr>",
          "</table>",
        ].join("")
      : "";

    const html = [
      '<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>',
      '<body style="margin:0;padding:0;background-color:#ffffff;color:#18181b">',
      `<div style="display:none;font-size:1px;line-height:1px;max-height:0;max-width:0;opacity:0;overflow:hidden;mso-hide:all">${escape(preheader)}</div>`,
      "<div style=\"max-width:580px;margin:0 auto;padding:36px 24px;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;font-size:14.5px;line-height:1.68;color:#3f3f46\">",
      '<div style="padding-bottom:16px;margin-bottom:26px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:600;color:#111827">Picare Việt Nam · Tuyển dụng</div>',
      `<h1 style="margin:0 0 18px;font-size:21px;font-weight:600;line-height:1.35;color:#111827">${escape(subject)}</h1>`,
      `<p style="margin:0 0 14px">Xin chào <span style="font-weight:600;color:#111827">${escape(candidateName)}</span>,</p>`,
      `<p style="margin:0 0 14px">Cảm ơn bạn đã quan tâm và ứng tuyển tại <span style="font-weight:600;color:#111827">Công ty Picare Việt Nam</span>. Qua quá trình đánh giá hồ sơ, bộ phận Nhân sự trân trọng mời bạn tham gia buổi phỏng vấn trực tuyến cho vị trí <span style="font-weight:600;color:#111827">${escape(positionTitle)}</span>.</p>`,
      introNote
        ? `<p style="margin:0 0 16px;padding:12px 14px;background-color:#fafafa;border-left:3px solid #141416;color:#27272a">${escape(introNote)}</p>`
        : "",
      '<table role="presentation" style="width:100%;border-collapse:collapse;margin:0 0 22px;border-top:1px solid #e5e7eb;border-bottom:1px solid #e5e7eb;font-size:13.5px">',
      "<tr>",
      '<td style="padding:10px 0;color:#71717a;width:36%">Vị trí ứng tuyển</td>',
      `<td style="padding:10px 0;text-align:right;font-weight:600;color:#111827">${escape(positionTitle)}</td>`,
      "</tr>",
      departmentName
        ? `<tr><td style="padding:10px 0;color:#71717a;border-top:1px solid #f4f4f5">Phòng ban</td><td style="padding:10px 0;text-align:right;font-weight:600;color:#111827;border-top:1px solid #f4f4f5">${escape(departmentName)}</td></tr>`
        : "",
      levelLabel
        ? `<tr><td style="padding:10px 0;color:#71717a;border-top:1px solid #f4f4f5">Cấp bậc</td><td style="padding:10px 0;text-align:right;color:#111827;border-top:1px solid #f4f4f5">${escape(levelLabel)}</td></tr>`
        : "",
      "<tr>",
      '<td style="padding:10px 0;color:#71717a;border-top:1px solid #f4f4f5">Thời gian phỏng vấn</td>',
      `<td style="padding:10px 0;text-align:right;font-weight:600;color:#111827;border-top:1px solid #f4f4f5">${escape(startTimeText)} – ${escape(endTimeText)} · ${escape(dateText)}</td>`,
      "</tr>",
      "<tr>",
      '<td style="padding:10px 0;color:#71717a;border-top:1px solid #f4f4f5">Thời lượng dự kiến</td>',
      `<td style="padding:10px 0;text-align:right;color:#111827;border-top:1px solid #f4f4f5">${escape(durationLabel)} (giờ Việt Nam)</td>`,
      "</tr>",
      "</table>",
      `<p style="margin:0 0 18px">Phòng phỏng vấn sẽ mở đúng vào lúc <span style="font-weight:600;color:#111827">${escape(startTimeText)}</span> ngày <span style="font-weight:600;color:#111827">${escape(dateText)}</span> (bạn có thể kết nối sớm trước 5 phút để kiểm tra camera và micro). Vui lòng tham gia đúng giờ — sau thời điểm kết thúc (<span style="font-weight:600;color:#b91c1c">${escape(endTimeText)}</span>), phòng sẽ tự động đóng và không thể truy cập được nữa.</p>`,
      webCtaHtml,
      '<p style="margin:0 0 8px">Để tham gia trên điện thoại, vui lòng quét mã QR bên dưới để tải ứng dụng <span style="font-weight:600;color:#111827">Picare Office</span> (iOS / Android):</p>',
      qrBlockHtml,
      '<p style="margin:0 0 10px">Sau khi mở ứng dụng, bạn vui lòng chọn mục <strong>Bạn là ứng viên phỏng vấn?</strong> và dán mã khóa bảo mật riêng của bạn bên dưới:</p>',
      `<div style="margin:0 0 22px;padding:14px 16px;background-color:#f4f4f5;border:1px solid #d4d4d8;border-radius:10px;font-family:'SFMono-Regular',Consolas,'Liberation Mono',Menlo,monospace;font-size:13px;line-height:1.55;color:#111827;word-break:break-all;letter-spacing:0.2px">${escape(accessKey)}</div>`,
      '<div style="padding-left:12px;border-left:2px solid #d4d4d8;font-size:12.5px;line-height:1.6;color:#71717a;margin:0 0 24px">Mã khóa này được mã hóa định danh riêng cho bạn và chỉ có hiệu lực cho phiên phỏng vấn này. Vui lòng không chia sẻ mã cho người khác.</div>',
      '<p style="margin:0 0 24px;color:#18181b">Chúc bạn có một buổi phỏng vấn thật tự tin và thuận lợi!<br><span style="font-weight:600;color:#111827">Bộ phận Nhân sự — Picare Việt Nam</span></p>',
      `<div style="padding-top:18px;border-top:1px solid #e5e7eb;font-size:12px;line-height:1.6;color:#a1a1aa">${escape(footer)}</div>`,
      "</div></body></html>",
    ].join("");

    const text = [
      subject,
      `Xin chào ${candidateName},`,
      `Cảm ơn bạn đã ứng tuyển tại Công ty Picare Việt Nam. Bộ phận Nhân sự trân trọng mời bạn tham gia buổi phỏng vấn vị trí: ${positionTitle}${departmentName ? ` (${departmentName})` : ""}.`,
      introNote ? `Lời nhắn từ HR: ${introNote}` : "",
      `Thời gian phỏng vấn: ${startTimeText} – ${endTimeText} ngày ${dateText} (thời lượng ${durationLabel}, giờ Việt Nam).`,
      `Vui lòng tham gia đúng giờ. Khi quá hạn (${endTimeText}), phòng phỏng vấn sẽ tự động đóng và không thể vào được nữa.`,
      cleanWebUrl ? `Tham gia qua trình duyệt Web: ${cleanWebUrl}` : "",
      `Tải ứng dụng Picare Office:\n- iOS: ${resolvedIosUrl}\n- Android: ${resolvedAndroidUrl}`,
      `Đối với ứng dụng di động, vui lòng dán mã sau tại mục "Bạn là ứng viên phỏng vấn?":\n${accessKey}`,
      "Mã khóa này được mã hóa riêng cho bạn, vui lòng không chia sẻ cho người khác.",
      "Trân trọng,\nBộ phận Nhân sự — Picare Việt Nam",
      footer,
    ]
      .filter(Boolean)
      .join("\n\n");

    return this.sendMail({
      to,
      subject,
      html,
      text,
      attachments,
      sender: "office",
    });
  }

  static async sendLicenseActivationMail({
    to,
    cc,
    bcc,
    subject,
    title,
    intro,
    bodyLines = [],
    clientUrl,
    softwareId,
    licenseKey,
    footer,
    replyTo,
    smtpUser,
    mailFrom,
    mailFromName,
  }) {
    const escape = this.escapeHtml;
    const safeLines = bodyLines.filter(Boolean);
    const html = [
      '<div style="font-family:Arial,sans-serif;line-height:1.6;color:#111827;max-width:680px">',
      `<h2 style="margin:0 0 16px">${escape(title || "Kích hoạt bản quyền phần mềm")}</h2>`,
      `<p style="margin:0 0 16px">${escape(intro || "Thông tin kích hoạt và truy cập phần mềm của Quý khách như sau:")}</p>`,
      ...safeLines.map(
        (line) => `<p style="margin:0 0 12px">${escape(line)}</p>`,
      ),
      '<div style="margin:20px 0;padding:16px;border:1px solid #e5e7eb;border-radius:8px;background:#f9fafb">',
      `<p style="margin:0 0 10px">ID phần mềm: <strong>${escape(softwareId)}</strong></p>`,
      `<p style="margin:0 0 10px">Key kích hoạt: <strong>${escape(licenseKey)}</strong></p>`,
      `<p style="margin:0">Đường dẫn phần mềm: <a href="${escape(clientUrl)}" style="color:#2563eb;text-decoration:underline">${escape(clientUrl)}</a></p>`,
      "</div>",
      '<p style="margin:16px 0 0">Vui lòng truy cập đường dẫn trên và sử dụng ID phần mềm cùng key kích hoạt khi hệ thống yêu cầu.</p>',
      footer
        ? `<p style="margin:24px 0 0;color:#6b7280;font-size:13px">${escape(footer)}</p>`
        : "",
      "</div>",
    ].join("");
    const text = [
      title || "Kích hoạt bản quyền phần mềm",
      intro || "Thông tin kích hoạt và truy cập phần mềm:",
      ...safeLines,
      `ID phần mềm: ${softwareId}`,
      `Key kích hoạt: ${licenseKey}`,
      `Đường dẫn phần mềm: ${clientUrl}`,
      footer,
    ]
      .filter(Boolean)
      .join("\n\n");

    return this.sendMail({
      to,
      cc,
      bcc,
      subject,
      text,
      html,
      replyTo,
      sender: "license",
      smtpUser,
      mailFrom,
      mailFromName,
    });
  }

  /**
   * Gửi thư mời Thực tập sinh tham gia Picare Office (Công ty TNHH Picare Việt Nam).
   * Chuẩn hoá theo bố cục tối giản đơn sắc của template thư mời phỏng vấn & Picare Office:
   * nền trắng phẳng, kẻ mảnh, không tracking (letter-spacing), không màu mè, không chữ bold.
   */
  static async sendInternInvitationMail({
    to,
    recipientName,
    departmentName,
    position = "",
    inviterName = "",
    accountEmail,
    tempPassword,
    encryptedJoinKey,
    startDate = "",
    endDate = "",
    expiresAt,
    actionUrl = "",
    iosAppUrl = "",
    androidAppUrl = "",
  }) {
    const QRCode = require("qrcode");
    const escape = this.escapeHtml;
    const formatDateOnly = (iso) => {
      if (!iso) return "";
      const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso));
      return m ? `${m[3]}/${m[2]}/${m[1]}` : String(iso);
    };
    const expiresText = new Intl.DateTimeFormat("vi-VN", {
      timeZone: "Asia/Ho_Chi_Minh",
      dateStyle: "long",
      timeStyle: "short",
    }).format(new Date(expiresAt));
    const internshipRange =
      startDate && endDate
        ? `${formatDateOnly(startDate)} – ${formatDateOnly(endDate)}`
        : startDate
          ? `Từ ${formatDateOnly(startDate)}`
          : "";

    const resolvedIosUrl = String(
      iosAppUrl || process.env.MOBILE_IOS_APP_URL || "https://apps.apple.com",
    ).trim();
    const resolvedAndroidUrl = String(
      androidAppUrl ||
        process.env.MOBILE_ANDROID_APP_URL ||
        "https://play.google.com",
    ).trim();
    const cleanWebUrl = String(actionUrl || "").trim();

    const attachments = [];
    let hasIosQr = false;
    let hasAndroidQr = false;
    try {
      const [iosBuf, androidBuf] = await Promise.all([
        QRCode.toBuffer(resolvedIosUrl, {
          type: "png",
          width: 168,
          margin: 1,
          color: { dark: "#111827", light: "#FFFFFF" },
        }),
        QRCode.toBuffer(resolvedAndroidUrl, {
          type: "png",
          width: 168,
          margin: 1,
          color: { dark: "#111827", light: "#FFFFFF" },
        }),
      ]);
      attachments.push(
        {
          filename: "picare-ios-qr.png",
          content: iosBuf,
          cid: "picare-intern-qr-ios",
          contentType: "image/png",
        },
        {
          filename: "picare-android-qr.png",
          content: androidBuf,
          cid: "picare-intern-qr-android",
          contentType: "image/png",
        },
      );
      hasIosQr = true;
      hasAndroidQr = true;
    } catch (qrErr) {
      console.warn(
        "[MAIL] Could not generate intern app QR buffers:",
        qrErr.message,
      );
    }

    const subject = "Thư mời tham gia Picare Office — Thực tập sinh";
    const year = new Date().getFullYear();
    const preheader = `Công ty TNHH Picare Việt Nam mời ${recipientName} kích hoạt tài khoản Thực tập sinh trên Picare Office (${departmentName}).`;
    const footer = `© ${year} Công ty TNHH Picare Việt Nam — Đây là email tự động từ hệ thống Picare Office, vui lòng không phản hồi.`;

    const qrBlockHtml =
      hasIosQr && hasAndroidQr
        ? [
            '<table role="presentation" style="width:100%;border-collapse:collapse;margin:16px 0 22px">',
            "<tr>",
            '<td style="width:50%;padding:12px;text-align:center;border:1px solid #e4e4e7;border-radius:10px">',
            '<img src="cid:picare-intern-qr-ios" alt="QR Tải ứng dụng Picare Office trên iOS" width="132" height="132" style="display:block;margin:0 auto 8px;border:0" />',
            '<div style="font-size:13px;font-weight:500;color:#111827">Tải ứng dụng iOS</div>',
            `<a href="${escape(resolvedIosUrl)}" style="font-size:12px;color:#52525b;text-decoration:underline">App Store</a>`,
            "</td>",
            '<td style="width:12px"></td>',
            '<td style="width:50%;padding:12px;text-align:center;border:1px solid #e4e4e7;border-radius:10px">',
            '<img src="cid:picare-intern-qr-android" alt="QR Tải ứng dụng Picare Office trên Android" width="132" height="132" style="display:block;margin:0 auto 8px;border:0" />',
            '<div style="font-size:13px;font-weight:500;color:#111827">Tải ứng dụng Android</div>',
            `<a href="${escape(resolvedAndroidUrl)}" style="font-size:12px;color:#52525b;text-decoration:underline">Google Play</a>`,
            "</td>",
            "</tr>",
            "</table>",
          ].join("")
        : "";

    const webCtaHtml = cleanWebUrl
      ? [
          '<table role="presentation" style="width:100%;border-collapse:collapse;margin:0 0 20px">',
          "<tr><td>",
          `<a href="${escape(cleanWebUrl)}" style="display:block;width:100%;box-sizing:border-box;padding:13px 20px;background-color:#141416;color:#ffffff;text-decoration:none;text-align:center;font-size:14.5px;font-weight:500;border-radius:10px">Thiết lập tài khoản trên trình duyệt Web</a>`,
          "</td></tr>",
          "</table>",
        ].join("")
      : "";

    const html = [
      '<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>',
      '<body style="margin:0;padding:0;background-color:#ffffff;color:#18181b">',
      `<div style="display:none;font-size:1px;line-height:1px;max-height:0;max-width:0;opacity:0;overflow:hidden;mso-hide:all">${escape(preheader)}</div>`,
      "<div style=\"max-width:580px;margin:0 auto;padding:36px 24px;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;font-size:14.5px;line-height:1.68;color:#3f3f46\">",
      '<div style="padding-bottom:16px;margin-bottom:26px;border-bottom:1px solid #e5e7eb;font-size:14px;font-weight:500;color:#111827">Picare Việt Nam · Picare Office</div>',
      `<h1 style="margin:0 0 18px;font-size:21px;font-weight:500;line-height:1.35;color:#111827">${escape(subject)}</h1>`,
      `<p style="margin:0 0 14px">Xin chào <span style="color:#111827">${escape(recipientName)}</span>,</p>`,
      '<p style="margin:0 0 18px">Chào mừng bạn gia nhập kỳ thực tập tại <span style="color:#111827">Công ty TNHH Picare Việt Nam</span>. Bộ phận Nhân sự gửi bạn thông tin tài khoản và mã khóa bảo mật để kích hoạt sử dụng hệ thống Picare Office.</p>',
      '<table role="presentation" style="width:100%;border-collapse:collapse;margin:0 0 22px;border-top:1px solid #e5e7eb;border-bottom:1px solid #e5e7eb;font-size:13.5px">',
      "<tr>",
      '<td style="padding:10px 0;color:#71717a;width:38%">Đơn vị</td>',
      '<td style="padding:10px 0;text-align:right;color:#111827">Công ty TNHH Picare Việt Nam</td>',
      "</tr>",
      "<tr>",
      '<td style="padding:10px 0;color:#71717a;border-top:1px solid #f4f4f5">Phòng ban</td>',
      `<td style="padding:10px 0;text-align:right;color:#111827;border-top:1px solid #f4f4f5">${escape(departmentName)}</td>`,
      "</tr>",
      position
        ? `<tr><td style="padding:10px 0;color:#71717a;border-top:1px solid #f4f4f5">Vị trí thực tập</td><td style="padding:10px 0;text-align:right;color:#111827;border-top:1px solid #f4f4f5">${escape(position)}</td></tr>`
        : "",
      internshipRange
        ? `<tr><td style="padding:10px 0;color:#71717a;border-top:1px solid #f4f4f5">Thời gian thực tập</td><td style="padding:10px 0;text-align:right;color:#111827;border-top:1px solid #f4f4f5">${escape(internshipRange)}</td></tr>`
        : "",
      inviterName
        ? `<tr><td style="padding:10px 0;color:#71717a;border-top:1px solid #f4f4f5">Người gửi lời mời</td><td style="padding:10px 0;text-align:right;color:#111827;border-top:1px solid #f4f4f5">${escape(inviterName)}</td></tr>`
        : "",
      "<tr>",
      '<td style="padding:10px 0;color:#71717a;border-top:1px solid #f4f4f5">Email đăng nhập</td>',
      `<td style="padding:10px 0;text-align:right;color:#111827;border-top:1px solid #f4f4f5">${escape(accountEmail)}</td>`,
      "</tr>",
      "<tr>",
      '<td style="padding:10px 0;color:#71717a;border-top:1px solid #f4f4f5">Mật khẩu khởi tạo</td>',
      `<td style="padding:10px 0;text-align:right;font-family:'SFMono-Regular',Consolas,'Liberation Mono',Menlo,monospace;color:#111827;border-top:1px solid #f4f4f5;user-select:all;-webkit-user-select:all">${escape(tempPassword)}</td>`,
      "</tr>",
      "<tr>",
      '<td style="padding:10px 0;color:#71717a;border-top:1px solid #f4f4f5">Thời hạn kích hoạt</td>',
      `<td style="padding:10px 0;text-align:right;color:#111827;border-top:1px solid #f4f4f5">Đến ${escape(expiresText)}</td>`,
      "</tr>",
      "</table>",
      '<p style="margin:0 0 18px">Bạn chưa thể đăng nhập trực tiếp bằng email và mật khẩu khởi tạo ở trên trước khi hoàn tất bước kích hoạt. Sau khi đặt lại mật khẩu mới, ký chữ ký cá nhân và xác nhận Nội quy Bảo mật Thông tin, bạn mới có thể đăng nhập vào Picare Office bình thường.</p>',
      webCtaHtml,
      '<p style="margin:0 0 8px">Để kích hoạt trên điện thoại, vui lòng quét mã QR bên dưới để tải ứng dụng <span style="color:#111827">Picare Office</span> (iOS / Android):</p>',
      qrBlockHtml,
      '<p style="margin:0 0 10px">Sau khi mở ứng dụng, vui lòng chọn mục <span style="color:#111827">Nhân viên mới / Thực tập sinh</span> và dán mã khóa bảo mật riêng của bạn bên dưới:</p>',
      `<div style="margin:0 0 22px;padding:14px 16px;background-color:#f4f4f5;border:1px solid #d4d4d8;border-radius:10px;font-family:'SFMono-Regular',Consolas,'Liberation Mono',Menlo,monospace;font-size:13px;line-height:1.55;color:#111827;word-break:break-all;user-select:all;-webkit-user-select:all">${escape(encryptedJoinKey)}</div>`,
      `<div style="padding-left:12px;border-left:2px solid #d4d4d8;font-size:12.5px;line-height:1.6;color:#71717a;margin:0 0 24px">Mã khóa này được mã hóa định danh riêng cho bạn, chỉ sử dụng một lần và có hiệu lực đến ${escape(expiresText)} (giờ Việt Nam). Vui lòng không chia sẻ mã khóa hoặc mật khẩu khởi tạo cho người khác.</div>`,
      '<p style="margin:0 0 24px;color:#18181b">Chúc bạn có một kỳ thực tập thật nhiều trải nghiệm và ý nghĩa!<br><span style="color:#111827">Bộ phận Nhân sự — Picare Việt Nam</span></p>',
      `<div style="padding-top:18px;border-top:1px solid #e5e7eb;font-size:12px;line-height:1.6;color:#a1a1aa">${escape(footer)}</div>`,
      "</div></body></html>",
    ].join("");

    const text = [
      subject,
      `Xin chào ${recipientName},`,
      `Chào mừng bạn gia nhập kỳ thực tập tại Công ty TNHH Picare Việt Nam (Phòng ban: ${departmentName}${position ? `, Vị trí: ${position}` : ""}).`,
      internshipRange ? `Thời gian thực tập: ${internshipRange}` : "",
      inviterName ? `Người gửi lời mời: ${inviterName}` : "",
      `Email đăng nhập: ${accountEmail}`,
      `Mật khẩu khởi tạo: ${tempPassword}`,
      `Thời hạn kích hoạt: Đến ${expiresText} (giờ Việt Nam)`,
      "Lưu ý: Bạn chưa thể đăng nhập trực tiếp bằng email và mật khẩu khởi tạo khi chưa hoàn tất bước kích hoạt. Vui lòng mở ứng dụng Picare Office, chọn mục Nhân viên mới / Thực tập sinh và dán mã khóa bên dưới để đặt lại mật khẩu mới, tạo chữ ký cá nhân và xác nhận Nội quy Bảo mật Thông tin.",
      `Mã khóa kích hoạt (chỉ sử dụng một lần):\n${encryptedJoinKey}`,
      cleanWebUrl ? `Thiết lập qua trình duyệt Web: ${cleanWebUrl}` : "",
      `Tải ứng dụng Picare Office:\n- iOS: ${resolvedIosUrl}\n- Android: ${resolvedAndroidUrl}`,
      "Trân trọng,\nBộ phận Nhân sự — Picare Việt Nam",
      footer,
    ]
      .filter(Boolean)
      .join("\n\n");

    return this.sendMail({
      to,
      subject,
      text,
      html,
      attachments,
      sender: "office",
    });
  }

  static resetTransporter() {
    for (const transporter of cachedTransporters.values()) {
      if (typeof transporter?.close === "function") {
        try {
          transporter.close();
        } catch {
          // ignore
        }
      }
    }
    cachedTransporters.clear();
  }
}

module.exports = MailService;
