from __future__ import annotations

import json

import httpx
import pytest

from weixin_ilink_client.client import AsyncWeixinIlinkClient
from weixin_ilink_client.errors import (
    ConfigurationError,
    MediaError,
    UnsupportedCapabilityError,
)
from weixin_ilink_client.media import decrypt_aes_ecb, parse_wire_aes_key
from weixin_ilink_client.protocol import IlinkTransport
from weixin_ilink_client.types import (
    MediaKind,
    MessageItemType,
    RefMessage,
    WeixinCredentials,
)

_TENCENT_SILK = b"\x02#!SILK_V3\x00\x01voice-payload"


def _credentials() -> WeixinCredentials:
    return WeixinCredentials("account", "token", "https://api.example", "owner")


@pytest.mark.asyncio
async def test_send_voice_uploads_tencent_silk_and_serializes_metadata() -> None:
    upload_request: dict[str, object] = {}
    sent_request: dict[str, object] = {}
    ciphertext = b""

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal ciphertext
        if request.url.path.endswith("getuploadurl"):
            upload_request.update(json.loads(request.content))
            return httpx.Response(
                200,
                json={"upload_full_url": "https://cdn.example/upload"},
            )
        if request.url.host == "cdn.example":
            ciphertext = request.content
            return httpx.Response(
                200,
                headers={"x-encrypted-param": "download-token"},
            )
        if request.url.path.endswith("sendmessage"):
            sent_request.update(json.loads(request.content))
            return httpx.Response(200, json={"ret": 0})
        raise AssertionError(request.url)

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = AsyncWeixinIlinkClient(
        _credentials(),
        transport=IlinkTransport(http_client=http_client),
    )
    reference = RefMessage.from_text("引用消息", "原消息")
    try:
        receipt = await client.send_voice(
            "peer",
            _TENCENT_SILK,
            duration_ms=420,
            context_token="context",
            reference=reference,
        )
    finally:
        await client.aclose()

    assert receipt.client_id.startswith("weixin-ilink-client-")
    assert upload_request["media_type"] == 4
    assert upload_request["rawsize"] == len(_TENCENT_SILK)

    message = sent_request["msg"]
    assert isinstance(message, dict)
    assert message["context_token"] == "context"
    items = message["item_list"]
    assert isinstance(items, list)
    item = items[0]
    assert isinstance(item, dict)
    assert item["type"] == int(MessageItemType.VOICE)
    voice_item = item["voice_item"]
    assert isinstance(voice_item, dict)
    assert voice_item["encode_type"] == 6
    assert voice_item["bits_per_sample"] == 16
    assert voice_item["sample_rate"] == 24_000
    assert voice_item["playtime"] == 420
    assert item["ref_msg"] == {
        "title": "引用消息",
        "message_item": {"type": 1, "text_item": {"text": "原消息"}},
    }
    media = voice_item["media"]
    assert isinstance(media, dict)
    key = parse_wire_aes_key(str(media["aes_key"]))
    assert decrypt_aes_ecb(ciphertext, key) == _TENCENT_SILK
    assert media["encrypt_query_param"] == "download-token"
    assert media["encrypt_type"] == 1


@pytest.mark.asyncio
async def test_send_voice_rejects_invalid_content_and_metadata() -> None:
    client = AsyncWeixinIlinkClient(_credentials())
    try:
        with pytest.raises(MediaError, match="Tencent SILK"):
            await client.send_voice("peer", b"RIFF", duration_ms=100)
        with pytest.raises(ConfigurationError, match="duration"):
            await client.send_voice("peer", _TENCENT_SILK, duration_ms=0)
        with pytest.raises(ConfigurationError, match="sample rate"):
            await client.send_voice(
                "peer",
                _TENCENT_SILK,
                duration_ms=100,
                sample_rate=0,
            )
    finally:
        await client.transport.aclose()


@pytest.mark.asyncio
async def test_send_media_requires_voice_specific_api() -> None:
    client = AsyncWeixinIlinkClient(_credentials())
    try:
        with pytest.raises(UnsupportedCapabilityError, match="send_voice"):
            await client.send_media(
                "peer",
                _TENCENT_SILK,
                kind=MediaKind.VOICE,
                file_name="voice.silk",
            )
    finally:
        await client.transport.aclose()
