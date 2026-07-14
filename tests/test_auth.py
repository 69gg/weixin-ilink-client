from __future__ import annotations

import httpx
import pytest

from weixin_ilink_client.auth import QrLoginManager
from weixin_ilink_client.protocol import IlinkTransport
from weixin_ilink_client.types import QrStatus


@pytest.mark.asyncio
async def test_qr_redirect_then_confirmation() -> None:
    responses = iter(
        [
            {"qrcode": "qr-token", "qrcode_img_content": "https://qr.example"},
            {"status": "scaned_but_redirect", "redirect_host": "edge.example"},
            {
                "status": "confirmed",
                "bot_token": "secret",
                "ilink_bot_id": "bot@im.bot",
                "ilink_user_id": "user@im.wechat",
                "baseurl": "https://api.example",
            },
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("get_qrcode_status"):
            assert request.url.host in {"ilinkai.weixin.qq.com", "edge.example"}
        return httpx.Response(200, json=next(responses))

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    manager = QrLoginManager(transport=IlinkTransport(http_client=http_client))
    try:
        session = await manager.start()
        redirected = await manager.poll(session)
        confirmed = await manager.poll(session)
    finally:
        await http_client.aclose()

    assert redirected.status is QrStatus.SCANNED_REDIRECT
    assert session.current_base_url == "https://edge.example"
    assert confirmed.credentials is not None
    assert confirmed.credentials.account_id == "bot@im.bot"
    assert confirmed.credentials.user_id == "user@im.wechat"


@pytest.mark.asyncio
async def test_qr_verify_code_is_sent_on_next_poll() -> None:
    poll_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_count
        if request.url.path.endswith("get_bot_qrcode"):
            return httpx.Response(
                200,
                json={"qrcode": "qr-token", "qrcode_img_content": "https://qr"},
            )
        poll_count += 1
        if poll_count == 1:
            return httpx.Response(200, json={"status": "need_verifycode"})
        assert request.url.params["verify_code"] == "1234"
        return httpx.Response(200, json={"status": "scaned"})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    manager = QrLoginManager(transport=IlinkTransport(http_client=http_client))
    try:
        session = await manager.start()
        required = await manager.poll(session)
        manager.submit_verify_code(session, "1234")
        scanned = await manager.poll(session)
    finally:
        await http_client.aclose()

    assert required.status is QrStatus.NEED_VERIFY_CODE
    assert scanned.status is QrStatus.SCANNED
    assert session.pending_verify_code is None
