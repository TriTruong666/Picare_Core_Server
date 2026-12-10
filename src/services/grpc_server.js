const grpc = require("@grpc/grpc-js");
const protoLoader = require("@grpc/proto-loader");
const path = require("path");
const grpcAuthHandler = require("./grpc_auth.handler");
const grpcLicenseHandler = require("./grpc_license.handler");
const grpcS3Handler = require("./grpc_s3.handler");
const grpcMailHandler = require("./grpc_mail.handler");
const grpcChatHandler = require("./grpc_chat.handler");
const { maxGrpcMessageBytes } = require("../config/upload.config");

// Đường dẫn file proto
const PROTO_PATH = path.join(__dirname, "../../proto/auth.proto");

// Load proto file
const packageDefinition = protoLoader.loadSync(PROTO_PATH, {
  keepCase: true,
  longs: String,
  enums: String,
  defaults: true,
  oneofs: true,
});

const authProto = grpc.loadPackageDefinition(packageDefinition).auth;

/**
 * Khởi tạo và khởi chạy gRPC Server
 */
function startGrpcServer(port = 50051) {
  const server = new grpc.Server({
    "grpc.max_receive_message_length": maxGrpcMessageBytes,
    "grpc.max_send_message_length": maxGrpcMessageBytes,
  });

  const ocrDefinition = protoLoader.loadSync(
    path.join(__dirname, "../../proto/ocr.proto"),
    {
      keepCase: true,
      defaults: true,
    },
  );
  const ocrProto = grpc.loadPackageDefinition(ocrDefinition).ocr;
  server.addService(ocrProto.OcrService.service, {
    Recognize: require("../controllers/ocr.controller").recognize,
  });

  // Đăng ký service Auth
  server.addService(authProto.AuthService.service, {
    VerifyToken: grpcAuthHandler.verifyToken,
    CheckPermission: grpcAuthHandler.checkPermission,
    ListUsers: grpcAuthHandler.listUsers,
    GetUser: grpcAuthHandler.getUser,
    GetUsersByIds: grpcAuthHandler.getUsersByIds,
    ProvisionInternUser: grpcAuthHandler.provisionInternUser,
    ActivateInternUser: grpcAuthHandler.activateInternUser,
    DeactivateInternUser: grpcAuthHandler.deactivateInternUser,
    ReactivateInternUser: grpcAuthHandler.reactivateInternUser,
    IssueOnboardingSession: grpcAuthHandler.issueOnboardingSession,
  });

  // Đăng ký service License
  server.addService(authProto.LicenseService.service, {
    GetLicenseConfig: grpcLicenseHandler.getLicenseConfig,
    CheckLicense: grpcLicenseHandler.checkLicense,
    CreateTicket: grpcLicenseHandler.createTicket,
    ListTickets: grpcLicenseHandler.listTickets,
    GetTicket: grpcLicenseHandler.getTicket,
  });

  server.addService(authProto.S3Service.service, {
    QueueUpload: grpcS3Handler.queueUpload,
    GetUploadJob: grpcS3Handler.getUploadJob,
    DownloadObject: grpcS3Handler.downloadObject,
    GetObjectMetadata: grpcS3Handler.getObjectMetadata,
    DeleteObject: grpcS3Handler.deleteObject,
    CreatePresignedUpload: grpcS3Handler.createPresignedUpload,
    FinalizeDirectUpload: grpcS3Handler.finalizeDirectUpload,
  });

  server.addService(authProto.MailService.service, {
    SendOfficeInvitationMail: grpcMailHandler.sendOfficeInvitationMail,
    SendOrderReturnSigningMail: grpcMailHandler.sendOrderReturnSigningMail,
    SendInterviewInvitationMail: grpcMailHandler.sendInterviewInvitationMail,
    SendInternInvitationMail: grpcMailHandler.sendInternInvitationMail,
  });

  server.addService(authProto.ChatService.service, {
    EnsureConversation: grpcChatHandler.ensureConversation,
    SendMessage: grpcChatHandler.sendMessage,
    SendEntityMessage: grpcChatHandler.sendEntityMessage,
    UpdateEntityCardSnapshot: grpcChatHandler.updateEntityCardSnapshot,
    GetUserChatSummary: grpcChatHandler.getUserChatSummary,
    SyncConversationMembers: grpcChatHandler.syncConversationMembers,
    SyncInternGroupMembers: grpcChatHandler.syncInternGroupMembers,
    RecallMessage: grpcChatHandler.recallMessage,
    DeleteMessageForMe: grpcChatHandler.deleteMessageForMe,
  });

  server.bindAsync(
    `0.0.0.0:${port}`,
    grpc.ServerCredentials.createInsecure(),
    (err, port) => {
      if (err) {
        console.error(`[gRPC]: Khởi động thất bại: ${err.message}`);
        return;
      }
      console.log(`[gRPC]: Service Hub đang chạy tại port: ${port}`);
    },
  );

  return server;
}

module.exports = { startGrpcServer };
