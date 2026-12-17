const { S3Client } = require("@aws-sdk/client-s3");
const appConfig = require("./app.config");

const { accessKeyId, secretAccessKey, region } = appConfig.s3;

if (!accessKeyId || !secretAccessKey || !region) {
  console.warn(
    "[S3]: Thiếu thông tin cấu hình AWS S3. Kiểm tra lại biến môi trường.",
  );
}

/**
 * AWS S3 Client (SDK v3)
 *
 * AWS SDK v3 >= 3.729 defaults `requestChecksumCalculation` to "WHEN_SUPPORTED",
 * which embeds `x-amz-checksum-crc32=AAAAAA==` (CRC32 of an empty body) into
 * presigned PutObject URLs and causes AWS S3 to reject every non-empty client
 * PUT upload with HTTP 400. Keeping "WHEN_REQUIRED" restores standard presigned
 * direct-to-S3 uploads for mobile and web clients.
 */
const s3Client = new S3Client({
  region,
  credentials: {
    accessKeyId,
    secretAccessKey,
  },
  requestChecksumCalculation: "WHEN_REQUIRED",
  responseChecksumValidation: "WHEN_REQUIRED",
});

module.exports = s3Client;
