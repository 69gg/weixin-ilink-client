from __future__ import annotations

import json

import httpx
import pytest

from weixin_ilink_client.client import AsyncWeixinIlinkClient
from weixin_ilink_client.errors import UnsupportedCapabilityError
from weixin_ilink_client.protocol import IlinkTransport
from weixin_ilink_client.types import (
    CdnMedia,
    MessageItem,
    MessageItemType,
    RefMessage,
    WeixinCredentials,
)


def _credentials() -> WeixinCredentials:
    return WeixinCredentials("account", "token", "https://api.example", "owner")


def test_message_item_parses_text_reference() -> None:
    item = MessageItem.from_mapping(
        {
            "type": 1,
            "msg_id": "current-item",
            "text_item": {"text": "继续说"},
            "ref_msg": {
                "title": "微信用户",
                "message_item": {
                    "type": 1,
                    "msg_id": "quoted-item",
                    "text_item": {"text": "原消息"},
                },
            },
        }
    )

    assert item.msg_id == "current-item"
    assert item.ref_msg is not None
    assert item.ref_msg.title == "微信用户"
    assert item.ref_msg.message_item is not None
    assert item.ref_msg.message_item.msg_id == "quoted-item"
    assert item.ref_msg.message_item.text == "原消息"


def test_message_item_parses_media_reference() -> None:
    item = MessageItem.from_mapping(
        {
            "type": 1,
            "text_item": {"text": "这张图"},
            "ref_msg": {
                "title": "图片消息",
                "message_item": {
                    "type": 2,
                    "image_item": {
                        "media": {
                            "encrypt_query_param": "download-token",
                            "aes_key": "wire-key",
                        }
                    },
                },
            },
        }
    )

    assert item.ref_msg is not None
    assert item.ref_msg.message_item is not None
    assert item.ref_msg.message_item.type is MessageItemType.IMAGE
    assert item.ref_msg.message_item.media == CdnMedia(
        encrypt_query_param="download-token",
        aes_key="wire-key",
    )


@pytest.mark.asyncio
async def test_send_text_serializes_content_reference() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(200, json={"ret": 0})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = AsyncWeixinIlinkClient(
        _credentials(),
        transport=IlinkTransport(http_client=http_client),
    )
    reference = RefMessage(
        title="微信用户",
        message_item=MessageItem(
            type=MessageItemType.TEXT,
            msg_id="quoted-item",
            text="原消息",
        ),
    )
    try:
        await client.send_text(
            "peer",
            "回复正文",
            context_token="context",
            reference=reference,
        )
    finally:
        await client.aclose()

    message = captured["msg"]
    assert isinstance(message, dict)
    assert message["item_list"] == [
        {
            "type": 1,
            "text_item": {"text": "回复正文"},
            "ref_msg": {
                "title": "微信用户",
                "message_item": {
                    "type": 1,
                    "msg_id": "quoted-item",
                    "text_item": {"text": "原消息"},
                },
            },
        }
    ]


@pytest.mark.asyncio
async def test_send_text_rejects_reference_without_text_preview() -> None:
    client = AsyncWeixinIlinkClient(_credentials())
    try:
        with pytest.raises(UnsupportedCapabilityError, match="text preview"):
            await client.send_text(
                "peer",
                "回复正文",
                reference=RefMessage(
                    title="图片",
                    message_item=MessageItem(type=MessageItemType.IMAGE),
                ),
            )
    finally:
        await client.transport.aclose()
