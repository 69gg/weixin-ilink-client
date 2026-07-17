from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from weixin_ilink_client.client import AsyncWeixinIlinkClient, ClientOptions
from weixin_ilink_client.errors import ConfigurationError, MediaError
from weixin_ilink_client.protocol import IlinkTransport
from weixin_ilink_client.types import (
    MediaKind,
    MessageItemType,
    OutboundMediaItem,
    OutboundTextItem,
    UploadedMedia,
    WeixinCredentials,
)


def _credentials() -> WeixinCredentials:
    return WeixinCredentials("account", "token", "https://api.example", "owner")


@pytest.mark.asyncio
async def test_send_items_preserves_order_and_bounds_media_concurrency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent_request: dict[str, object] = {}
    active_uploads = 0
    maximum_active_uploads = 0
    upload_attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("sendmessage"):
            sent_request.update(json.loads(request.content))
            return httpx.Response(200, json={"ret": 0})
        raise AssertionError(request.url)

    async def fake_upload_media(
        transport: IlinkTransport,
        credentials: WeixinCredentials,
        *,
        peer_id: str,
        content: bytes,
        kind: MediaKind,
        file_name: str,
        cdn_base_url: str,
        maximum_bytes: int,
        maximum_attempts: int,
    ) -> UploadedMedia:
        nonlocal active_uploads, maximum_active_uploads
        del transport, credentials, peer_id, cdn_base_url, maximum_bytes
        active_uploads += 1
        maximum_active_uploads = max(maximum_active_uploads, active_uploads)
        upload_attempts.append(maximum_attempts)
        await asyncio.sleep(0)
        active_uploads -= 1
        return UploadedMedia(
            kind=kind,
            file_key=file_name,
            download_param=f"download-{file_name}",
            aes_key=b"0" * 16,
            plaintext_size=len(content),
            ciphertext_size=32,
            file_name=file_name,
        )

    monkeypatch.setattr(
        "weixin_ilink_client.client.upload_media",
        fake_upload_media,
    )
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = AsyncWeixinIlinkClient(
        _credentials(),
        transport=IlinkTransport(http_client=http_client),
        options=ClientOptions(
            media_upload_attempts=4,
            media_upload_concurrency=2,
        ),
    )
    try:
        receipt = await client.send_items(
            "peer",
            (
                OutboundTextItem("start"),
                OutboundMediaItem(MediaKind.IMAGE, b"image", "image.png"),
                OutboundMediaItem(MediaKind.FILE, b"file", "report.txt"),
                OutboundTextItem("end"),
            ),
            context_token="context",
        )
    finally:
        await client.aclose()
        await http_client.aclose()

    assert receipt.client_id.startswith("weixin-ilink-client-")
    assert maximum_active_uploads == 2
    assert upload_attempts == [4, 4]
    message = sent_request["msg"]
    assert isinstance(message, dict)
    assert message["context_token"] == "context"
    assert [item["type"] for item in message["item_list"]] == [
        int(MessageItemType.TEXT),
        int(MessageItemType.IMAGE),
        int(MessageItemType.FILE),
        int(MessageItemType.TEXT),
    ]


@pytest.mark.asyncio
async def test_send_items_validates_all_items_before_upload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    upload = AsyncMock()
    monkeypatch.setattr(
        "weixin_ilink_client.client.upload_media",
        upload,
    )
    client = AsyncWeixinIlinkClient(_credentials())
    try:
        with pytest.raises(ConfigurationError, match="at least one"):
            await client.send_items("peer", ())
        with pytest.raises(ConfigurationError, match="cannot be empty"):
            await client.send_items("peer", (OutboundTextItem(""),))
        with pytest.raises(ConfigurationError, match="peer_id"):
            await client.send_items(
                " ",
                (OutboundMediaItem(MediaKind.IMAGE, b"image", "image.png"),),
            )
        with pytest.raises(MediaError, match="Tencent SILK"):
            await client.send_items(
                "peer",
                (
                    OutboundMediaItem(
                        MediaKind.VOICE,
                        b"RIFF",
                        "voice.silk",
                        duration_ms=100,
                    ),
                ),
            )
    finally:
        await client.transport.aclose()
    upload.assert_not_awaited()
