const {
  PutObjectCommand,
  GetObjectCommand,
  DeleteObjectCommand,
  DeleteObjectsCommand,
  ListObjectsV2Command,
  HeadObjectCommand,
  CopyObjectCommand,
} = require("@aws-sdk/client-s3");
const { Upload } = require("@aws-sdk/lib-storage");
const { getSignedUrl } = require("@aws-sdk/s3-request-presigner");
const { Op } = require("sequelize");
const slugify = require("slugify");
const s3Client = require("../config/s3.config");
const appConfig = require("../config/app.config");
const S3Asset = require("../models/s3_asset.model");
const S3Folder = require("../models/s3_folder.model");
const { AssetVisibility } = require("../common/enum/s3_asset.enum");
const {
  BadRequestException,
  ForbiddenException,
  NotFoundException,
} = require("../common/exceptions/BaseException");
const ErrorCodes = require("../common/exceptions/error_codes");
const { resolveMimeType } = require("../common/s3_upload.helper");
const fs = require("fs");
const path = require("path");
const { pipeline } = require("stream/promises");
const { execFile } = require("child_process");
const ffmpegPath = require("ffmpeg-static");
const { randomUUID, createHash } = require("crypto");
const redis = require("../config/redis.config");

const BUCKET = appConfig.s3.bucketName;
const REGION = appConfig.s3.region;
const MAX_MERGE_OVERLAY_TEXT_LENGTH = 160;
const S3_UPLOAD_TIMEOUT_MS =
  Number.parseInt(process.env.S3_UPLOAD_TIMEOUT_MS || "600000", 10) || 600000;

const normalizeMergeOverlayText = (text) => {
  if (typeof text !== "string") return null;

  const normalized = text.trim().replace(/\s+/g, " ");
  if (!normalized) return null;

  return normalized.slice(0, MAX_MERGE_OVERLAY_TEXT_LENGTH);
};

const escapeFfmpegFilterValue = (value) => {
  return String(value)
    .replace(/\\/g, "/")
    .replace(/:/g, "\\\\:")
    .replace(/'/g, "\\'")
    .replace(/,/g, "\\,")
    .replace(/;/g, "\\;")
    .replace(/\[/g, "\\[")
    .replace(/\]/g, "\\]")
    .replace(/ /g, "\\ ");
};

const escapeAssText = (text) => {
  return String(text)
    .replace(/\\/g, "\\\\")
    .replace(/\{/g, "(")
    .replace(/\}/g, ")");
};

const buildAssOverlayContent = (text) => {
  return [
    "[Script Info]",
    "ScriptType: v4.00+",
    "PlayResX: 640",
    "PlayResY: 480",
    "",
    "[V4+ Styles]",
    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
    "Style: Overlay,DejaVu Sans,36,&H00FFFFFF,&H00FFFFFF,&HCC000000,&H99000000,-1,0,0,0,100,100,0,0,1,4,0,1,24,24,24,1",
    "",
    "[Events]",
    "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    `Dialogue: 0,0:00:00.00,9:59:59.00,Overlay,,0,0,0,,${escapeAssText(text)}`,
    "",
  ].join("\n");
};

const pickFfmpegSubtitleLogLines = (stderr) => {
  return String(stderr || "")
    .split(/\r?\n/)
    .filter((line) => {
      return (
        /Parsed_ass/i.test(line) ||
        /Added subtitle file/i.test(line) ||
        /fontselect/i.test(line) ||
        /Error/i.test(line) ||
        /Unable/i.test(line) ||
        /Invalid/i.test(line)
      );
    })
    .slice(-20);
};

/**
 * S3 Service – Wrapper cho các thao tác với AWS S3
 */
class S3Service {
  async uploadToS3(params) {
    const uploader = new Upload({
      client: s3Client,
      params,
    });
    let timeoutId;
    const timeoutPromise = new Promise((_, reject) => {
      timeoutId = setTimeout(() => {
        uploader.abort().catch(() => {});
        reject(
          new Error(
            `S3 upload quá thời gian ${Math.ceil(S3_UPLOAD_TIMEOUT_MS / 1000)} giây`,
          ),
        );
      }, S3_UPLOAD_TIMEOUT_MS);
    });

    try {
      return await Promise.race([uploader.done(), timeoutPromise]);
    } finally {
      clearTimeout(timeoutId);
    }
  }
  // ─── UPLOAD ─────────────────────────────────────────────────────────────────

  /**
   * Upload file buffer/stream lên S3 và tự động tạo record trong bảng s3_assets.
   * @param {Object} params
   * @param {string}            params.key          - Object key trong bucket (vd: "images/avatar.png")
   * @param {Buffer|Readable}   params.body         - Nội dung file
   * @param {string}            params.mimeType     - Content-Type (vd: "image/png")
   * @param {string}            params.originalName - Tên file gốc
   * @param {number}            params.fileSize     - Kích thước file (bytes)
   * @param {"public-read"|"private"} [params.acl="private"] - ACL trên S3
   * @param {string}            [params.folder]     - Thư mục logic (vd: "avatars")
   * @param {string}            [params.clientId]   - UUID của HubClient sở hữu file
   * @param {string}            [params.userId]     - UUID của User sở hữu file (vd: avatar)
   * @param {string}            [params.uploadedBy] - UUID của user đã upload
   * @param {string}            [params.description]- Mô tả ngắn về file
   * @param {"public"|"private"} [params.visibility="private"] - Visibility record DB
   * @param {Object}            [params.s3Metadata] - Metadata tuỳ chỉnh gửi lên S3
   * @returns {Promise<{key, url, etag, record: S3Asset}>}
   */
  async upload({
    key,
    body,
    mimeType,
    originalName,
    fileSize,
    folder = "uploads",
    clientId = null,
    userId = null,
    uploadedBy = null,
    description = null,
    visibility = AssetVisibility.PRIVATE,
    s3Metadata = {},
    allowExisting = false,
    stagingKey = null,
  }) {
    const resolvedMimeType = resolveMimeType(mimeType, originalName);

    if (allowExisting) {
      const existingAsset = await S3Asset.findOne({
        where: { s3Key: key, s3Bucket: BUCKET },
      });

      if (existingAsset) {
        return {
          key: existingAsset.s3Key,
          url: existingAsset.s3Url,
          etag: existingAsset.etag,
          record: existingAsset,
          reused: true,
        };
      }
    }

    // 1. Upload lên S3 (không dùng ACL)
    const uploadParams = {
      Bucket: BUCKET,
      Key: key,
      Body: body,
      ContentType: resolvedMimeType,
      Metadata: s3Metadata,
    };

    if (stagingKey && !stagingKey.startsWith("_upload_staging/")) {
      throw new Error("Invalid S3 staging key");
    }
    const result = stagingKey
      ? await s3Client.send(
          new CopyObjectCommand({
            Bucket: BUCKET,
            Key: key,
            CopySource: `${BUCKET}/${stagingKey.split("/").map(encodeURIComponent).join("/")}`,
          }),
        )
      : await this.uploadToS3(uploadParams);
    const etag = stagingKey ? result.CopyObjectResult?.ETag : result.ETag;
    const url = `https://${BUCKET}.s3.${REGION}.amazonaws.com/${key}`;

    // 2. Resolve Folder (safe against concurrent findOrCreate race)
    let folderId = null;
    if (folder) {
      let folderRecord;
      try {
        [folderRecord] = await S3Folder.findOrCreate({
          where: { name: folder },
          defaults: {
            name: folder,
            description: `Auto-created folder for ${folder}`,
          },
        });
      } catch (err) {
        if (err?.name === "SequelizeUniqueConstraintError") {
          folderRecord = await S3Folder.findOne({ where: { name: folder } });
        } else {
          throw err;
        }
      }
      folderId = folderRecord?.folderId || null;
    }

    try {
      // 3. Tạo record trong DB
      const record = await S3Asset.create({
        clientId,
        userId,
        s3Key: key,
        s3Url: url,
        s3Bucket: BUCKET,
        s3Region: REGION,
        etag,
        originalName,
        mimeType: resolvedMimeType,
        fileSize: fileSize || 0,
        visibility,
        folderId,
        uploadedBy,
        description,
      });

      return {
        key,
        url,
        etag,
        record,
      };
    } catch (error) {
      if (allowExisting && error?.name === "SequelizeUniqueConstraintError") {
        const existingAsset = await S3Asset.findOne({
          where: { s3Key: key, s3Bucket: BUCKET },
        });

        if (existingAsset) {
          return {
            key: existingAsset.s3Key,
            url: existingAsset.s3Url,
            etag: existingAsset.etag,
            record: existingAsset,
            reused: true,
          };
        }
      }

      throw error;
    }
  }

  // ─── PRESIGNED URL ───────────────────────────────────────────────────────────

  /**
   * Tạo presigned URL để tải file (GET) mà không cần xác thực.
   * @param {string} key          - Object key trong bucket
   * @param {number} [expiresIn=3600] - Thời gian hết hạn (giây)
   * @returns {Promise<string>}   - Presigned URL
   */
  async getPresignedUrl(key, expiresIn = 3600) {
    const safeExpires = Math.max(60, Math.min(86400, Number(expiresIn) || 3600));
    const cacheTtl = Math.max(
      0,
      Math.min(1800, safeExpires - Math.max(300, Math.floor(safeExpires * 0.25))),
    );
    const cacheKey =
      cacheTtl >= 30
        ? `picare:s3:presign:get:${safeExpires}:${createHash("sha256").update(String(key)).digest("hex").slice(0, 32)}`
        : null;

    if (cacheKey && redis.status === "ready") {
      try {
        const cached = await redis.get(cacheKey);
        if (cached) return cached;
      } catch {
        // Fallback to direct S3 signing
      }
    }

    const command = new GetObjectCommand({ Bucket: BUCKET, Key: key });
    const signedUrl = await getSignedUrl(s3Client, command, {
      expiresIn: safeExpires,
    });

    if (cacheKey && signedUrl && redis.status === "ready") {
      redis.set(cacheKey, signedUrl, "EX", cacheTtl).catch(() => {});
    }
    return signedUrl;
  }

  /**
   * Tạo presigned URL để upload file (PUT) từ client.
   * @param {string} key          - Object key trong bucket
   * @param {string} mimeType     - Content-Type của file sẽ upload
   * @param {number} [expiresIn=300] - Thời gian hết hạn (giây)
   * @returns {Promise<string>}   - Presigned upload URL
   */
  async getPresignedUploadUrl(key, mimeType, expiresIn = 300) {
    const command = new PutObjectCommand({
      Bucket: BUCKET,
      Key: key,
      ContentType: mimeType,
    });
    return getSignedUrl(s3Client, command, { expiresIn });
  }

  /**
   * Tạo presigned PUT URL + object key chuẩn để client upload trực tiếp lên S3
   * không đi qua RAM của Office/Core server.
   */
  async createPresignedDirectUpload({
    originalName,
    mimeType,
    folder = "uploads",
    expiresIn = 900,
  }) {
    const safeName =
      String(originalName || "upload.bin").trim().slice(0, 512) || "upload.bin";
    const safeFolder =
      String(folder || "uploads")
        .trim()
        .replace(/^\/+|\/+$/g, "")
        .replace(/\.\./g, "") || "uploads";
    const resolvedMimeType = resolveMimeType(mimeType, safeName);
    const boundedExpiresIn = Math.max(
      60,
      Math.min(3600, Number(expiresIn) || 900),
    );
    const key = this.buildKey(safeFolder, safeName);
    const uploadUrl = await this.getPresignedUploadUrl(
      key,
      resolvedMimeType,
      boundedExpiresIn,
    );
    const s3Url = `https://${BUCKET}.s3.${REGION}.amazonaws.com/${key}`;

    return {
      key,
      uploadUrl,
      resolvedMimeType,
      expiresIn: boundedExpiresIn,
      s3Url,
    };
  }

  /**
   * Xác thực object đã được upload trực tiếp lên S3 bằng HeadObject
   * và đồng bộ record vào bảng s3_assets + s3_folders (idempotent).
   */
  async registerDirectUpload({
    key,
    originalName,
    mimeType,
    folder = "uploads",
    clientId = null,
    userId = null,
    uploadedBy = null,
    description = null,
    visibility = AssetVisibility.PRIVATE,
    maxAllowedBytes = 0,
  }) {
    const normalizedKey = String(key || "").trim().replace(/^\/+/, "");
    if (!normalizedKey || normalizedKey.includes("..")) {
      throw new BadRequestException("S3 object key không hợp lệ");
    }

    const existingAsset = await S3Asset.findOne({
      where: { s3Key: normalizedKey, s3Bucket: BUCKET },
    });
    if (existingAsset) {
      return {
        key: existingAsset.s3Key,
        url: existingAsset.s3Url,
        etag: existingAsset.etag || "",
        fileSize: Number(existingAsset.fileSize) || 0,
        mimeType: existingAsset.mimeType,
        record: existingAsset,
        reused: true,
      };
    }

    let metadata;
    try {
      metadata = await this.getMetadata(normalizedKey);
    } catch (err) {
      if (err?.name === "NotFound" || err?.$metadata?.httpStatusCode === 404) {
        throw new NotFoundException(
          "Tệp chưa tồn tại trên S3 hoặc đã hết hạn tải lên",
        );
      }
      throw err;
    }

    const actualSize = Number(metadata.contentLength) || 0;
    if (actualSize <= 0) {
      await this.delete(normalizedKey).catch(() => {});
      throw new BadRequestException("Tệp tải lên rỗng (0 byte)");
    }

    if (maxAllowedBytes > 0 && actualSize > maxAllowedBytes) {
      await this.delete(normalizedKey).catch(() => {});
      const maxMb = Math.round((maxAllowedBytes / (1024 * 1024)) * 10) / 10;
      throw new BadRequestException(
        `Dung lượng tệp thực tế vượt quá giới hạn cho phép (${maxMb} MB)`,
      );
    }

    const safeName = String(
      originalName || path.basename(normalizedKey) || "upload.bin",
    )
      .trim()
      .slice(0, 512);
    const resolvedMimeType = resolveMimeType(
      mimeType || metadata.contentType,
      safeName,
    );
    const url = `https://${BUCKET}.s3.${REGION}.amazonaws.com/${normalizedKey}`;
    const etag = metadata.etag || null;

    const derivedFolder =
      String(folder || "").trim().replace(/^\/+|\/+$/g, "") ||
      normalizedKey.split("/").slice(0, -1).join("/") ||
      "uploads";
    let folderId = null;
    if (derivedFolder) {
      let folderRecord;
      try {
        [folderRecord] = await S3Folder.findOrCreate({
          where: { name: derivedFolder },
          defaults: {
            name: derivedFolder,
            description: `Auto-created folder for ${derivedFolder}`,
          },
        });
      } catch (err) {
        if (err?.name === "SequelizeUniqueConstraintError") {
          folderRecord = await S3Folder.findOne({
            where: { name: derivedFolder },
          });
        } else {
          throw err;
        }
      }
      folderId = folderRecord?.folderId || null;
    }

    try {
      const record = await S3Asset.create({
        clientId,
        userId,
        s3Key: normalizedKey,
        s3Url: url,
        s3Bucket: BUCKET,
        s3Region: REGION,
        etag,
        originalName: safeName,
        mimeType: resolvedMimeType,
        fileSize: actualSize,
        visibility:
          visibility === AssetVisibility.PUBLIC
            ? AssetVisibility.PUBLIC
            : AssetVisibility.PRIVATE,
        folderId,
        uploadedBy,
        description,
      });

      return {
        key: normalizedKey,
        url,
        etag: etag || "",
        fileSize: actualSize,
        mimeType: resolvedMimeType,
        record,
        reused: false,
      };
    } catch (error) {
      if (error?.name === "SequelizeUniqueConstraintError") {
        const raced = await S3Asset.findOne({
          where: { s3Key: normalizedKey, s3Bucket: BUCKET },
        });
        if (raced) {
          return {
            key: raced.s3Key,
            url: raced.s3Url,
            etag: raced.etag || "",
            fileSize: Number(raced.fileSize) || actualSize,
            mimeType: raced.mimeType,
            record: raced,
            reused: true,
          };
        }
      }
      throw error;
    }
  }

  // ─── DELETE ──────────────────────────────────────────────────────────────────

  /**
   * Xoá một object khỏi bucket (chỉ S3, không xoá DB record).
   * @param {string} key - Object key cần xoá
   * @returns {Promise<void>}
   */
  async delete(key) {
    await s3Client.send(new DeleteObjectCommand({ Bucket: BUCKET, Key: key }));
  }

  /**
   * Xoá object khỏi S3 và đồng thời xoá record tương ứng trong DB.
   * @param {string} key - Object key cần xoá
   * @returns {Promise<{deletedRecord: boolean}>}
   */
  async deleteAndRecord(key) {
    await s3Client.send(new DeleteObjectCommand({ Bucket: BUCKET, Key: key }));

    const asset = await S3Asset.findOne({
      where: { s3Key: key, s3Bucket: BUCKET },
    });

    if (!asset) {
      return { deletedRecord: false };
    }

    await asset.destroy();
    return { deletedRecord: true };
  }

  /**
   * Xoá nhiều object cùng lúc (batch delete, tối đa 1000 key/lần).
   * @param {string[]} keys - Danh sách object key cần xoá
   * @returns {Promise<void>}
   */
  async deleteMany(keys) {
    if (!keys || keys.length === 0) return;

    // Chia thành các batch 1000 key
    const BATCH_SIZE = 1000;
    for (let i = 0; i < keys.length; i += BATCH_SIZE) {
      const batch = keys.slice(i, i + BATCH_SIZE);
      await s3Client.send(
        new DeleteObjectsCommand({
          Bucket: BUCKET,
          Delete: { Objects: batch.map((Key) => ({ Key })) },
        }),
      );
    }
  }

  // ─── HEAD / EXISTS ───────────────────────────────────────────────────────────

  /**
   * Kiểm tra object có tồn tại trong bucket không.
   * @param {string} key - Object key cần kiểm tra
   * @returns {Promise<boolean>}
   */
  async exists(key) {
    try {
      await s3Client.send(new HeadObjectCommand({ Bucket: BUCKET, Key: key }));
      return true;
    } catch (err) {
      if (err.name === "NotFound" || err.$metadata?.httpStatusCode === 404) {
        return false;
      }
      throw err;
    }
  }

  /**
   * Lấy metadata của một object.
   * @param {string} key - Object key
   * @returns {Promise<Object>} - Metadata object
   */
  async getMetadata(key) {
    const response = await s3Client.send(
      new HeadObjectCommand({ Bucket: BUCKET, Key: key }),
    );
    return {
      key,
      contentType: response.ContentType,
      contentLength: response.ContentLength,
      lastModified: response.LastModified,
      metadata: response.Metadata,
      etag: response.ETag,
    };
  }

  // ─── DATABASE ASSETS ────────────────────────────────────────────────────────
  /**
   * Lấy danh sách asset từ database kèm theo presigned URL nếu cần.
   * @param {Object} filter - Điều kiện lọc (clientId, userId, folder, etc.)
   * Cursor pagination is the default so list requests avoid both COUNT(*) and
   * deep OFFSET scans as the s3_assets table grows.
   * @returns {Promise<{rows: S3Asset[], nextCursor?: string, hasNext?: boolean, count?: number}>}
   */
  async getAssetsFromDb(filter = {}, options = {}) {
    const {
      limit = 20,
      offset = 0,
      cursor = null,
      useCursor = true,
      includeTotal = false,
      includeUrl = false,
      expiresIn = 3600,
      search,
    } = options;

    const where = { ...filter };
    if (search) {
      where.originalName = { [Op.iLike]: `%${search}%` };
    }

    const query = {
      where,
      limit,
      order: [["createdAt", "DESC"], ["id", "DESC"]],
      include: [
        {
          model: S3Folder,
          as: "folder",
          attributes: [
            "folderId",
            "name",
            "description",
            "assetCount",
            "totalSize",
          ],
        },
      ],
    };

    if (!useCursor) {
      const { rows, count } = await S3Asset.findAndCountAll({
        ...query,
        offset,
      });
      await this.attachListUrls(rows, includeUrl, expiresIn);
      return { rows, count };
    }

    if (cursor) {
      const cursorData = this.decodeAssetsCursor(cursor);
      query.where = {
        ...where,
        [Op.or]: [
          { createdAt: { [Op.lt]: cursorData.createdAt } },
          { createdAt: cursorData.createdAt, id: { [Op.lt]: cursorData.id } },
        ],
      };
    }

    const rows = await S3Asset.findAll({ ...query, limit: limit + 1 });
    const hasNext = rows.length > limit;
    const pageRows = hasNext ? rows.slice(0, limit) : rows;
    await this.attachListUrls(pageRows, includeUrl, expiresIn);

    const lastRow = pageRows.at(-1);
    const nextCursor = hasNext && lastRow
      ? this.encodeAssetsCursor(lastRow.createdAt, lastRow.id)
      : null;
    const count = includeTotal
      ? await S3Asset.count({ where, include: query.include })
      : undefined;

    return { rows: pageRows, hasNext, nextCursor, count };
  }

  async updateAsset(assetId, data) {
    const asset = await S3Asset.findOne({ where: { assetId } });
    if (!asset) {
      throw new NotFoundException("Không tìm thấy asset");
    }

    const changes = {};
    if (data.originalName !== undefined) changes.originalName = data.originalName;
    if (data.visibility !== undefined) changes.visibility = data.visibility;
    if (data.tags !== undefined) {
      const normalizedTags = data.tags.map((tag) => tag.trim());
      if (new Set(normalizedTags.map((tag) => tag.toLowerCase())).size !== normalizedTags.length) {
        throw new BadRequestException("Tags không được trùng nhau");
      }
      changes.tags = normalizedTags;
    }

    return asset.update(changes);
  }

  encodeAssetsCursor(createdAt, id) {
    return Buffer.from(JSON.stringify({ createdAt, id })).toString("base64url");
  }

  decodeAssetsCursor(cursor) {
    try {
      const decoded = JSON.parse(Buffer.from(cursor, "base64url").toString("utf8"));
      const createdAt = new Date(decoded.createdAt);
      const id = Number(decoded.id);
      if (Number.isNaN(createdAt.getTime()) || !Number.isInteger(id) || id < 1) {
        throw new Error("Invalid cursor data");
      }
      return { createdAt, id };
    } catch (_) {
      throw new BadRequestException("cursor không hợp lệ");
    }
  }

  async attachListUrls(rows, includeUrl, expiresIn) {
    if (!includeUrl) return;

    await Promise.all(rows.map(async (asset) => {
      const presignedUrl = asset.visibility === AssetVisibility.PRIVATE
        ? await this.getPresignedUrl(asset.s3Key, expiresIn)
        : asset.s3Url;
      asset.setDataValue("presignedUrl", presignedUrl);
    }));
  }

  // ─── DOWNLOAD & MERGE ────────────────────────────────────────────────────────

  /**
   * Lấy stream của một object từ S3.
   * @param {string} key - Object key
   * @returns {Promise<import("@aws-sdk/client-s3").GetObjectCommandOutput>}
   */
  async getDownloadStream(key) {
    const command = new GetObjectCommand({ Bucket: BUCKET, Key: key });
    return s3Client.send(command);
  }

  /**
   * Ghép 2 video bằng FFmpeg, upload video đã ghép lên S3 và tạo record trong DB.
   * @param {Object} params
   * @param {string} params.mainVideoKey
   * @param {string} params.secondVideoKey
   * @param {string} [params.overlayText]
   * @param {string} [params.clientId]
   * @param {string} [params.userId]
   * @param {string} [params.uploadedBy]
   * @param {"public"|"private"} [params.visibility="private"]
   * @returns {Promise<{key, url, etag, record: S3Asset}>}
   */
  async mergeVideos({
    mainVideoKey,
    secondVideoKey,
    overlayText = null,
    clientId = null,
    userId = null,
    uploadedBy = null,
    visibility = AssetVisibility.PRIVATE,
  }) {
    // 1. Kiểm tra sự tồn tại của 2 video
    const [mainExists, secondExists] = await Promise.all([
      this.exists(mainVideoKey),
      this.exists(secondVideoKey),
    ]);

    if (!mainExists) {
      throw new BadRequestException(
        ErrorCodes.S3_MAIN_VIDEO_NOT_FOUND(mainVideoKey),
      );
    }
    if (!secondExists) {
      throw new BadRequestException(
        ErrorCodes.S3_SECOND_VIDEO_NOT_FOUND(secondVideoKey),
      );
    }

    // Tạo thư mục tạm trong workspace
    const tempDir = path.join(process.cwd(), "temp_merged");
    await fs.promises.mkdir(tempDir, { recursive: true });

    const timestamp = Date.now();
    const localMainPath = path.join(tempDir, `main_${timestamp}.webm`);
    const localSecondPath = path.join(tempDir, `second_${timestamp}.webm`);
    const localOutputPath = path.join(tempDir, `merged_${timestamp}.webm`);
    const localOverlayTextPath = path.join(tempDir, `overlay_${timestamp}.ass`);
    const normalizedOverlayText = normalizeMergeOverlayText(overlayText);

    console.log("[S3]: merge-videos service input", {
      mainVideoKey,
      secondVideoKey,
      rawOverlayText: overlayText,
      normalizedOverlayText,
      hasOverlayText: Boolean(normalizedOverlayText),
      localOverlayTextPath,
    });

    try {
      // 2. Download 2 video về file tạm
      const downloadToFile = async (key, localPath) => {
        const streamData = await this.getDownloadStream(key);
        const writeStream = fs.createWriteStream(localPath);
        await pipeline(streamData.Body, writeStream);
      };

      await Promise.all([
        downloadToFile(mainVideoKey, localMainPath),
        downloadToFile(secondVideoKey, localSecondPath),
      ]);

      // Helper phát hiện stream âm thanh của từng video bằng FFmpeg
      const hasAudio = (localPath) => {
        return new Promise((resolve) => {
          execFile(ffmpegPath, ["-i", localPath], (error, stdout, stderr) => {
            const output = (stderr || "") + (stdout || "");
            const match = /Audio:/i.test(output);
            resolve(match);
          });
        });
      };

      const [mainHasAudio, secondHasAudio] = await Promise.all([
        hasAudio(localMainPath),
        hasAudio(localSecondPath),
      ]);

      // 3. Xây dựng bộ lọc FFmpeg Picture-in-Picture (PiP)
      // Crop camera phụ về khung chân dung 9:16, scale theo chiều cao video chính và dùng Lanczos để giữ nét.
      let filterComplex =
        "[1:v]crop=w='if(gt(iw/ih,2/3),ih*2/3,iw)':h='if(gt(iw/ih,2/3),ih,iw*3/2)':x='(iw-ow)/2':y='(ih-oh)/2'[portrait]; [portrait][0:v]scale2ref=w='min(main_h*0.94*2/3,main_w*0.50)':h='min(main_h*0.94,main_w*0.50*3/2)':flags=lanczos[pip][mainv]; [mainv][pip]overlay=W-w-16:16:shortest=1:eof_action=pass[composited]";

      if (normalizedOverlayText) {
        const overlayAssContent =
          buildAssOverlayContent(normalizedOverlayText);
        await fs.promises.writeFile(
          localOverlayTextPath,
          overlayAssContent,
          "utf8",
        );

        console.log("[S3]: merge-videos overlay ass written", {
          localOverlayTextPath,
          escapedOverlayTextPath:
            escapeFfmpegFilterValue(localOverlayTextPath),
          normalizedOverlayText,
          assPreview: overlayAssContent
            .split(/\r?\n/)
            .filter(
              (line) =>
                line.startsWith("Style:") || line.startsWith("Dialogue:"),
            ),
        });

        filterComplex += `; [composited]ass=${escapeFfmpegFilterValue(
          localOverlayTextPath,
        )}[outv]`;
      } else {
        filterComplex += "; [composited]null[outv]";
      }
      const mapArgs = ["-map", "[outv]"];

      if (mainHasAudio && secondHasAudio) {
        // Trộn âm thanh từ cả 2 video
        filterComplex += "; [0:a][1:a]amix=inputs=2:duration=longest[outa]";
        mapArgs.push("-map", "[outa]");
      } else if (mainHasAudio) {
        // Chỉ lấy âm thanh từ video chính
        mapArgs.push("-map", "0:a");
      } else if (secondHasAudio) {
        // Chỉ lấy âm thanh từ video phụ
        mapArgs.push("-map", "1:a");
      }

      const ffmpegArgs = [
        "-y",
        "-i",
        localMainPath,
        "-i",
        localSecondPath,
        "-filter_complex",
        filterComplex,
        ...mapArgs,
        "-c:v",
        "libvpx-vp9",
        "-crf",
        "30",
        "-b:v",
        "0", // Đặt bitrate bằng 0 để kích hoạt Constant Quality đích thực cho codec VP9
        "-deadline",
        "realtime",
        "-cpu-used",
        "6",
        "-row-mt",
        "1",
      ];

      if (mainHasAudio || secondHasAudio) {
        ffmpegArgs.push("-c:a", "libopus");
      }

      ffmpegArgs.push(localOutputPath);

      console.log("[S3]: merge-videos ffmpeg prepared", {
        mainHasAudio,
        secondHasAudio,
        filterComplex,
        mapArgs,
        outputPath: localOutputPath,
      });

      // 4. Chạy FFmpeg xử lý ghép nối PiP
      await new Promise((resolve, reject) => {
        execFile(ffmpegPath, ffmpegArgs, (error, stdout, stderr) => {
          if (error) {
            console.error("[S3]: merge-videos ffmpeg failed", {
              message: error.message,
              subtitleLogLines: pickFfmpegSubtitleLogLines(stderr),
            });
            reject(
              new Error(
                `FFmpeg PIP merge error: ${error.message}. Stderr: ${stderr}`,
              ),
            );
          } else {
            console.log("[S3]: merge-videos ffmpeg completed", {
              subtitleLogLines: pickFfmpegSubtitleLogLines(stderr),
            });
            resolve({ stdout, stderr });
          }
        });
      });

      // 5. Upload video đã ghép lên S3 và lưu vào DB
      const mergedKey = this.buildKey(
        "merged_videos",
        `merged_${timestamp}.webm`,
      );
      const fileStream = fs.createReadStream(localOutputPath);
      const fileSize = fs.statSync(localOutputPath).size;

      console.log("[S3]: merge-videos output ready", {
        outputPath: localOutputPath,
        fileSize,
      });

      const result = await this.upload({
        key: mergedKey,
        body: fileStream,
        mimeType: "video/webm",
        originalName: `merged_${timestamp}.webm`,
        fileSize,
        folder: "merged_videos",
        clientId,
        userId,
        uploadedBy,
        visibility,
      });

      return result;
    } finally {
      // 6. Clean up: Xoá tất cả file tạm một cách an toàn
      const cleanFile = async (filePath) => {
        try {
          if (fs.existsSync(filePath)) {
            await fs.promises.unlink(filePath);
          }
        } catch (err) {
          console.error(`Lỗi khi xoá file tạm ${filePath}:`, err.message);
        }
      };

      await Promise.all([
        cleanFile(localMainPath),
        cleanFile(localSecondPath),
        cleanFile(localOutputPath),
        cleanFile(localOverlayTextPath),
      ]);
    }
  }

  // ─── HELPER ──────────────────────────────────────────────────────────────────

  /**
   * Tạo object key từ folder + tên file gốc, tránh trùng tên bằng timestamp.
   * @param {string} folder   - Thư mục trong bucket (vd: "avatars")
   * @param {string} filename - Tên file gốc (vd: "photo.jpg")
   * @returns {string}        - Key (vd: "avatars/1715604000000_photo.jpg")
   */
  buildKey(folder, filename) {
    const timestamp = Date.now();
    // Tách extension trước khi slugify để không bị mất dấu chấm
    const lastDot = filename.lastIndexOf(".");
    const ext = lastDot !== -1 ? filename.slice(lastDot) : "";
    const name = lastDot !== -1 ? filename.slice(0, lastDot) : filename;
    const slug = slugify(name, { lower: true, strict: true, locale: "vi" });
    return `${folder}/${timestamp}_${randomUUID()}_${slug}${ext}`;
  }

  /**
   * Upload file dành riêng cho thực tập sinh / repo bên ngoài.
   * Đảm bảo validation dung lượng, làm sạch prefix và ép chặt prefix interns/.
   * @param {Object} params
   * @param {Buffer} params.fileBuffer - Nội dung file
   * @param {string} params.mimeType - Content type
   * @param {string} params.originalName - Tên file gốc
   * @param {number} params.fileSize - Kích thước file
   * @param {string} [params.subfolder] - Thư mục con
   * @param {string} [params.description] - Mô tả
   * @returns {Promise<{key: string, url: string, originalName: string, fileSize: number, mimeType: string, folder: string}>}
   */
  async uploadInternFile({
    fileBuffer,
    mimeType,
    originalName,
    fileSize,
    subfolder = "",
    description = null,
  }) {
    if (!fileBuffer) {
      throw new BadRequestException("Không tìm thấy dữ liệu file");
    }

    const maxMb =
      Number.parseInt(process.env.INTERN_MAX_UPLOAD_MB || "25", 10) || 25;
    if (fileSize > maxMb * 1024 * 1024) {
      throw new BadRequestException(
        `Dung lượng file vượt quá giới hạn cho phép (${maxMb}MB)`,
      );
    }

    const basePrefix = (
      process.env.INTERN_UPLOAD_PREFIX || "interns"
    ).replace(/^\/+|\/+$/g, "");

    let cleanSubfolder = "";
    if (typeof subfolder === "string") {
      cleanSubfolder = subfolder
        .replace(/\.\./g, "")
        .replace(/[^a-zA-Z0-9_\-\/]/g, "")
        .replace(/\/+/g, "/")
        .replace(/^\/+|\/+$/g, "");
    }

    const targetFolder = cleanSubfolder
      ? `${basePrefix}/${cleanSubfolder}`
      : basePrefix;
    const key = this.buildKey(targetFolder, originalName);

    const result = await this.upload({
      key,
      body: fileBuffer,
      mimeType,
      originalName,
      fileSize,
      folder: targetFolder,
      description: description || "Uploaded by intern",
      visibility: AssetVisibility.PUBLIC,
    });

    const viewKey =
      process.env.INTERN_VIEW_API_KEY ||
      process.env.INTERN_UPLOAD_API_KEY ||
      "";
    const baseUrl = (
      appConfig.server?.baseUrl || "https://core.picare.vn"
    ).replace(/\/+$/, "");
    const encodedKey = encodeURIComponent(result.key);
    const viewUrl = `${baseUrl}/api/v1/s3/picare_satellite/view/${encodedKey}${
      viewKey ? `?k=${encodeURIComponent(viewKey)}` : ""
    }`;

    return {
      key: result.key,
      url: viewUrl,
      viewUrl,
      s3RawUrl: result.url,
      originalName,
      fileSize,
      mimeType,
      folder: targetFolder,
    };
  }

  /**
   * Tạo Presigned URL cho thực tập sinh xem file từ S3.
   * Chặn chặt prefix: Chỉ cho phép xem các object nằm trong prefix interns/.
   * @param {string} key - S3 object key
   * @param {number} [expiresIn=3600] - Thời hạn của presigned URL (giây)
   * @returns {Promise<string>}
   */
  async getInternPresignedViewUrl(key, expiresIn = 3600) {
    if (!key || typeof key !== "string") {
      throw new BadRequestException("Key của object không hợp lệ");
    }

    const basePrefix = (
      process.env.INTERN_UPLOAD_PREFIX || "interns"
    ).replace(/^\/+|\/+$/g, "");
    const normalizedKey = key.replace(/^\/+/, "");

    // Chặn path traversal và chỉ cho phép truy cập tài nguyên trong basePrefix/
    if (
      normalizedKey.includes("..") ||
      (!normalizedKey.startsWith(`${basePrefix}/`) &&
        normalizedKey !== basePrefix)
    ) {
      throw new ForbiddenException(
        ErrorCodes.FORBIDDEN,
        `Chỉ được phép xem các tài nguyên thuộc thư mục "${basePrefix}"`,
      );
    }

    return this.getPresignedUrl(normalizedKey, expiresIn);
  }
}

module.exports = new S3Service();


