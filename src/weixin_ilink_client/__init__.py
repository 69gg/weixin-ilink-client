"""Typed asynchronous client for the WeChat iLink ClawBot protocol."""

from weixin_ilink_client.auth import QrLoginManager
from weixin_ilink_client.client import (
    AsyncWeixinIlinkClient,
    ClientOptions,
    MessageHandler,
)
from weixin_ilink_client.constants import (
    DEFAULT_API_BASE_URL,
    DEFAULT_CDN_BASE_URL,
    PROTOCOL_COMPAT_VERSION,
)
from weixin_ilink_client.errors import (
    ApiError,
    AuthenticationError,
    ConfigurationError,
    HttpError,
    MediaError,
    MediaTooLargeError,
    ProtocolError,
    RequestTimeoutError,
    SessionPausedError,
    TransportError,
    UnsupportedCapabilityError,
    WeixinIlinkError,
)
from weixin_ilink_client.protocol import IlinkTransport, sanitize_bot_agent
from weixin_ilink_client.state import (
    JsonCredentialStore,
    JsonStateStore,
    MemoryStateStore,
    StateStore,
    default_state_dir,
)
from weixin_ilink_client.types import (
    DownloadedMedia,
    InboundMessage,
    MediaKind,
    MessageItem,
    MessageItemType,
    QrLoginSession,
    QrPollResult,
    QrStatus,
    SendReceipt,
    UpdateBatch,
    WeixinCredentials,
)

__all__ = [
    "DEFAULT_API_BASE_URL",
    "DEFAULT_CDN_BASE_URL",
    "PROTOCOL_COMPAT_VERSION",
    "ApiError",
    "AsyncWeixinIlinkClient",
    "AuthenticationError",
    "ClientOptions",
    "ConfigurationError",
    "DownloadedMedia",
    "HttpError",
    "IlinkTransport",
    "InboundMessage",
    "JsonCredentialStore",
    "JsonStateStore",
    "MediaError",
    "MediaKind",
    "MediaTooLargeError",
    "MemoryStateStore",
    "MessageHandler",
    "MessageItem",
    "MessageItemType",
    "ProtocolError",
    "QrLoginManager",
    "QrLoginSession",
    "QrPollResult",
    "QrStatus",
    "RequestTimeoutError",
    "SendReceipt",
    "SessionPausedError",
    "StateStore",
    "TransportError",
    "UnsupportedCapabilityError",
    "UpdateBatch",
    "WeixinCredentials",
    "WeixinIlinkError",
    "default_state_dir",
    "sanitize_bot_agent",
]
