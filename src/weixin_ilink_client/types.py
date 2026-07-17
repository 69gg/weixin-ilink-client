"""Typed public data models for QR login, messages, and media."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from typing import Any, TypeAlias

from weixin_ilink_client.constants import (
    DEFAULT_VOICE_BITS_PER_SAMPLE,
    DEFAULT_VOICE_SAMPLE_RATE,
)

_MAX_REFERENCE_DEPTH = 3


class QrStatus(StrEnum):
    """Statuses returned by ``get_qrcode_status``."""

    WAIT = "wait"
    SCANNED = "scaned"
    CONFIRMED = "confirmed"
    EXPIRED = "expired"
    SCANNED_REDIRECT = "scaned_but_redirect"
    NEED_VERIFY_CODE = "need_verifycode"
    VERIFY_CODE_BLOCKED = "verify_code_blocked"
    ALREADY_BOUND = "binded_redirect"


class MessageType(IntEnum):
    NONE = 0
    USER = 1
    BOT = 2


class MessageState(IntEnum):
    NEW = 0
    GENERATING = 1
    FINISH = 2


class MessageItemType(IntEnum):
    NONE = 0
    TEXT = 1
    IMAGE = 2
    VOICE = 3
    FILE = 4
    VIDEO = 5
    TOOL_CALL_START = 11
    TOOL_CALL_RESULT = 12


class UploadMediaType(IntEnum):
    IMAGE = 1
    VIDEO = 2
    FILE = 3
    VOICE = 4


class TypingStatus(IntEnum):
    TYPING = 1
    CANCEL = 2


class MediaKind(StrEnum):
    IMAGE = "image"
    VIDEO = "video"
    FILE = "file"
    VOICE = "voice"


@dataclass(frozen=True, slots=True)
class WeixinCredentials:
    """Credentials issued after a confirmed QR login."""

    account_id: str
    bot_token: str
    base_url: str
    user_id: str


@dataclass(slots=True)
class QrLoginSession:
    """Mutable state for one short-lived QR login attempt."""

    session_id: str
    qrcode: str
    qrcode_url: str
    created_at: float
    current_base_url: str
    pending_verify_code: str | None = None
    refresh_count: int = 0


@dataclass(frozen=True, slots=True)
class QrPollResult:
    status: QrStatus
    message: str
    credentials: WeixinCredentials | None = None
    already_connected: bool = False


@dataclass(frozen=True, slots=True)
class CdnMedia:
    encrypt_query_param: str = ""
    aes_key: str = ""
    encrypt_type: int = 0
    full_url: str = ""

    @classmethod
    def from_mapping(cls, value: object) -> CdnMedia | None:
        if not isinstance(value, Mapping):
            return None
        return cls(
            encrypt_query_param=_string(value.get("encrypt_query_param")),
            aes_key=_string(value.get("aes_key")),
            encrypt_type=_integer(value.get("encrypt_type")),
            full_url=_string(value.get("full_url")),
        )


@dataclass(frozen=True, slots=True)
class MessageItem:
    type: MessageItemType
    msg_id: str = ""
    text: str = ""
    media: CdnMedia | None = None
    file_name: str = ""
    voice_transcript: str = ""
    voice_encoding: int = 0
    image_aes_key_hex: str = ""
    ref_msg: RefMessage | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    @property
    def media_kind(self) -> MediaKind | None:
        return {
            MessageItemType.IMAGE: MediaKind.IMAGE,
            MessageItemType.VIDEO: MediaKind.VIDEO,
            MessageItemType.FILE: MediaKind.FILE,
            MessageItemType.VOICE: MediaKind.VOICE,
        }.get(self.type)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> MessageItem:
        return cls._from_mapping(value, reference_depth=0)

    @classmethod
    def _from_mapping(
        cls,
        value: Mapping[str, Any],
        *,
        reference_depth: int,
    ) -> MessageItem:
        raw_type = _integer(value.get("type"))
        try:
            item_type = MessageItemType(raw_type)
        except ValueError:
            item_type = MessageItemType.NONE

        text_item = _mapping(value.get("text_item"))
        image_item = _mapping(value.get("image_item"))
        voice_item = _mapping(value.get("voice_item"))
        file_item = _mapping(value.get("file_item"))
        video_item = _mapping(value.get("video_item"))
        raw_ref_msg = _mapping(value.get("ref_msg"))

        media_source: Mapping[str, Any] = {}
        if item_type is MessageItemType.IMAGE:
            media_source = _mapping(image_item.get("media"))
        elif item_type is MessageItemType.VOICE:
            media_source = _mapping(voice_item.get("media"))
        elif item_type is MessageItemType.FILE:
            media_source = _mapping(file_item.get("media"))
        elif item_type is MessageItemType.VIDEO:
            media_source = _mapping(video_item.get("media"))

        ref_msg = (
            RefMessage._from_mapping(
                raw_ref_msg,
                reference_depth=reference_depth + 1,
            )
            if raw_ref_msg and reference_depth < _MAX_REFERENCE_DEPTH
            else None
        )

        return cls(
            type=item_type,
            msg_id=_string(value.get("msg_id")),
            text=_string(text_item.get("text")),
            media=CdnMedia.from_mapping(media_source) if media_source else None,
            file_name=_string(file_item.get("file_name")),
            voice_transcript=_string(voice_item.get("text")),
            voice_encoding=_integer(voice_item.get("encode_type")),
            image_aes_key_hex=_string(image_item.get("aeskey")),
            ref_msg=ref_msg,
            raw=dict(value),
        )


@dataclass(frozen=True, slots=True)
class RefMessage:
    """Quoted-message metadata embedded in a wire ``MessageItem``."""

    title: str = ""
    message_item: MessageItem | None = None

    @classmethod
    def from_text(cls, title: str, text: str) -> RefMessage:
        """Build a safe text preview for an outbound quoted reply."""

        return cls(
            title=title,
            message_item=MessageItem(type=MessageItemType.TEXT, text=text),
        )

    @classmethod
    def _from_mapping(
        cls,
        value: Mapping[str, Any],
        *,
        reference_depth: int,
    ) -> RefMessage:
        raw_item = value.get("message_item")
        message_item = (
            MessageItem._from_mapping(
                raw_item,
                reference_depth=reference_depth,
            )
            if isinstance(raw_item, Mapping)
            else None
        )
        return cls(
            title=_string(value.get("title")),
            message_item=message_item,
        )


@dataclass(frozen=True, slots=True)
class OutboundTextItem:
    """One outbound text item in a multi-item bot message."""

    text: str
    reference: RefMessage | None = None


@dataclass(frozen=True, slots=True)
class OutboundMediaItem:
    """One outbound media item in a multi-item bot message."""

    kind: MediaKind
    content: bytes
    file_name: str
    reference: RefMessage | None = None
    duration_ms: int | None = None
    sample_rate: int = DEFAULT_VOICE_SAMPLE_RATE
    bits_per_sample: int = DEFAULT_VOICE_BITS_PER_SAMPLE


OutboundMessageItem: TypeAlias = OutboundTextItem | OutboundMediaItem


@dataclass(frozen=True, slots=True)
class InboundMessage:
    account_id: str
    sequence: int
    message_id: str
    from_user_id: str
    to_user_id: str
    client_id: str
    created_at_ms: int
    session_id: str
    context_token: str
    items: tuple[MessageItem, ...]
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    @property
    def text(self) -> str:
        for item in self.items:
            if item.type is MessageItemType.TEXT and item.text:
                return item.text
            if item.type is MessageItemType.VOICE and item.voice_transcript:
                return item.voice_transcript
        return ""

    @property
    def deduplication_key(self) -> str:
        identity = self.message_id or self.client_id
        if identity:
            return f"{self.account_id}:{identity}"
        return f"{self.account_id}:{self.sequence}:{self.from_user_id}"

    @classmethod
    def from_mapping(cls, account_id: str, value: Mapping[str, Any]) -> InboundMessage:
        raw_items = value.get("item_list")
        items: list[MessageItem] = []
        if isinstance(raw_items, list):
            for raw_item in raw_items:
                if isinstance(raw_item, Mapping):
                    items.append(MessageItem.from_mapping(raw_item))
        return cls(
            account_id=account_id,
            sequence=_integer(value.get("seq")),
            message_id=_string(value.get("message_id")),
            from_user_id=_string(value.get("from_user_id")),
            to_user_id=_string(value.get("to_user_id")),
            client_id=_string(value.get("client_id")),
            created_at_ms=_integer(value.get("create_time_ms")),
            session_id=_string(value.get("session_id")),
            context_token=_string(value.get("context_token")),
            items=tuple(items),
            raw=dict(value),
        )


@dataclass(frozen=True, slots=True)
class UpdateBatch:
    account_id: str
    messages: tuple[InboundMessage, ...]
    previous_cursor: str
    next_cursor: str
    long_poll_timeout_ms: int | None = None


@dataclass(frozen=True, slots=True)
class SendReceipt:
    client_id: str


@dataclass(frozen=True, slots=True)
class UploadedMedia:
    kind: MediaKind
    file_key: str
    download_param: str
    aes_key: bytes
    plaintext_size: int
    ciphertext_size: int
    file_name: str


@dataclass(frozen=True, slots=True)
class DownloadedMedia:
    kind: MediaKind
    content: bytes
    content_type: str
    file_name: str


def _mapping(value: object) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    return {}


def _string(value: object) -> str:
    if value is None:
        return ""
    return str(value)


def _integer(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return 0
    return 0
