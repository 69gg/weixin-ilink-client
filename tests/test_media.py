from __future__ import annotations

import asyncio
import base64
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from weixin_ilink_client.errors import (
    HttpError,
    MediaTooLargeError,
    RequestTimeoutError,
)
from weixin_ilink_client.media import (
    aes_ecb_padded_size,
    decrypt_aes_ecb,
    download_media,
    encode_wire_aes_key,
    encrypt_aes_ecb,
    parse_wire_aes_key,
    upload_media,
)
from weixin_ilink_client.protocol import IlinkTransport
from weixin_ilink_client.types import (
    CdnMedia,
    MediaKind,
    MessageItem,
    MessageItemType,
    WeixinCredentials,
)


def test_aes_roundtrip_and_wire_key_variants() -> None:
    key = bytes.fromhex("00112233445566778899aabbccddeeff")
    plaintext = b"hello iLink"
    ciphertext = encrypt_aes_ecb(plaintext, key)
    assert len(ciphertext) == aes_ecb_padded_size(len(plaintext))
    assert decrypt_aes_ecb(ciphertext, key) == plaintext
    assert parse_wire_aes_key(base64.b64encode(key).decode()) == key
    assert parse_wire_aes_key(encode_wire_aes_key(key)) == key


@pytest.mark.asyncio
async def test_upload_media_contract() -> None:
    captured_ciphertext = b""

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_ciphertext
        if request.url.path.endswith("getuploadurl"):
            body = json.loads(request.content)
            assert body["media_type"] == 1
            assert body["no_need_thumb"] is True
            return httpx.Response(
                200, json={"upload_full_url": "https://cdn.example/upload"}
            )
        captured_ciphertext = request.content
        return httpx.Response(200, headers={"x-encrypted-param": "download-token"})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    transport = IlinkTransport(http_client=http_client)
    credentials = WeixinCredentials("account", "token", "https://api.example", "u")
    try:
        uploaded = await upload_media(
            transport,
            credentials,
            peer_id="peer",
            content=b"image bytes",
            kind=MediaKind.IMAGE,
            file_name="picture.png",
        )
    finally:
        await http_client.aclose()
    assert uploaded.download_param == "download-token"
    assert len(captured_ciphertext) == uploaded.ciphertext_size


@pytest.mark.asyncio
async def test_upload_media_retries_transient_getuploadurl_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get_upload_url_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal get_upload_url_calls
        if request.url.path.endswith("getuploadurl"):
            get_upload_url_calls += 1
            if get_upload_url_calls == 1:
                raise httpx.ConnectTimeout("temporary timeout", request=request)
            return httpx.Response(
                200,
                json={"upload_full_url": "https://cdn.example/upload"},
            )
        return httpx.Response(200, headers={"x-encrypted-param": "download-token"})

    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    transport = IlinkTransport(http_client=http_client)
    try:
        uploaded = await upload_media(
            transport,
            WeixinCredentials("account", "token", "https://api.example", "u"),
            peer_id="peer",
            content=b"image bytes",
            kind=MediaKind.IMAGE,
            file_name="picture.png",
        )
    finally:
        await http_client.aclose()

    assert uploaded.download_param == "download-token"
    assert get_upload_url_calls == 2
    sleep.assert_awaited_once_with(1.0)


@pytest.mark.asyncio
async def test_upload_media_does_not_retry_getuploadurl_4xx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, text="bad request")

    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    transport = IlinkTransport(http_client=http_client)
    try:
        with pytest.raises(HttpError):
            await upload_media(
                transport,
                WeixinCredentials("account", "token", "https://api.example", "u"),
                peer_id="peer",
                content=b"image bytes",
                kind=MediaKind.IMAGE,
                file_name="picture.png",
            )
    finally:
        await http_client.aclose()

    assert calls == 1
    sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_upload_media_stops_after_getuploadurl_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ConnectTimeout("timeout", request=request)

    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    transport = IlinkTransport(http_client=http_client)
    try:
        with pytest.raises(RequestTimeoutError):
            await upload_media(
                transport,
                WeixinCredentials("account", "token", "https://api.example", "u"),
                peer_id="peer",
                content=b"image bytes",
                kind=MediaKind.IMAGE,
                file_name="picture.png",
                maximum_attempts=2,
            )
    finally:
        await http_client.aclose()

    assert calls == 2
    sleep.assert_awaited_once_with(1.0)


@pytest.mark.asyncio
async def test_download_media_decrypts_and_enforces_limit() -> None:
    key = bytes.fromhex("00112233445566778899aabbccddeeff")
    plaintext = b"video bytes"
    ciphertext = encrypt_aes_ecb(plaintext, key)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=ciphertext)

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    transport = IlinkTransport(http_client=http_client)
    item = MessageItem(
        type=MessageItemType.VIDEO,
        media=CdnMedia(
            full_url="https://cdn.example/download",
            aes_key=encode_wire_aes_key(key),
        ),
    )
    try:
        downloaded = await download_media(transport, item, maximum_bytes=100)
        with pytest.raises(MediaTooLargeError):
            await download_media(transport, item, maximum_bytes=5)
    finally:
        await http_client.aclose()
    assert downloaded.content == plaintext
    assert downloaded.content_type == "video/mp4"
