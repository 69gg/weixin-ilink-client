"""QR-code authentication flow."""

from __future__ import annotations

import time
import uuid
from collections.abc import Sequence
from urllib.parse import urlparse

from weixin_ilink_client.constants import (
    DEFAULT_API_BASE_URL,
    DEFAULT_BOT_TYPE,
    QR_SESSION_TTL_SECONDS,
)
from weixin_ilink_client.errors import AuthenticationError, ProtocolError
from weixin_ilink_client.protocol import IlinkTransport
from weixin_ilink_client.types import (
    QrLoginSession,
    QrPollResult,
    QrStatus,
    WeixinCredentials,
)


class QrLoginManager:
    """Manage explicit, caller-driven QR login sessions."""

    def __init__(
        self,
        *,
        transport: IlinkTransport | None = None,
        session_ttl_seconds: float = QR_SESSION_TTL_SECONDS,
        bot_type: str = DEFAULT_BOT_TYPE,
    ) -> None:
        self.transport = transport or IlinkTransport()
        self.session_ttl_seconds = max(30.0, session_ttl_seconds)
        self.bot_type = bot_type

    async def start(self, *, local_tokens: Sequence[str] = ()) -> QrLoginSession:
        payload = await self.transport.start_qr_login(
            local_tokens=local_tokens,
            bot_type=self.bot_type,
        )
        qrcode = _required_string(payload, "qrcode", "get_bot_qrcode")
        qrcode_url = _required_string(payload, "qrcode_img_content", "get_bot_qrcode")
        return QrLoginSession(
            session_id=str(uuid.uuid4()),
            qrcode=qrcode,
            qrcode_url=qrcode_url,
            created_at=time.time(),
            current_base_url=DEFAULT_API_BASE_URL,
        )

    async def refresh(
        self,
        session: QrLoginSession,
        *,
        local_tokens: Sequence[str] = (),
    ) -> QrLoginSession:
        replacement = await self.start(local_tokens=local_tokens)
        session.qrcode = replacement.qrcode
        session.qrcode_url = replacement.qrcode_url
        session.created_at = replacement.created_at
        session.current_base_url = replacement.current_base_url
        session.pending_verify_code = None
        session.refresh_count += 1
        return session

    def submit_verify_code(self, session: QrLoginSession, code: str) -> None:
        self.ensure_fresh(session)
        normalized = code.strip()
        if not normalized or not normalized.isdigit():
            raise AuthenticationError("verification code must contain digits only")
        session.pending_verify_code = normalized

    async def poll(self, session: QrLoginSession) -> QrPollResult:
        self.ensure_fresh(session)
        try:
            payload = await self.transport.poll_qr_login(
                base_url=session.current_base_url,
                qrcode=session.qrcode,
                verify_code=session.pending_verify_code,
            )
        except Exception as exc:
            from weixin_ilink_client.errors import RequestTimeoutError

            if isinstance(exc, RequestTimeoutError):
                return QrPollResult(QrStatus.WAIT, "waiting for QR confirmation")
            raise

        raw_status = payload.get("status")
        if not isinstance(raw_status, str):
            raise ProtocolError("get_qrcode_status response is missing status")
        try:
            status = QrStatus(raw_status)
        except ValueError as exc:
            raise ProtocolError(f"unknown QR login status: {raw_status}") from exc

        if status is QrStatus.SCANNED and session.pending_verify_code:
            session.pending_verify_code = None
        if status is QrStatus.SCANNED_REDIRECT:
            redirect_host = _required_string(
                payload, "redirect_host", "get_qrcode_status"
            )
            session.current_base_url = _redirect_base_url(redirect_host)
            return QrPollResult(status, "QR scanned; polling endpoint redirected")
        if status is QrStatus.CONFIRMED:
            credentials = WeixinCredentials(
                account_id=_required_string(
                    payload, "ilink_bot_id", "get_qrcode_status"
                ),
                bot_token=_required_string(payload, "bot_token", "get_qrcode_status"),
                base_url=_optional_string(payload, "baseurl")
                or session.current_base_url,
                user_id=_required_string(payload, "ilink_user_id", "get_qrcode_status"),
            )
            return QrPollResult(status, "login confirmed", credentials)
        if status is QrStatus.ALREADY_BOUND:
            return QrPollResult(
                status,
                "this WeChat account is already connected",
                already_connected=True,
            )
        messages = {
            QrStatus.WAIT: "waiting for QR scan",
            QrStatus.SCANNED: "QR scanned; waiting for confirmation",
            QrStatus.EXPIRED: "QR code expired",
            QrStatus.NEED_VERIFY_CODE: "verification code required",
            QrStatus.VERIFY_CODE_BLOCKED: "verification code attempts blocked",
        }
        return QrPollResult(status, messages.get(status, status.value))

    def ensure_fresh(self, session: QrLoginSession) -> None:
        if time.time() - session.created_at >= self.session_ttl_seconds:
            raise AuthenticationError("QR login session expired")

    async def aclose(self) -> None:
        await self.transport.aclose()


def _required_string(payload: dict[str, object], field: str, operation: str) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ProtocolError(f"{operation} response is missing {field}")
    return value.strip()


def _optional_string(payload: dict[str, object], field: str) -> str:
    value = payload.get(field)
    return value.strip() if isinstance(value, str) else ""


def _redirect_base_url(host: str) -> str:
    parsed = urlparse(f"//{host}")
    if parsed.hostname is None or parsed.path not in ("", "/"):
        raise ProtocolError("QR redirect host is invalid")
    if parsed.username or parsed.password or parsed.port is not None:
        raise ProtocolError("QR redirect host contains unsupported components")
    return f"https://{parsed.hostname}"
