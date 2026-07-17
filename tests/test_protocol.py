from __future__ import annotations

import json

import httpx
import pytest

from weixin_ilink_client.constants import DEFAULT_BOT_AGENT
from weixin_ilink_client.errors import ApiError
from weixin_ilink_client.protocol import IlinkTransport, sanitize_bot_agent
from weixin_ilink_client.types import WeixinCredentials


def test_sanitize_bot_agent_filters_invalid_tokens() -> None:
    assert sanitize_bot_agent("Undefined/3.8.1 (runtime) bad-token") == (
        "Undefined/3.8.1 (runtime)"
    )
    assert sanitize_bot_agent("not-a-product") == DEFAULT_BOT_AGENT


@pytest.mark.asyncio
async def test_start_qr_login_uses_protocol_headers_and_local_tokens() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = request.headers
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"qrcode": "token", "qrcode_img_content": "https://qr.example"},
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    transport = IlinkTransport(http_client=http_client)
    try:
        result = await transport.start_qr_login(local_tokens=("old", "new"))
    finally:
        await http_client.aclose()

    assert result["qrcode"] == "token"
    headers = captured["headers"]
    assert isinstance(headers, httpx.Headers)
    assert headers["ilink-app-id"] == "bot"
    assert headers["authorizationtype"] == "ilink_bot_token"
    assert captured["body"] == {"local_token_list": ["old", "new"]}


@pytest.mark.asyncio
async def test_send_message_validates_api_result() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer secret"
        return httpx.Response(200, json={"ret": 9, "errmsg": "denied"})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    transport = IlinkTransport(http_client=http_client)
    credentials = WeixinCredentials("account", "secret", "https://api.example", "u")
    try:
        with pytest.raises(ApiError) as error:
            await transport.send_message(credentials, {"to_user_id": "peer"})
    finally:
        await http_client.aclose()
    assert error.value.code == 9
