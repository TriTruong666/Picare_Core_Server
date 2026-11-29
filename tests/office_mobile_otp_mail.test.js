"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");

const MailService = require("../src/services/mail.service");
const AuthController = require("../src/controllers/auth.controller");

test("AuthController.getClientApp normalizes x-client-app header", () => {
  assert.equal(
    AuthController.getClientApp({ headers: { "x-client-app": " Office-Mobile " } }),
    "office-mobile",
  );
  assert.equal(AuthController.getClientApp({ headers: {} }), "");
});

test("sendLoginVerificationMail uses AutoFill-ready flat editorial template for default clients too", async () => {
  const originalSendMail = MailService.sendMail;
  const captured = [];
  MailService.sendMail = async (payload) => {
    captured.push(payload);
    return { messageId: "default-1" };
  };

  try {
    await MailService.sendLoginVerificationMail({
      to: "user@picare.vn",
      code: "482951",
      expiresInMinutes: 5,
      ipAddress: "203.0.113.10",
    });

    assert.equal(captured.length, 1);
    assert.equal(captured[0].sender, "auth");
    assert.equal(
      captured[0].subject,
      "482951 là mã xác thực đăng nhập Picare",
    );
    assert.match(
      captured[0].text,
      /Mã xác thực OTP \(verification code\): 482951/,
    );
    assert.doesNotMatch(captured[0].html, /letter-spacing:\s*8px|box-shadow|•/);
    assert.match(captured[0].html, />482951<\/div>/);
  } finally {
    MailService.sendMail = originalSendMail;
  }
});

test("sendLoginVerificationMail uses Office Mobile AutoFill-optimized email when clientApp is office-mobile", async () => {
  const originalSendMail = MailService.sendMail;
  const originalDomain = process.env.OFFICE_MOBILE_OTP_AUTOFILL_DOMAIN;
  const captured = [];
  MailService.sendMail = async (payload) => {
    captured.push(payload);
    return { messageId: "office-mobile-1" };
  };

  try {
    delete process.env.OFFICE_MOBILE_OTP_AUTOFILL_DOMAIN;
    await MailService.sendLoginVerificationMail({
      to: "member@picare.vn",
      code: "739204",
      expiresInMinutes: 5,
      ipAddress: "203.0.113.20",
      clientApp: "office-mobile",
    });

    assert.equal(captured.length, 1);
    assert.equal(captured[0].sender, "auth");
    assert.equal(
      captured[0].subject,
      "739204 là mã xác thực đăng nhập Picare Office",
    );
    assert.match(
      captured[0].text,
      /Mã xác thực OTP \(verification code\): 739204/,
    );
    assert.doesNotMatch(captured[0].text, /@\S+\s+#739204/);
    assert.match(captured[0].html, />739204<\/div>/);
    assert.match(captured[0].html, /Picare Office/);
    assert.doesNotMatch(captured[0].html, /letter-spacing:\s*8px|box-shadow|•/);
  } finally {
    MailService.sendMail = originalSendMail;
    if (originalDomain === undefined) {
      delete process.env.OFFICE_MOBILE_OTP_AUTOFILL_DOMAIN;
    } else {
      process.env.OFFICE_MOBILE_OTP_AUTOFILL_DOMAIN = originalDomain;
    }
  }
});

test("sendPasswordResetMail uses Office Mobile AutoFill format and optional domain binding when configured", async () => {
  const originalSendMail = MailService.sendMail;
  const originalDomain = process.env.OFFICE_MOBILE_OTP_AUTOFILL_DOMAIN;
  const captured = [];
  MailService.sendMail = async (payload) => {
    captured.push(payload);
    return { messageId: "office-mobile-reset-1" };
  };

  try {
    process.env.OFFICE_MOBILE_OTP_AUTOFILL_DOMAIN = "https://office.picare.vn/";
    await MailService.sendPasswordResetMail({
      to: "member@picare.vn",
      code: "615928",
      expiresInMinutes: 5,
      ipAddress: "198.51.100.5",
      clientApp: "office-mobile",
    });

    assert.equal(captured.length, 1);
    assert.equal(
      captured[0].subject,
      "615928 là mã xác thực đổi mật khẩu Picare Office",
    );
    assert.match(
      captured[0].text,
      /Mã xác thực OTP \(verification code\): 615928/,
    );
    assert.ok(captured[0].text.endsWith("@office.picare.vn #615928"));
    assert.match(captured[0].html, />615928<\/div>/);
    assert.doesNotMatch(captured[0].html, /letter-spacing:\s*8px|box-shadow|•/);
  } finally {
    MailService.sendMail = originalSendMail;
    if (originalDomain === undefined) {
      delete process.env.OFFICE_MOBILE_OTP_AUTOFILL_DOMAIN;
    } else {
      process.env.OFFICE_MOBILE_OTP_AUTOFILL_DOMAIN = originalDomain;
    }
  }
});

test("dispatchLoginVerificationMail returns immediately without blocking on slow SMTP and drains in background", async () => {
  const originalSend = MailService.sendLoginVerificationMail;
  let delivered = false;

  MailService.sendLoginVerificationMail = async () => {
    await new Promise((resolve) => setTimeout(resolve, 120));
    delivered = true;
    return { messageId: "queued-1" };
  };

  try {
    const start = Date.now();
    const ticket = MailService.dispatchLoginVerificationMail({
      to: "member@picare.vn",
      code: "123456",
      expiresInMinutes: 5,
      ipAddress: "203.0.113.99",
      clientApp: "office-mobile",
    });
    const elapsedMs = Date.now() - start;

    assert.equal(ticket.queued, true);
    assert.ok(ticket.jobId);
    assert.equal(delivered, false);
    assert.ok(elapsedMs < 50, `Expected instant enqueue, got ${elapsedMs}ms`);

    await MailService.flushQueue();
    assert.equal(delivered, true);
  } finally {
    MailService.sendLoginVerificationMail = originalSend;
  }
});
