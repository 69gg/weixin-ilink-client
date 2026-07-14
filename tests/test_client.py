from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from weixin_ilink_client.client import AsyncWeixinIlinkClient, ClientOptions
from weixin_ilink_client.errors import SessionPausedError, UnsupportedCapabilityError
from weixin_ilink_client.protocol import IlinkTransport
from weixin_ilink_client.state import MemoryStateStore
from weixin_ilink_client.types import InboundMessage, WeixinCredentials


def _credentials() -> WeixinCredentials:
    return WeixinCredentials("account", "token", "https://api.example", "owner")


@pytest.mark.asyncio
async def test_poll_process_commit_and_send_uses_context_token() -> None:
    sent_body: dict[str, object] = {}
    get_updates_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal get_updates_calls
        if request.url.path.endswith("notifystart") or request.url.path.endswith(
            "notifystop"
        ):
            return httpx.Response(200, json={"ret": 0})
        if request.url.path.endswith("getupdates"):
            get_updates_calls += 1
            return httpx.Response(
                200,
                json={
                    "ret": 0,
                    "get_updates_buf": "next",
                    "msgs": [
                        {
                            "seq": 1,
                            "message_id": 99,
                            "from_user_id": "peer",
                            "context_token": "context",
                            "item_list": [{"type": 1, "text_item": {"text": "hello"}}],
                        }
                    ],
                },
            )
        if request.url.path.endswith("sendmessage"):
            sent_body.update(json.loads(request.content))
            return httpx.Response(200, json={"ret": 0})
        raise AssertionError(request.url)

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    state = MemoryStateStore()
    client = AsyncWeixinIlinkClient(
        _credentials(),
        transport=IlinkTransport(http_client=http_client),
        state_store=state,
    )
    stop = asyncio.Event()
    received: list[InboundMessage] = []

    async def receive(message: InboundMessage) -> None:
        received.append(message)
        await client.send_text(message.from_user_id, "world")
        stop.set()

    try:
        await client.run(receive, stop_event=stop)
    finally:
        await client.aclose()
        await http_client.aclose()

    assert get_updates_calls == 1
    assert received[0].text == "hello"
    assert await state.get_cursor("account") == "next"
    msg = sent_body["msg"]
    assert isinstance(msg, dict)
    assert msg["context_token"] == "context"


@pytest.mark.asyncio
async def test_stale_token_sets_persistent_pause() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ret": 0, "errcode": -14})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    state = MemoryStateStore()
    client = AsyncWeixinIlinkClient(
        _credentials(),
        transport=IlinkTransport(http_client=http_client),
        state_store=state,
        options=ClientOptions(stale_token_pause_seconds=60),
    )
    try:
        with pytest.raises(SessionPausedError):
            await client.poll_updates()
        assert await state.get_pause_until("account") > 0
    finally:
        await client.aclose()
        await http_client.aclose()


@pytest.mark.asyncio
async def test_reply_to_fails_explicitly() -> None:
    client = AsyncWeixinIlinkClient(_credentials())
    try:
        with pytest.raises(UnsupportedCapabilityError):
            await client.send_text("peer", "hello", reply_to=1)
    finally:
        await client.transport.aclose()
