from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class VerifyTokenRequest(_message.Message):
    __slots__ = ("token",)
    TOKEN_FIELD_NUMBER: _ClassVar[int]
    token: str
    def __init__(self, token: _Optional[str] = ...) -> None: ...

class VerifyTokenResponse(_message.Message):
    __slots__ = ("valid", "userId", "name", "role")
    VALID_FIELD_NUMBER: _ClassVar[int]
    USERID_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    ROLE_FIELD_NUMBER: _ClassVar[int]
    valid: bool
    userId: str
    name: str
    role: str
    def __init__(self, valid: _Optional[bool] = ..., userId: _Optional[str] = ..., name: _Optional[str] = ..., role: _Optional[str] = ...) -> None: ...

class CheckPermissionRequest(_message.Message):
    __slots__ = ("userId", "permission")
    USERID_FIELD_NUMBER: _ClassVar[int]
    PERMISSION_FIELD_NUMBER: _ClassVar[int]
    userId: str
    permission: str
    def __init__(self, userId: _Optional[str] = ..., permission: _Optional[str] = ...) -> None: ...

class CheckPermissionResponse(_message.Message):
    __slots__ = ("allowed",)
    ALLOWED_FIELD_NUMBER: _ClassVar[int]
    allowed: bool
    def __init__(self, allowed: _Optional[bool] = ...) -> None: ...

class ListUsersRequest(_message.Message):
    __slots__ = ("page", "limit", "search", "role")
    PAGE_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    SEARCH_FIELD_NUMBER: _ClassVar[int]
    ROLE_FIELD_NUMBER: _ClassVar[int]
    page: int
    limit: int
    search: str
    role: str
    def __init__(self, page: _Optional[int] = ..., limit: _Optional[int] = ..., search: _Optional[str] = ..., role: _Optional[str] = ...) -> None: ...

class HubUser(_message.Message):
    __slots__ = ("userId", "name", "email", "phone", "role", "isOnline", "note")
    USERID_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    EMAIL_FIELD_NUMBER: _ClassVar[int]
    PHONE_FIELD_NUMBER: _ClassVar[int]
    ROLE_FIELD_NUMBER: _ClassVar[int]
    ISONLINE_FIELD_NUMBER: _ClassVar[int]
    NOTE_FIELD_NUMBER: _ClassVar[int]
    userId: str
    name: str
    email: str
    phone: str
    role: str
    isOnline: bool
    note: str
    def __init__(self, userId: _Optional[str] = ..., name: _Optional[str] = ..., email: _Optional[str] = ..., phone: _Optional[str] = ..., role: _Optional[str] = ..., isOnline: _Optional[bool] = ..., note: _Optional[str] = ...) -> None: ...

class ListUsersResponse(_message.Message):
    __slots__ = ("users", "totalRecords", "totalPages", "currentPage", "pageSize")
    USERS_FIELD_NUMBER: _ClassVar[int]
    TOTALRECORDS_FIELD_NUMBER: _ClassVar[int]
    TOTALPAGES_FIELD_NUMBER: _ClassVar[int]
    CURRENTPAGE_FIELD_NUMBER: _ClassVar[int]
    PAGESIZE_FIELD_NUMBER: _ClassVar[int]
    users: _containers.RepeatedCompositeFieldContainer[HubUser]
    totalRecords: int
    totalPages: int
    currentPage: int
    pageSize: int
    def __init__(self, users: _Optional[_Iterable[_Union[HubUser, _Mapping]]] = ..., totalRecords: _Optional[int] = ..., totalPages: _Optional[int] = ..., currentPage: _Optional[int] = ..., pageSize: _Optional[int] = ...) -> None: ...

class GetUserRequest(_message.Message):
    __slots__ = ("userId",)
    USERID_FIELD_NUMBER: _ClassVar[int]
    userId: str
    def __init__(self, userId: _Optional[str] = ...) -> None: ...

class GetUserResponse(_message.Message):
    __slots__ = ("found", "user")
    FOUND_FIELD_NUMBER: _ClassVar[int]
    USER_FIELD_NUMBER: _ClassVar[int]
    found: bool
    user: HubUser
    def __init__(self, found: _Optional[bool] = ..., user: _Optional[_Union[HubUser, _Mapping]] = ...) -> None: ...

class GetUsersByIdsRequest(_message.Message):
    __slots__ = ("userIds",)
    USERIDS_FIELD_NUMBER: _ClassVar[int]
    userIds: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, userIds: _Optional[_Iterable[str]] = ...) -> None: ...

class GetUsersByIdsResponse(_message.Message):
    __slots__ = ("users", "missingUserIds")
    USERS_FIELD_NUMBER: _ClassVar[int]
    MISSINGUSERIDS_FIELD_NUMBER: _ClassVar[int]
    users: _containers.RepeatedCompositeFieldContainer[HubUser]
    missingUserIds: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, users: _Optional[_Iterable[_Union[HubUser, _Mapping]]] = ..., missingUserIds: _Optional[_Iterable[str]] = ...) -> None: ...

class ProvisionInternUserRequest(_message.Message):
    __slots__ = ("name", "email", "phone", "tempPassword", "existingUserId")
    NAME_FIELD_NUMBER: _ClassVar[int]
    EMAIL_FIELD_NUMBER: _ClassVar[int]
    PHONE_FIELD_NUMBER: _ClassVar[int]
    TEMPPASSWORD_FIELD_NUMBER: _ClassVar[int]
    EXISTINGUSERID_FIELD_NUMBER: _ClassVar[int]
    name: str
    email: str
    phone: str
    tempPassword: str
    existingUserId: str
    def __init__(self, name: _Optional[str] = ..., email: _Optional[str] = ..., phone: _Optional[str] = ..., tempPassword: _Optional[str] = ..., existingUserId: _Optional[str] = ...) -> None: ...

class ProvisionInternUserResponse(_message.Message):
    __slots__ = ("success", "userId", "email", "status", "reused", "message")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    USERID_FIELD_NUMBER: _ClassVar[int]
    EMAIL_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    REUSED_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    success: bool
    userId: str
    email: str
    status: str
    reused: bool
    message: str
    def __init__(self, success: _Optional[bool] = ..., userId: _Optional[str] = ..., email: _Optional[str] = ..., status: _Optional[str] = ..., reused: _Optional[bool] = ..., message: _Optional[str] = ...) -> None: ...

class ActivateInternUserRequest(_message.Message):
    __slots__ = ("userId", "tempPassword", "newPassword", "name", "phone")
    USERID_FIELD_NUMBER: _ClassVar[int]
    TEMPPASSWORD_FIELD_NUMBER: _ClassVar[int]
    NEWPASSWORD_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    PHONE_FIELD_NUMBER: _ClassVar[int]
    userId: str
    tempPassword: str
    newPassword: str
    name: str
    phone: str
    def __init__(self, userId: _Optional[str] = ..., tempPassword: _Optional[str] = ..., newPassword: _Optional[str] = ..., name: _Optional[str] = ..., phone: _Optional[str] = ...) -> None: ...

class ActivateInternUserResponse(_message.Message):
    __slots__ = ("success", "userId", "email", "status", "message")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    USERID_FIELD_NUMBER: _ClassVar[int]
    EMAIL_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    success: bool
    userId: str
    email: str
    status: str
    message: str
    def __init__(self, success: _Optional[bool] = ..., userId: _Optional[str] = ..., email: _Optional[str] = ..., status: _Optional[str] = ..., message: _Optional[str] = ...) -> None: ...

class DeactivateInternUserRequest(_message.Message):
    __slots__ = ("userId", "reason")
    USERID_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    userId: str
    reason: str
    def __init__(self, userId: _Optional[str] = ..., reason: _Optional[str] = ...) -> None: ...

class ReactivateInternUserRequest(_message.Message):
    __slots__ = ("userId",)
    USERID_FIELD_NUMBER: _ClassVar[int]
    userId: str
    def __init__(self, userId: _Optional[str] = ...) -> None: ...

class InternStatusResponse(_message.Message):
    __slots__ = ("success", "userId", "status", "message")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    USERID_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    success: bool
    userId: str
    status: str
    message: str
    def __init__(self, success: _Optional[bool] = ..., userId: _Optional[str] = ..., status: _Optional[str] = ..., message: _Optional[str] = ...) -> None: ...

class IssueOnboardingSessionRequest(_message.Message):
    __slots__ = ("userId", "ipAddress", "userAgent", "device")
    USERID_FIELD_NUMBER: _ClassVar[int]
    IPADDRESS_FIELD_NUMBER: _ClassVar[int]
    USERAGENT_FIELD_NUMBER: _ClassVar[int]
    DEVICE_FIELD_NUMBER: _ClassVar[int]
    userId: str
    ipAddress: str
    userAgent: str
    device: str
    def __init__(self, userId: _Optional[str] = ..., ipAddress: _Optional[str] = ..., userAgent: _Optional[str] = ..., device: _Optional[str] = ...) -> None: ...

class IssueOnboardingSessionResponse(_message.Message):
    __slots__ = ("success", "accessToken", "sessionId", "message")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    ACCESSTOKEN_FIELD_NUMBER: _ClassVar[int]
    SESSIONID_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    success: bool
    accessToken: str
    sessionId: str
    message: str
    def __init__(self, success: _Optional[bool] = ..., accessToken: _Optional[str] = ..., sessionId: _Optional[str] = ..., message: _Optional[str] = ...) -> None: ...

class LicenseConfigRequest(_message.Message):
    __slots__ = ("licenseKey", "softwareId")
    LICENSEKEY_FIELD_NUMBER: _ClassVar[int]
    SOFTWAREID_FIELD_NUMBER: _ClassVar[int]
    licenseKey: str
    softwareId: str
    def __init__(self, licenseKey: _Optional[str] = ..., softwareId: _Optional[str] = ...) -> None: ...

class LicenseConfigResponse(_message.Message):
    __slots__ = ("active", "status", "enabledFeatures", "message", "customerName", "softwareName", "licenseId")
    ACTIVE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    ENABLEDFEATURES_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    CUSTOMERNAME_FIELD_NUMBER: _ClassVar[int]
    SOFTWARENAME_FIELD_NUMBER: _ClassVar[int]
    LICENSEID_FIELD_NUMBER: _ClassVar[int]
    active: bool
    status: str
    enabledFeatures: _containers.RepeatedScalarFieldContainer[str]
    message: str
    customerName: str
    softwareName: str
    licenseId: str
    def __init__(self, active: _Optional[bool] = ..., status: _Optional[str] = ..., enabledFeatures: _Optional[_Iterable[str]] = ..., message: _Optional[str] = ..., customerName: _Optional[str] = ..., softwareName: _Optional[str] = ..., licenseId: _Optional[str] = ...) -> None: ...

class CreateTicketRequest(_message.Message):
    __slots__ = ("licenseId", "licenseKey", "title", "message", "attachments", "status", "cancelReason", "note")
    LICENSEID_FIELD_NUMBER: _ClassVar[int]
    LICENSEKEY_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    ATTACHMENTS_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    CANCELREASON_FIELD_NUMBER: _ClassVar[int]
    NOTE_FIELD_NUMBER: _ClassVar[int]
    licenseId: str
    licenseKey: str
    title: str
    message: str
    attachments: _containers.RepeatedScalarFieldContainer[str]
    status: str
    cancelReason: str
    note: str
    def __init__(self, licenseId: _Optional[str] = ..., licenseKey: _Optional[str] = ..., title: _Optional[str] = ..., message: _Optional[str] = ..., attachments: _Optional[_Iterable[str]] = ..., status: _Optional[str] = ..., cancelReason: _Optional[str] = ..., note: _Optional[str] = ...) -> None: ...

class ListTicketsRequest(_message.Message):
    __slots__ = ("licenseId", "licenseKey", "page", "limit", "search", "status")
    LICENSEID_FIELD_NUMBER: _ClassVar[int]
    LICENSEKEY_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    SEARCH_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    licenseId: str
    licenseKey: str
    page: int
    limit: int
    search: str
    status: str
    def __init__(self, licenseId: _Optional[str] = ..., licenseKey: _Optional[str] = ..., page: _Optional[int] = ..., limit: _Optional[int] = ..., search: _Optional[str] = ..., status: _Optional[str] = ...) -> None: ...

class GetTicketRequest(_message.Message):
    __slots__ = ("licenseId", "licenseKey", "ticketId")
    LICENSEID_FIELD_NUMBER: _ClassVar[int]
    LICENSEKEY_FIELD_NUMBER: _ClassVar[int]
    TICKETID_FIELD_NUMBER: _ClassVar[int]
    licenseId: str
    licenseKey: str
    ticketId: str
    def __init__(self, licenseId: _Optional[str] = ..., licenseKey: _Optional[str] = ..., ticketId: _Optional[str] = ...) -> None: ...

class Ticket(_message.Message):
    __slots__ = ("id", "licenseId", "title", "message", "attachments", "status", "cancelReason", "note", "createdAt", "updatedAt")
    ID_FIELD_NUMBER: _ClassVar[int]
    LICENSEID_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    ATTACHMENTS_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    CANCELREASON_FIELD_NUMBER: _ClassVar[int]
    NOTE_FIELD_NUMBER: _ClassVar[int]
    CREATEDAT_FIELD_NUMBER: _ClassVar[int]
    UPDATEDAT_FIELD_NUMBER: _ClassVar[int]
    id: str
    licenseId: str
    title: str
    message: str
    attachments: _containers.RepeatedScalarFieldContainer[str]
    status: str
    cancelReason: str
    note: str
    createdAt: str
    updatedAt: str
    def __init__(self, id: _Optional[str] = ..., licenseId: _Optional[str] = ..., title: _Optional[str] = ..., message: _Optional[str] = ..., attachments: _Optional[_Iterable[str]] = ..., status: _Optional[str] = ..., cancelReason: _Optional[str] = ..., note: _Optional[str] = ..., createdAt: _Optional[str] = ..., updatedAt: _Optional[str] = ...) -> None: ...

class TicketResponse(_message.Message):
    __slots__ = ("success", "message", "ticket")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    TICKET_FIELD_NUMBER: _ClassVar[int]
    success: bool
    message: str
    ticket: Ticket
    def __init__(self, success: _Optional[bool] = ..., message: _Optional[str] = ..., ticket: _Optional[_Union[Ticket, _Mapping]] = ...) -> None: ...

class ListTicketsResponse(_message.Message):
    __slots__ = ("success", "message", "tickets", "totalRecords", "totalPages", "currentPage", "pageSize")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    TICKETS_FIELD_NUMBER: _ClassVar[int]
    TOTALRECORDS_FIELD_NUMBER: _ClassVar[int]
    TOTALPAGES_FIELD_NUMBER: _ClassVar[int]
    CURRENTPAGE_FIELD_NUMBER: _ClassVar[int]
    PAGESIZE_FIELD_NUMBER: _ClassVar[int]
    success: bool
    message: str
    tickets: _containers.RepeatedCompositeFieldContainer[Ticket]
    totalRecords: int
    totalPages: int
    currentPage: int
    pageSize: int
    def __init__(self, success: _Optional[bool] = ..., message: _Optional[str] = ..., tickets: _Optional[_Iterable[_Union[Ticket, _Mapping]]] = ..., totalRecords: _Optional[int] = ..., totalPages: _Optional[int] = ..., currentPage: _Optional[int] = ..., pageSize: _Optional[int] = ...) -> None: ...

class InternInvitationMailRequest(_message.Message):
    __slots__ = ("to", "recipientName", "departmentName", "position", "inviterName", "accountEmail", "tempPassword", "encryptedJoinKey", "startDate", "endDate", "expiresAt", "actionUrl")
    TO_FIELD_NUMBER: _ClassVar[int]
    RECIPIENTNAME_FIELD_NUMBER: _ClassVar[int]
    DEPARTMENTNAME_FIELD_NUMBER: _ClassVar[int]
    POSITION_FIELD_NUMBER: _ClassVar[int]
    INVITERNAME_FIELD_NUMBER: _ClassVar[int]
    ACCOUNTEMAIL_FIELD_NUMBER: _ClassVar[int]
    TEMPPASSWORD_FIELD_NUMBER: _ClassVar[int]
    ENCRYPTEDJOINKEY_FIELD_NUMBER: _ClassVar[int]
    STARTDATE_FIELD_NUMBER: _ClassVar[int]
    ENDDATE_FIELD_NUMBER: _ClassVar[int]
    EXPIRESAT_FIELD_NUMBER: _ClassVar[int]
    ACTIONURL_FIELD_NUMBER: _ClassVar[int]
    to: str
    recipientName: str
    departmentName: str
    position: str
    inviterName: str
    accountEmail: str
    tempPassword: str
    encryptedJoinKey: str
    startDate: str
    endDate: str
    expiresAt: str
    actionUrl: str
    def __init__(self, to: _Optional[str] = ..., recipientName: _Optional[str] = ..., departmentName: _Optional[str] = ..., position: _Optional[str] = ..., inviterName: _Optional[str] = ..., accountEmail: _Optional[str] = ..., tempPassword: _Optional[str] = ..., encryptedJoinKey: _Optional[str] = ..., startDate: _Optional[str] = ..., endDate: _Optional[str] = ..., expiresAt: _Optional[str] = ..., actionUrl: _Optional[str] = ...) -> None: ...

class InterviewInvitationMailRequest(_message.Message):
    __slots__ = ("to", "candidateName", "positionTitle", "departmentName", "levelLabel", "scheduledStartAt", "expiresAt", "durationMinutes", "accessKey", "webJoinUrl", "iosAppUrl", "androidAppUrl", "introNote", "sessionCode")
    TO_FIELD_NUMBER: _ClassVar[int]
    CANDIDATENAME_FIELD_NUMBER: _ClassVar[int]
    POSITIONTITLE_FIELD_NUMBER: _ClassVar[int]
    DEPARTMENTNAME_FIELD_NUMBER: _ClassVar[int]
    LEVELLABEL_FIELD_NUMBER: _ClassVar[int]
    SCHEDULEDSTARTAT_FIELD_NUMBER: _ClassVar[int]
    EXPIRESAT_FIELD_NUMBER: _ClassVar[int]
    DURATIONMINUTES_FIELD_NUMBER: _ClassVar[int]
    ACCESSKEY_FIELD_NUMBER: _ClassVar[int]
    WEBJOINURL_FIELD_NUMBER: _ClassVar[int]
    IOSAPPURL_FIELD_NUMBER: _ClassVar[int]
    ANDROIDAPPURL_FIELD_NUMBER: _ClassVar[int]
    INTRONOTE_FIELD_NUMBER: _ClassVar[int]
    SESSIONCODE_FIELD_NUMBER: _ClassVar[int]
    to: str
    candidateName: str
    positionTitle: str
    departmentName: str
    levelLabel: str
    scheduledStartAt: str
    expiresAt: str
    durationMinutes: int
    accessKey: str
    webJoinUrl: str
    iosAppUrl: str
    androidAppUrl: str
    introNote: str
    sessionCode: str
    def __init__(self, to: _Optional[str] = ..., candidateName: _Optional[str] = ..., positionTitle: _Optional[str] = ..., departmentName: _Optional[str] = ..., levelLabel: _Optional[str] = ..., scheduledStartAt: _Optional[str] = ..., expiresAt: _Optional[str] = ..., durationMinutes: _Optional[int] = ..., accessKey: _Optional[str] = ..., webJoinUrl: _Optional[str] = ..., iosAppUrl: _Optional[str] = ..., androidAppUrl: _Optional[str] = ..., introNote: _Optional[str] = ..., sessionCode: _Optional[str] = ...) -> None: ...

class OfficeInvitationMailRequest(_message.Message):
    __slots__ = ("to", "recipientName", "companyName", "accountEmail", "actionUrl", "expiresAt", "encryptedJoinKey", "departmentName", "position", "inviterName", "iosAppUrl", "androidAppUrl")
    TO_FIELD_NUMBER: _ClassVar[int]
    RECIPIENTNAME_FIELD_NUMBER: _ClassVar[int]
    COMPANYNAME_FIELD_NUMBER: _ClassVar[int]
    ACCOUNTEMAIL_FIELD_NUMBER: _ClassVar[int]
    ACTIONURL_FIELD_NUMBER: _ClassVar[int]
    EXPIRESAT_FIELD_NUMBER: _ClassVar[int]
    ENCRYPTEDJOINKEY_FIELD_NUMBER: _ClassVar[int]
    DEPARTMENTNAME_FIELD_NUMBER: _ClassVar[int]
    POSITION_FIELD_NUMBER: _ClassVar[int]
    INVITERNAME_FIELD_NUMBER: _ClassVar[int]
    IOSAPPURL_FIELD_NUMBER: _ClassVar[int]
    ANDROIDAPPURL_FIELD_NUMBER: _ClassVar[int]
    to: str
    recipientName: str
    companyName: str
    accountEmail: str
    actionUrl: str
    expiresAt: str
    encryptedJoinKey: str
    departmentName: str
    position: str
    inviterName: str
    iosAppUrl: str
    androidAppUrl: str
    def __init__(self, to: _Optional[str] = ..., recipientName: _Optional[str] = ..., companyName: _Optional[str] = ..., accountEmail: _Optional[str] = ..., actionUrl: _Optional[str] = ..., expiresAt: _Optional[str] = ..., encryptedJoinKey: _Optional[str] = ..., departmentName: _Optional[str] = ..., position: _Optional[str] = ..., inviterName: _Optional[str] = ..., iosAppUrl: _Optional[str] = ..., androidAppUrl: _Optional[str] = ...) -> None: ...

class OrderReturnSigningMailRequest(_message.Message):
    __slots__ = ("to", "signerName", "returnId", "orderId", "actionUrl", "expiresAt")
    TO_FIELD_NUMBER: _ClassVar[int]
    SIGNERNAME_FIELD_NUMBER: _ClassVar[int]
    RETURNID_FIELD_NUMBER: _ClassVar[int]
    ORDERID_FIELD_NUMBER: _ClassVar[int]
    ACTIONURL_FIELD_NUMBER: _ClassVar[int]
    EXPIRESAT_FIELD_NUMBER: _ClassVar[int]
    to: str
    signerName: str
    returnId: str
    orderId: str
    actionUrl: str
    expiresAt: str
    def __init__(self, to: _Optional[str] = ..., signerName: _Optional[str] = ..., returnId: _Optional[str] = ..., orderId: _Optional[str] = ..., actionUrl: _Optional[str] = ..., expiresAt: _Optional[str] = ...) -> None: ...

class MailSendResponse(_message.Message):
    __slots__ = ("success", "message", "messageId")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    MESSAGEID_FIELD_NUMBER: _ClassVar[int]
    success: bool
    message: str
    messageId: str
    def __init__(self, success: _Optional[bool] = ..., message: _Optional[str] = ..., messageId: _Optional[str] = ...) -> None: ...

class S3UploadRequest(_message.Message):
    __slots__ = ("file", "mimeType", "originalName", "fileSize", "folder", "clientId", "uploadedBy", "description", "visibility")
    FILE_FIELD_NUMBER: _ClassVar[int]
    MIMETYPE_FIELD_NUMBER: _ClassVar[int]
    ORIGINALNAME_FIELD_NUMBER: _ClassVar[int]
    FILESIZE_FIELD_NUMBER: _ClassVar[int]
    FOLDER_FIELD_NUMBER: _ClassVar[int]
    CLIENTID_FIELD_NUMBER: _ClassVar[int]
    UPLOADEDBY_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    VISIBILITY_FIELD_NUMBER: _ClassVar[int]
    file: bytes
    mimeType: str
    originalName: str
    fileSize: int
    folder: str
    clientId: str
    uploadedBy: str
    description: str
    visibility: str
    def __init__(self, file: _Optional[bytes] = ..., mimeType: _Optional[str] = ..., originalName: _Optional[str] = ..., fileSize: _Optional[int] = ..., folder: _Optional[str] = ..., clientId: _Optional[str] = ..., uploadedBy: _Optional[str] = ..., description: _Optional[str] = ..., visibility: _Optional[str] = ...) -> None: ...

class S3UploadJobResponse(_message.Message):
    __slots__ = ("success", "message", "jobId", "key", "status")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    JOBID_FIELD_NUMBER: _ClassVar[int]
    KEY_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    success: bool
    message: str
    jobId: str
    key: str
    status: str
    def __init__(self, success: _Optional[bool] = ..., message: _Optional[str] = ..., jobId: _Optional[str] = ..., key: _Optional[str] = ..., status: _Optional[str] = ...) -> None: ...

class S3UploadJobRequest(_message.Message):
    __slots__ = ("jobId",)
    JOBID_FIELD_NUMBER: _ClassVar[int]
    jobId: str
    def __init__(self, jobId: _Optional[str] = ...) -> None: ...

class S3UploadResult(_message.Message):
    __slots__ = ("key", "url", "etag", "recordId", "reused")
    KEY_FIELD_NUMBER: _ClassVar[int]
    URL_FIELD_NUMBER: _ClassVar[int]
    ETAG_FIELD_NUMBER: _ClassVar[int]
    RECORDID_FIELD_NUMBER: _ClassVar[int]
    REUSED_FIELD_NUMBER: _ClassVar[int]
    key: str
    url: str
    etag: str
    recordId: str
    reused: bool
    def __init__(self, key: _Optional[str] = ..., url: _Optional[str] = ..., etag: _Optional[str] = ..., recordId: _Optional[str] = ..., reused: _Optional[bool] = ...) -> None: ...

class S3UploadJobStatusResponse(_message.Message):
    __slots__ = ("success", "message", "jobId", "status", "progress", "shouldPoll", "result", "failedReason")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    JOBID_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    PROGRESS_FIELD_NUMBER: _ClassVar[int]
    SHOULDPOLL_FIELD_NUMBER: _ClassVar[int]
    RESULT_FIELD_NUMBER: _ClassVar[int]
    FAILEDREASON_FIELD_NUMBER: _ClassVar[int]
    success: bool
    message: str
    jobId: str
    status: str
    progress: int
    shouldPoll: bool
    result: S3UploadResult
    failedReason: str
    def __init__(self, success: _Optional[bool] = ..., message: _Optional[str] = ..., jobId: _Optional[str] = ..., status: _Optional[str] = ..., progress: _Optional[int] = ..., shouldPoll: _Optional[bool] = ..., result: _Optional[_Union[S3UploadResult, _Mapping]] = ..., failedReason: _Optional[str] = ...) -> None: ...

class S3ObjectRequest(_message.Message):
    __slots__ = ("key",)
    KEY_FIELD_NUMBER: _ClassVar[int]
    key: str
    def __init__(self, key: _Optional[str] = ...) -> None: ...

class S3DownloadChunk(_message.Message):
    __slots__ = ("data", "contentType", "contentLength", "etag")
    DATA_FIELD_NUMBER: _ClassVar[int]
    CONTENTTYPE_FIELD_NUMBER: _ClassVar[int]
    CONTENTLENGTH_FIELD_NUMBER: _ClassVar[int]
    ETAG_FIELD_NUMBER: _ClassVar[int]
    data: bytes
    contentType: str
    contentLength: int
    etag: str
    def __init__(self, data: _Optional[bytes] = ..., contentType: _Optional[str] = ..., contentLength: _Optional[int] = ..., etag: _Optional[str] = ...) -> None: ...

class S3ObjectMetadataResponse(_message.Message):
    __slots__ = ("key", "contentType", "contentLength", "lastModified", "metadata", "etag")
    class MetadataEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: str
        def __init__(self, key: _Optional[str] = ..., value: _Optional[str] = ...) -> None: ...
    KEY_FIELD_NUMBER: _ClassVar[int]
    CONTENTTYPE_FIELD_NUMBER: _ClassVar[int]
    CONTENTLENGTH_FIELD_NUMBER: _ClassVar[int]
    LASTMODIFIED_FIELD_NUMBER: _ClassVar[int]
    METADATA_FIELD_NUMBER: _ClassVar[int]
    ETAG_FIELD_NUMBER: _ClassVar[int]
    key: str
    contentType: str
    contentLength: int
    lastModified: str
    metadata: _containers.ScalarMap[str, str]
    etag: str
    def __init__(self, key: _Optional[str] = ..., contentType: _Optional[str] = ..., contentLength: _Optional[int] = ..., lastModified: _Optional[str] = ..., metadata: _Optional[_Mapping[str, str]] = ..., etag: _Optional[str] = ...) -> None: ...

class S3DeleteObjectResponse(_message.Message):
    __slots__ = ("success", "deletedRecord")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    DELETEDRECORD_FIELD_NUMBER: _ClassVar[int]
    success: bool
    deletedRecord: bool
    def __init__(self, success: _Optional[bool] = ..., deletedRecord: _Optional[bool] = ...) -> None: ...

class S3PresignedUploadRequest(_message.Message):
    __slots__ = ("originalName", "mimeType", "fileSize", "folder", "expiresIn")
    ORIGINALNAME_FIELD_NUMBER: _ClassVar[int]
    MIMETYPE_FIELD_NUMBER: _ClassVar[int]
    FILESIZE_FIELD_NUMBER: _ClassVar[int]
    FOLDER_FIELD_NUMBER: _ClassVar[int]
    EXPIRESIN_FIELD_NUMBER: _ClassVar[int]
    originalName: str
    mimeType: str
    fileSize: int
    folder: str
    expiresIn: int
    def __init__(self, originalName: _Optional[str] = ..., mimeType: _Optional[str] = ..., fileSize: _Optional[int] = ..., folder: _Optional[str] = ..., expiresIn: _Optional[int] = ...) -> None: ...

class S3PresignedUploadResponse(_message.Message):
    __slots__ = ("success", "message", "key", "uploadUrl", "resolvedMimeType", "expiresIn", "s3Url")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    KEY_FIELD_NUMBER: _ClassVar[int]
    UPLOADURL_FIELD_NUMBER: _ClassVar[int]
    RESOLVEDMIMETYPE_FIELD_NUMBER: _ClassVar[int]
    EXPIRESIN_FIELD_NUMBER: _ClassVar[int]
    S3URL_FIELD_NUMBER: _ClassVar[int]
    success: bool
    message: str
    key: str
    uploadUrl: str
    resolvedMimeType: str
    expiresIn: int
    s3Url: str
    def __init__(self, success: _Optional[bool] = ..., message: _Optional[str] = ..., key: _Optional[str] = ..., uploadUrl: _Optional[str] = ..., resolvedMimeType: _Optional[str] = ..., expiresIn: _Optional[int] = ..., s3Url: _Optional[str] = ...) -> None: ...

class S3FinalizeDirectUploadRequest(_message.Message):
    __slots__ = ("key", "originalName", "mimeType", "folder", "clientId", "uploadedBy", "description", "visibility", "maxAllowedBytes")
    KEY_FIELD_NUMBER: _ClassVar[int]
    ORIGINALNAME_FIELD_NUMBER: _ClassVar[int]
    MIMETYPE_FIELD_NUMBER: _ClassVar[int]
    FOLDER_FIELD_NUMBER: _ClassVar[int]
    CLIENTID_FIELD_NUMBER: _ClassVar[int]
    UPLOADEDBY_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    VISIBILITY_FIELD_NUMBER: _ClassVar[int]
    MAXALLOWEDBYTES_FIELD_NUMBER: _ClassVar[int]
    key: str
    originalName: str
    mimeType: str
    folder: str
    clientId: str
    uploadedBy: str
    description: str
    visibility: str
    maxAllowedBytes: int
    def __init__(self, key: _Optional[str] = ..., originalName: _Optional[str] = ..., mimeType: _Optional[str] = ..., folder: _Optional[str] = ..., clientId: _Optional[str] = ..., uploadedBy: _Optional[str] = ..., description: _Optional[str] = ..., visibility: _Optional[str] = ..., maxAllowedBytes: _Optional[int] = ...) -> None: ...

class S3FinalizeDirectUploadResponse(_message.Message):
    __slots__ = ("success", "message", "key", "url", "etag", "recordId", "fileSize", "mimeType", "reused")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    KEY_FIELD_NUMBER: _ClassVar[int]
    URL_FIELD_NUMBER: _ClassVar[int]
    ETAG_FIELD_NUMBER: _ClassVar[int]
    RECORDID_FIELD_NUMBER: _ClassVar[int]
    FILESIZE_FIELD_NUMBER: _ClassVar[int]
    MIMETYPE_FIELD_NUMBER: _ClassVar[int]
    REUSED_FIELD_NUMBER: _ClassVar[int]
    success: bool
    message: str
    key: str
    url: str
    etag: str
    recordId: str
    fileSize: int
    mimeType: str
    reused: bool
    def __init__(self, success: _Optional[bool] = ..., message: _Optional[str] = ..., key: _Optional[str] = ..., url: _Optional[str] = ..., etag: _Optional[str] = ..., recordId: _Optional[str] = ..., fileSize: _Optional[int] = ..., mimeType: _Optional[str] = ..., reused: _Optional[bool] = ...) -> None: ...

class EnsureConversationRequest(_message.Message):
    __slots__ = ("creatorId", "type", "name", "avatarUrl", "memberIds", "scopeSystem", "companyId", "contextType", "contextId")
    CREATORID_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    AVATARURL_FIELD_NUMBER: _ClassVar[int]
    MEMBERIDS_FIELD_NUMBER: _ClassVar[int]
    SCOPESYSTEM_FIELD_NUMBER: _ClassVar[int]
    COMPANYID_FIELD_NUMBER: _ClassVar[int]
    CONTEXTTYPE_FIELD_NUMBER: _ClassVar[int]
    CONTEXTID_FIELD_NUMBER: _ClassVar[int]
    creatorId: str
    type: str
    name: str
    avatarUrl: str
    memberIds: _containers.RepeatedScalarFieldContainer[str]
    scopeSystem: str
    companyId: str
    contextType: str
    contextId: str
    def __init__(self, creatorId: _Optional[str] = ..., type: _Optional[str] = ..., name: _Optional[str] = ..., avatarUrl: _Optional[str] = ..., memberIds: _Optional[_Iterable[str]] = ..., scopeSystem: _Optional[str] = ..., companyId: _Optional[str] = ..., contextType: _Optional[str] = ..., contextId: _Optional[str] = ...) -> None: ...

class ChatConversationResponse(_message.Message):
    __slots__ = ("success", "message", "conversationId", "conversationJson")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    CONVERSATIONID_FIELD_NUMBER: _ClassVar[int]
    CONVERSATIONJSON_FIELD_NUMBER: _ClassVar[int]
    success: bool
    message: str
    conversationId: str
    conversationJson: str
    def __init__(self, success: _Optional[bool] = ..., message: _Optional[str] = ..., conversationId: _Optional[str] = ..., conversationJson: _Optional[str] = ...) -> None: ...

class GrpcAttachmentInput(_message.Message):
    __slots__ = ("fileName", "fileUrl", "s3AssetId", "s3Key", "fileType", "mimeType", "fileSize", "thumbnailUrl", "width", "height", "blurhash", "durationMs")
    FILENAME_FIELD_NUMBER: _ClassVar[int]
    FILEURL_FIELD_NUMBER: _ClassVar[int]
    S3ASSETID_FIELD_NUMBER: _ClassVar[int]
    S3KEY_FIELD_NUMBER: _ClassVar[int]
    FILETYPE_FIELD_NUMBER: _ClassVar[int]
    MIMETYPE_FIELD_NUMBER: _ClassVar[int]
    FILESIZE_FIELD_NUMBER: _ClassVar[int]
    THUMBNAILURL_FIELD_NUMBER: _ClassVar[int]
    WIDTH_FIELD_NUMBER: _ClassVar[int]
    HEIGHT_FIELD_NUMBER: _ClassVar[int]
    BLURHASH_FIELD_NUMBER: _ClassVar[int]
    DURATIONMS_FIELD_NUMBER: _ClassVar[int]
    fileName: str
    fileUrl: str
    s3AssetId: str
    s3Key: str
    fileType: str
    mimeType: str
    fileSize: int
    thumbnailUrl: str
    width: int
    height: int
    blurhash: str
    durationMs: int
    def __init__(self, fileName: _Optional[str] = ..., fileUrl: _Optional[str] = ..., s3AssetId: _Optional[str] = ..., s3Key: _Optional[str] = ..., fileType: _Optional[str] = ..., mimeType: _Optional[str] = ..., fileSize: _Optional[int] = ..., thumbnailUrl: _Optional[str] = ..., width: _Optional[int] = ..., height: _Optional[int] = ..., blurhash: _Optional[str] = ..., durationMs: _Optional[int] = ...) -> None: ...

class GrpcSendMessageRequest(_message.Message):
    __slots__ = ("conversationId", "senderId", "type", "content", "replyToId", "metadataJson", "clientMessageId", "attachments")
    CONVERSATIONID_FIELD_NUMBER: _ClassVar[int]
    SENDERID_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    CONTENT_FIELD_NUMBER: _ClassVar[int]
    REPLYTOID_FIELD_NUMBER: _ClassVar[int]
    METADATAJSON_FIELD_NUMBER: _ClassVar[int]
    CLIENTMESSAGEID_FIELD_NUMBER: _ClassVar[int]
    ATTACHMENTS_FIELD_NUMBER: _ClassVar[int]
    conversationId: str
    senderId: str
    type: str
    content: str
    replyToId: str
    metadataJson: str
    clientMessageId: str
    attachments: _containers.RepeatedCompositeFieldContainer[GrpcAttachmentInput]
    def __init__(self, conversationId: _Optional[str] = ..., senderId: _Optional[str] = ..., type: _Optional[str] = ..., content: _Optional[str] = ..., replyToId: _Optional[str] = ..., metadataJson: _Optional[str] = ..., clientMessageId: _Optional[str] = ..., attachments: _Optional[_Iterable[_Union[GrpcAttachmentInput, _Mapping]]] = ...) -> None: ...

class SendEntityMessageRequest(_message.Message):
    __slots__ = ("conversationId", "senderId", "recipientIds", "content", "entityType", "sourceSystem", "entityId", "entityCode", "companyId", "snapshotJson", "navigationPath", "primarySystem", "fallbackPathsJson", "clientMessageId")
    CONVERSATIONID_FIELD_NUMBER: _ClassVar[int]
    SENDERID_FIELD_NUMBER: _ClassVar[int]
    RECIPIENTIDS_FIELD_NUMBER: _ClassVar[int]
    CONTENT_FIELD_NUMBER: _ClassVar[int]
    ENTITYTYPE_FIELD_NUMBER: _ClassVar[int]
    SOURCESYSTEM_FIELD_NUMBER: _ClassVar[int]
    ENTITYID_FIELD_NUMBER: _ClassVar[int]
    ENTITYCODE_FIELD_NUMBER: _ClassVar[int]
    COMPANYID_FIELD_NUMBER: _ClassVar[int]
    SNAPSHOTJSON_FIELD_NUMBER: _ClassVar[int]
    NAVIGATIONPATH_FIELD_NUMBER: _ClassVar[int]
    PRIMARYSYSTEM_FIELD_NUMBER: _ClassVar[int]
    FALLBACKPATHSJSON_FIELD_NUMBER: _ClassVar[int]
    CLIENTMESSAGEID_FIELD_NUMBER: _ClassVar[int]
    conversationId: str
    senderId: str
    recipientIds: _containers.RepeatedScalarFieldContainer[str]
    content: str
    entityType: str
    sourceSystem: str
    entityId: str
    entityCode: str
    companyId: str
    snapshotJson: str
    navigationPath: str
    primarySystem: str
    fallbackPathsJson: str
    clientMessageId: str
    def __init__(self, conversationId: _Optional[str] = ..., senderId: _Optional[str] = ..., recipientIds: _Optional[_Iterable[str]] = ..., content: _Optional[str] = ..., entityType: _Optional[str] = ..., sourceSystem: _Optional[str] = ..., entityId: _Optional[str] = ..., entityCode: _Optional[str] = ..., companyId: _Optional[str] = ..., snapshotJson: _Optional[str] = ..., navigationPath: _Optional[str] = ..., primarySystem: _Optional[str] = ..., fallbackPathsJson: _Optional[str] = ..., clientMessageId: _Optional[str] = ...) -> None: ...

class ChatMessageResponse(_message.Message):
    __slots__ = ("success", "message", "conversationId", "messageId", "messageJson")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    CONVERSATIONID_FIELD_NUMBER: _ClassVar[int]
    MESSAGEID_FIELD_NUMBER: _ClassVar[int]
    MESSAGEJSON_FIELD_NUMBER: _ClassVar[int]
    success: bool
    message: str
    conversationId: str
    messageId: str
    messageJson: str
    def __init__(self, success: _Optional[bool] = ..., message: _Optional[str] = ..., conversationId: _Optional[str] = ..., messageId: _Optional[str] = ..., messageJson: _Optional[str] = ...) -> None: ...

class UpdateEntityCardSnapshotRequest(_message.Message):
    __slots__ = ("conversationId", "messageId", "entityType", "entityId", "sourceSystem", "snapshotPatchJson", "navigationPatchJson")
    CONVERSATIONID_FIELD_NUMBER: _ClassVar[int]
    MESSAGEID_FIELD_NUMBER: _ClassVar[int]
    ENTITYTYPE_FIELD_NUMBER: _ClassVar[int]
    ENTITYID_FIELD_NUMBER: _ClassVar[int]
    SOURCESYSTEM_FIELD_NUMBER: _ClassVar[int]
    SNAPSHOTPATCHJSON_FIELD_NUMBER: _ClassVar[int]
    NAVIGATIONPATCHJSON_FIELD_NUMBER: _ClassVar[int]
    conversationId: str
    messageId: str
    entityType: str
    entityId: str
    sourceSystem: str
    snapshotPatchJson: str
    navigationPatchJson: str
    def __init__(self, conversationId: _Optional[str] = ..., messageId: _Optional[str] = ..., entityType: _Optional[str] = ..., entityId: _Optional[str] = ..., sourceSystem: _Optional[str] = ..., snapshotPatchJson: _Optional[str] = ..., navigationPatchJson: _Optional[str] = ...) -> None: ...

class UpdateEntityCardSnapshotResponse(_message.Message):
    __slots__ = ("success", "message", "updatedCount", "updatedMessageIds")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    UPDATEDCOUNT_FIELD_NUMBER: _ClassVar[int]
    UPDATEDMESSAGEIDS_FIELD_NUMBER: _ClassVar[int]
    success: bool
    message: str
    updatedCount: int
    updatedMessageIds: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, success: _Optional[bool] = ..., message: _Optional[str] = ..., updatedCount: _Optional[int] = ..., updatedMessageIds: _Optional[_Iterable[str]] = ...) -> None: ...

class UserChatSummaryRequest(_message.Message):
    __slots__ = ("userId", "limit", "scopeSystem", "companyId")
    USERID_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    SCOPESYSTEM_FIELD_NUMBER: _ClassVar[int]
    COMPANYID_FIELD_NUMBER: _ClassVar[int]
    userId: str
    limit: int
    scopeSystem: str
    companyId: str
    def __init__(self, userId: _Optional[str] = ..., limit: _Optional[int] = ..., scopeSystem: _Optional[str] = ..., companyId: _Optional[str] = ...) -> None: ...

class UserChatSummaryResponse(_message.Message):
    __slots__ = ("success", "userId", "totalUnreadMessages", "totalMentionCount", "unreadConversationsCount", "totalConversations", "summaryJson")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    USERID_FIELD_NUMBER: _ClassVar[int]
    TOTALUNREADMESSAGES_FIELD_NUMBER: _ClassVar[int]
    TOTALMENTIONCOUNT_FIELD_NUMBER: _ClassVar[int]
    UNREADCONVERSATIONSCOUNT_FIELD_NUMBER: _ClassVar[int]
    TOTALCONVERSATIONS_FIELD_NUMBER: _ClassVar[int]
    SUMMARYJSON_FIELD_NUMBER: _ClassVar[int]
    success: bool
    userId: str
    totalUnreadMessages: int
    totalMentionCount: int
    unreadConversationsCount: int
    totalConversations: int
    summaryJson: str
    def __init__(self, success: _Optional[bool] = ..., userId: _Optional[str] = ..., totalUnreadMessages: _Optional[int] = ..., totalMentionCount: _Optional[int] = ..., unreadConversationsCount: _Optional[int] = ..., totalConversations: _Optional[int] = ..., summaryJson: _Optional[str] = ...) -> None: ...

class SyncConversationMembersRequest(_message.Message):
    __slots__ = ("conversationId", "memberIds", "mode")
    CONVERSATIONID_FIELD_NUMBER: _ClassVar[int]
    MEMBERIDS_FIELD_NUMBER: _ClassVar[int]
    MODE_FIELD_NUMBER: _ClassVar[int]
    conversationId: str
    memberIds: _containers.RepeatedScalarFieldContainer[str]
    mode: str
    def __init__(self, conversationId: _Optional[str] = ..., memberIds: _Optional[_Iterable[str]] = ..., mode: _Optional[str] = ...) -> None: ...

class SyncConversationMembersResponse(_message.Message):
    __slots__ = ("success", "conversationId", "addedUserIds", "removedUserIds")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    CONVERSATIONID_FIELD_NUMBER: _ClassVar[int]
    ADDEDUSERIDS_FIELD_NUMBER: _ClassVar[int]
    REMOVEDUSERIDS_FIELD_NUMBER: _ClassVar[int]
    success: bool
    conversationId: str
    addedUserIds: _containers.RepeatedScalarFieldContainer[str]
    removedUserIds: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, success: _Optional[bool] = ..., conversationId: _Optional[str] = ..., addedUserIds: _Optional[_Iterable[str]] = ..., removedUserIds: _Optional[_Iterable[str]] = ...) -> None: ...

class RecallMessageRequest(_message.Message):
    __slots__ = ("messageId", "userId")
    MESSAGEID_FIELD_NUMBER: _ClassVar[int]
    USERID_FIELD_NUMBER: _ClassVar[int]
    messageId: str
    userId: str
    def __init__(self, messageId: _Optional[str] = ..., userId: _Optional[str] = ...) -> None: ...

class RecallMessageResponse(_message.Message):
    __slots__ = ("success", "message", "messageId")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    MESSAGEID_FIELD_NUMBER: _ClassVar[int]
    success: bool
    message: str
    messageId: str
    def __init__(self, success: _Optional[bool] = ..., message: _Optional[str] = ..., messageId: _Optional[str] = ...) -> None: ...

class DeleteMessageForMeRequest(_message.Message):
    __slots__ = ("messageId", "userId")
    MESSAGEID_FIELD_NUMBER: _ClassVar[int]
    USERID_FIELD_NUMBER: _ClassVar[int]
    messageId: str
    userId: str
    def __init__(self, messageId: _Optional[str] = ..., userId: _Optional[str] = ...) -> None: ...

class DeleteMessageForMeResponse(_message.Message):
    __slots__ = ("success", "message", "messageId")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    MESSAGEID_FIELD_NUMBER: _ClassVar[int]
    success: bool
    message: str
    messageId: str
    def __init__(self, success: _Optional[bool] = ..., message: _Optional[str] = ..., messageId: _Optional[str] = ...) -> None: ...

class SyncInternGroupMembersRequest(_message.Message):
    __slots__ = ("addUserIds", "removeUserIds", "leaderUserIds")
    ADDUSERIDS_FIELD_NUMBER: _ClassVar[int]
    REMOVEUSERIDS_FIELD_NUMBER: _ClassVar[int]
    LEADERUSERIDS_FIELD_NUMBER: _ClassVar[int]
    addUserIds: _containers.RepeatedScalarFieldContainer[str]
    removeUserIds: _containers.RepeatedScalarFieldContainer[str]
    leaderUserIds: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, addUserIds: _Optional[_Iterable[str]] = ..., removeUserIds: _Optional[_Iterable[str]] = ..., leaderUserIds: _Optional[_Iterable[str]] = ...) -> None: ...

class SyncInternGroupMembersResponse(_message.Message):
    __slots__ = ("success", "conversationId", "addedUserIds", "removedUserIds")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    CONVERSATIONID_FIELD_NUMBER: _ClassVar[int]
    ADDEDUSERIDS_FIELD_NUMBER: _ClassVar[int]
    REMOVEDUSERIDS_FIELD_NUMBER: _ClassVar[int]
    success: bool
    conversationId: str
    addedUserIds: _containers.RepeatedScalarFieldContainer[str]
    removedUserIds: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, success: _Optional[bool] = ..., conversationId: _Optional[str] = ..., addedUserIds: _Optional[_Iterable[str]] = ..., removedUserIds: _Optional[_Iterable[str]] = ...) -> None: ...
