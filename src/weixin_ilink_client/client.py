"""High-level asynchronous iLink client."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Self

from weixin_ilink_client.constants import (
    DEFAULT_CDN_BASE_URL,
    DEFAULT_LONG_POLL_TIMEOUT_SECONDS,
    DEFAULT_MEDIA_MAX_BYTES,
    DEFAULT_STALE_TOKEN_PAUSE_SECONDS,
    DEFAULT_VOICE_BITS_PER_SAMPLE,
    DEFAULT_VOICE_SAMPLE_RATE,
    STALE_TOKEN_ERROR_CODE,
    TENCENT_SILK_HEADER,
)
from weixin_ilink_client.errors import (
    ApiError,
    ConfigurationError,
    MediaError,
    MediaTooLargeError,
    RequestTimeoutError,
    SessionPausedError,
    TransportError,
    UnsupportedCapabilityError,
)
from weixin_ilink_client.media import (
    download_media,
    upload_media,
    uploaded_media_item,
    uploaded_voice_item,
)
from weixin_ilink_client.protocol import IlinkTransport
from weixin_ilink_client.state import MemoryStateStore, StateStore
from weixin_ilink_client.types import (
    DownloadedMedia,
    InboundMessage,
    MediaKind,
    MessageItem,
    MessageItemType,
    MessageState,
    MessageType,
    OutboundMediaItem,
    OutboundMessageItem,
    OutboundTextItem,
    RefMessage,
    SendReceipt,
    TypingStatus,
    UpdateBatch,
    WeixinCredentials,
)

MessageHandler = Callable[[InboundMessage], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class ClientOptions:
    """Runtime behavior that integrations may tune without changing wire constants."""

    long_poll_timeout_seconds: float = DEFAULT_LONG_POLL_TIMEOUT_SECONDS
    stale_token_pause_seconds: float = DEFAULT_STALE_TOKEN_PAUSE_SECONDS
    retry_delay_seconds: float = 2.0
    failure_backoff_seconds: float = 30.0
    failures_before_backoff: int = 3
    media_max_bytes: int = DEFAULT_MEDIA_MAX_BYTES
    media_upload_attempts: int = 3
    media_upload_concurrency: int = 3
    cdn_base_url: str = DEFAULT_CDN_BASE_URL


class AsyncWeixinIlinkClient:
    """Authenticated client with durable cursors, context tokens, and deduplication."""

    def __init__(
        self,
        credentials: WeixinCredentials,
        *,
        transport: IlinkTransport | None = None,
        state_store: StateStore | None = None,
        options: ClientOptions | None = None,
    ) -> None:
        _validate_credentials(credentials)
        self.credentials = credentials
        self.transport = transport or IlinkTransport()
        self.state_store = state_store or MemoryStateStore()
        self.options = options or ClientOptions()
        self._typing_tickets: dict[str, str] = {}
        self._started = False
        self._closed = False

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: object,
    ) -> None:
        await self.aclose()

    async def start(self) -> None:
        if self._closed:
            raise RuntimeError("client is closed")
        if not self._started:
            await self.transport.notify_start(self.credentials)
            self._started = True

    async def poll_updates(
        self,
        *,
        cursor: str | None = None,
        timeout_seconds: float | None = None,
    ) -> UpdateBatch:
        """Fetch one update batch without committing its cursor."""

        await self._assert_session_active()
        previous_cursor = (
            cursor
            if cursor is not None
            else await self.state_store.get_cursor(self.credentials.account_id)
        )
        try:
            response = await self.transport.get_updates(
                self.credentials,
                cursor=previous_cursor,
                timeout_seconds=(
                    timeout_seconds
                    if timeout_seconds is not None
                    else self.options.long_poll_timeout_seconds
                ),
            )
        except RequestTimeoutError:
            return UpdateBatch(
                self.credentials.account_id,
                (),
                previous_cursor,
                previous_cursor,
            )

        code = _response_error_code(response)
        if code == STALE_TOKEN_ERROR_CODE:
            pause_until = time.time() + max(1.0, self.options.stale_token_pause_seconds)
            await self.state_store.set_pause_until(
                self.credentials.account_id, pause_until
            )
            raise SessionPausedError(pause_until - time.time())
        if code != 0:
            raise ApiError(code, "getupdates", _response_message(response))

        raw_messages = response.get("msgs")
        messages: list[InboundMessage] = []
        if isinstance(raw_messages, list):
            for value in raw_messages:
                if isinstance(value, Mapping):
                    messages.append(
                        InboundMessage.from_mapping(self.credentials.account_id, value)
                    )
        next_cursor = _optional_string(response.get("get_updates_buf"))
        raw_timeout = response.get("longpolling_timeout_ms")
        long_poll_timeout_ms = (
            raw_timeout
            if isinstance(raw_timeout, int)
            and not isinstance(raw_timeout, bool)
            and raw_timeout > 0
            else None
        )
        return UpdateBatch(
            account_id=self.credentials.account_id,
            messages=tuple(messages),
            previous_cursor=previous_cursor,
            next_cursor=next_cursor or previous_cursor,
            long_poll_timeout_ms=long_poll_timeout_ms,
        )

    async def commit_update_batch(self, batch: UpdateBatch) -> None:
        if batch.account_id != self.credentials.account_id:
            raise ConfigurationError("cannot commit a batch from another account")
        if batch.next_cursor:
            await self.state_store.set_cursor(
                self.credentials.account_id, batch.next_cursor
            )

    async def run(
        self,
        handler: MessageHandler,
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        """Run long polling until cancelled or ``stop_event`` is set."""

        await self.start()
        failures = 0
        next_timeout = self.options.long_poll_timeout_seconds
        while stop_event is None or not stop_event.is_set():
            try:
                batch = await self.poll_updates(timeout_seconds=next_timeout)
                if batch.long_poll_timeout_ms is not None:
                    next_timeout = max(0.1, batch.long_poll_timeout_ms / 1000)
                for message in batch.messages:
                    if message.context_token and message.from_user_id:
                        await self.state_store.set_context_token(
                            self.credentials.account_id,
                            message.from_user_id,
                            message.context_token,
                        )
                    if await self.state_store.has_seen(
                        self.credentials.account_id, message.deduplication_key
                    ):
                        continue
                    await handler(message)
                    await self.state_store.mark_seen(
                        self.credentials.account_id, message.deduplication_key
                    )
                await self.commit_update_batch(batch)
                failures = 0
            except SessionPausedError as exc:
                await _wait_or_stop(exc.retry_after_seconds, stop_event)
            except (ApiError, TransportError):
                failures += 1
                delay = (
                    self.options.failure_backoff_seconds
                    if failures >= max(1, self.options.failures_before_backoff)
                    else self.options.retry_delay_seconds
                )
                if failures >= max(1, self.options.failures_before_backoff):
                    failures = 0
                await _wait_or_stop(delay, stop_event)

    async def send_text(
        self,
        peer_id: str,
        text: str,
        *,
        context_token: str | None = None,
        run_id: str | None = None,
        reply_to: str | int | None = None,
        reference: RefMessage | None = None,
    ) -> SendReceipt:
        if reply_to is not None:
            raise UnsupportedCapabilityError(
                "iLink does not support quoted replies (reply_to)"
            )
        if not text:
            raise ConfigurationError("text message cannot be empty")
        item: dict[str, Any] = {
            "type": int(MessageItemType.TEXT),
            "text_item": {"text": text},
        }
        if reference is not None:
            item["ref_msg"] = _reference_mapping(reference)
        return await self._send_item(
            peer_id,
            item,
            context_token=context_token,
            run_id=run_id,
        )

    async def send_media(
        self,
        peer_id: str,
        content: bytes,
        *,
        kind: MediaKind,
        file_name: str,
        caption: str = "",
        context_token: str | None = None,
        run_id: str | None = None,
        reply_to: str | int | None = None,
        reference: RefMessage | None = None,
    ) -> SendReceipt:
        if reply_to is not None:
            raise UnsupportedCapabilityError(
                "iLink does not support quoted replies (reply_to)"
            )
        if kind is MediaKind.VOICE:
            raise UnsupportedCapabilityError(
                "use send_voice() for outbound voice metadata"
            )
        token = await self._context_token(peer_id, context_token)
        if caption:
            await self.send_text(
                peer_id,
                caption,
                context_token=token,
                run_id=run_id,
                reference=reference,
            )
            reference = None
        uploaded = await upload_media(
            self.transport,
            self.credentials,
            peer_id=peer_id,
            content=content,
            kind=kind,
            file_name=file_name,
            cdn_base_url=self.options.cdn_base_url,
            maximum_bytes=self.options.media_max_bytes,
            maximum_attempts=self.options.media_upload_attempts,
        )
        item = uploaded_media_item(uploaded)
        if reference is not None:
            item["ref_msg"] = _reference_mapping(reference)
        return await self._send_item(
            peer_id,
            item,
            context_token=token,
            run_id=run_id,
        )

    async def send_voice(
        self,
        peer_id: str,
        content: bytes,
        *,
        duration_ms: int,
        sample_rate: int = DEFAULT_VOICE_SAMPLE_RATE,
        bits_per_sample: int = DEFAULT_VOICE_BITS_PER_SAMPLE,
        context_token: str | None = None,
        run_id: str | None = None,
        reply_to: str | int | None = None,
        reference: RefMessage | None = None,
    ) -> SendReceipt:
        """Upload and send one Tencent SILK voice message."""

        if reply_to is not None:
            raise UnsupportedCapabilityError(
                "iLink does not support quoted replies (reply_to)"
            )
        if len(content) <= len(TENCENT_SILK_HEADER) or not content.startswith(
            TENCENT_SILK_HEADER
        ):
            raise MediaError("voice content must be Tencent SILK")
        _require_positive_int(duration_ms, "voice duration")
        _require_positive_int(sample_rate, "voice sample rate")
        _require_positive_int(bits_per_sample, "voice bits per sample")
        token = await self._context_token(peer_id, context_token)
        uploaded = await upload_media(
            self.transport,
            self.credentials,
            peer_id=peer_id,
            content=content,
            kind=MediaKind.VOICE,
            file_name="voice.silk",
            cdn_base_url=self.options.cdn_base_url,
            maximum_bytes=self.options.media_max_bytes,
            maximum_attempts=self.options.media_upload_attempts,
        )
        item = uploaded_voice_item(
            uploaded,
            duration_ms=duration_ms,
            sample_rate=sample_rate,
            bits_per_sample=bits_per_sample,
        )
        if reference is not None:
            item["ref_msg"] = _reference_mapping(reference)
        return await self._send_item(
            peer_id,
            item,
            context_token=token,
            run_id=run_id,
        )

    async def send_items(
        self,
        peer_id: str,
        items: Sequence[OutboundMessageItem],
        *,
        context_token: str | None = None,
        run_id: str | None = None,
    ) -> SendReceipt:
        """Upload and send ordered text/media items in one bot message."""

        normalized_items = tuple(items)
        self._validate_outbound_items(normalized_items)
        normalized_peer = peer_id.strip()
        if not normalized_peer:
            raise ConfigurationError("peer_id cannot be empty")
        token = await self._context_token(normalized_peer, context_token)
        semaphore = asyncio.Semaphore(max(1, self.options.media_upload_concurrency))

        async def prepare(item: OutboundMessageItem) -> Mapping[str, Any]:
            if isinstance(item, OutboundTextItem):
                prepared: dict[str, Any] = {
                    "type": int(MessageItemType.TEXT),
                    "text_item": {"text": item.text},
                }
                if item.reference is not None:
                    prepared["ref_msg"] = _reference_mapping(item.reference)
                return prepared

            async with semaphore:
                uploaded = await upload_media(
                    self.transport,
                    self.credentials,
                    peer_id=normalized_peer,
                    content=item.content,
                    kind=item.kind,
                    file_name=item.file_name,
                    cdn_base_url=self.options.cdn_base_url,
                    maximum_bytes=self.options.media_max_bytes,
                    maximum_attempts=self.options.media_upload_attempts,
                )
            if item.kind is MediaKind.VOICE:
                assert item.duration_ms is not None
                prepared = uploaded_voice_item(
                    uploaded,
                    duration_ms=item.duration_ms,
                    sample_rate=item.sample_rate,
                    bits_per_sample=item.bits_per_sample,
                )
            else:
                prepared = uploaded_media_item(uploaded)
            if item.reference is not None:
                prepared["ref_msg"] = _reference_mapping(item.reference)
            return prepared

        prepared_items = await asyncio.gather(
            *(prepare(item) for item in normalized_items)
        )
        return await self._send_items(
            normalized_peer,
            prepared_items,
            context_token=token,
            run_id=run_id,
        )

    async def download_media(self, item: MessageItem) -> DownloadedMedia:
        return await download_media(
            self.transport,
            item,
            cdn_base_url=self.options.cdn_base_url,
            maximum_bytes=self.options.media_max_bytes,
        )

    async def set_typing(
        self,
        peer_id: str,
        typing: bool,
        *,
        context_token: str | None = None,
    ) -> None:
        token = await self._context_token(peer_id, context_token)
        ticket = self._typing_tickets.get(peer_id, "")
        if not ticket:
            config = await self.transport.get_config(
                self.credentials,
                user_id=peer_id,
                context_token=token,
            )
            ticket = _optional_string(config.get("typing_ticket"))
            if not ticket:
                raise UnsupportedCapabilityError(
                    "typing indicator is unavailable for this peer"
                )
            self._typing_tickets[peer_id] = ticket
        await self.transport.send_typing(
            self.credentials,
            user_id=peer_id,
            typing_ticket=ticket,
            status=int(TypingStatus.TYPING if typing else TypingStatus.CANCEL),
        )

    async def aclose(self) -> None:
        if self._closed:
            return
        try:
            if self._started:
                await self.transport.notify_stop(self.credentials)
        finally:
            self._started = False
            self._closed = True
            await self.transport.aclose()

    async def _send_item(
        self,
        peer_id: str,
        item: Mapping[str, Any],
        *,
        context_token: str | None,
        run_id: str | None,
    ) -> SendReceipt:
        return await self._send_items(
            peer_id,
            (item,),
            context_token=context_token,
            run_id=run_id,
        )

    async def _send_items(
        self,
        peer_id: str,
        items: Sequence[Mapping[str, Any]],
        *,
        context_token: str | None,
        run_id: str | None,
    ) -> SendReceipt:
        await self._assert_session_active()
        normalized_peer = peer_id.strip()
        if not normalized_peer:
            raise ConfigurationError("peer_id cannot be empty")
        if not items:
            raise ConfigurationError("at least one outbound item is required")
        token = await self._context_token(normalized_peer, context_token)
        client_id = f"weixin-ilink-client-{uuid.uuid4()}"
        message: dict[str, Any] = {
            "from_user_id": "",
            "to_user_id": normalized_peer,
            "client_id": client_id,
            "message_type": int(MessageType.BOT),
            "message_state": int(MessageState.FINISH),
            "item_list": [dict(item) for item in items],
        }
        if token:
            message["context_token"] = token
        if run_id:
            message["run_id"] = run_id
        await self.transport.send_message(self.credentials, message)
        return SendReceipt(client_id)

    def _validate_outbound_items(
        self,
        items: Sequence[OutboundMessageItem],
    ) -> None:
        if not items:
            raise ConfigurationError("at least one outbound item is required")
        for item in items:
            if isinstance(item, OutboundTextItem):
                if not item.text:
                    raise ConfigurationError("text message item cannot be empty")
                if item.reference is not None:
                    _reference_mapping(item.reference)
                continue
            if not isinstance(item, OutboundMediaItem):
                raise ConfigurationError("unsupported outbound item type")
            if not item.content:
                raise MediaError("cannot upload empty media")
            if len(item.content) > self.options.media_max_bytes:
                raise MediaTooLargeError(
                    len(item.content),
                    self.options.media_max_bytes,
                )
            if item.reference is not None:
                _reference_mapping(item.reference)
            if item.kind is not MediaKind.VOICE:
                continue
            if len(item.content) <= len(
                TENCENT_SILK_HEADER
            ) or not item.content.startswith(TENCENT_SILK_HEADER):
                raise MediaError("voice content must be Tencent SILK")
            if item.duration_ms is None:
                raise ConfigurationError("voice duration is required")
            _require_positive_int(item.duration_ms, "voice duration")
            _require_positive_int(item.sample_rate, "voice sample rate")
            _require_positive_int(item.bits_per_sample, "voice bits per sample")

    async def _context_token(self, peer_id: str, explicit: str | None) -> str:
        if explicit is not None:
            return explicit.strip()
        return await self.state_store.get_context_token(
            self.credentials.account_id, peer_id
        )

    async def _assert_session_active(self) -> None:
        pause_until = await self.state_store.get_pause_until(
            self.credentials.account_id
        )
        remaining = pause_until - time.time()
        if remaining > 0:
            raise SessionPausedError(remaining)


async def _wait_or_stop(seconds: float, stop_event: asyncio.Event | None) -> None:
    delay = max(0.0, seconds)
    if stop_event is None:
        await asyncio.sleep(delay)
        return
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=delay)
    except TimeoutError:
        return


def _response_error_code(response: Mapping[str, Any]) -> int:
    for field in ("errcode", "ret"):
        value = response.get(field)
        if isinstance(value, int) and not isinstance(value, bool) and value != 0:
            return value
    return 0


def _response_message(response: Mapping[str, Any]) -> str:
    value = response.get("errmsg")
    return str(value) if value is not None else ""


def _optional_string(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _require_positive_int(value: int, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ConfigurationError(f"{label} must be a positive integer")


def _reference_mapping(reference: RefMessage) -> dict[str, Any]:
    item = reference.message_item
    if item is None or item.type is not MessageItemType.TEXT or not item.text:
        raise UnsupportedCapabilityError(
            "outbound quoted replies require a non-empty text preview"
        )
    payload: dict[str, Any] = {
        "message_item": {
            "type": int(MessageItemType.TEXT),
            "text_item": {"text": item.text},
        }
    }
    if item.msg_id:
        payload["message_item"]["msg_id"] = item.msg_id
    if reference.title:
        payload["title"] = reference.title
    return payload


def _validate_credentials(credentials: WeixinCredentials) -> None:
    if not credentials.account_id.strip():
        raise ConfigurationError("account_id cannot be empty")
    if not credentials.bot_token.strip():
        raise ConfigurationError("bot_token cannot be empty")
    if not credentials.base_url.strip():
        raise ConfigurationError("base_url cannot be empty")
    if not credentials.user_id.strip():
        raise ConfigurationError("user_id cannot be empty")
