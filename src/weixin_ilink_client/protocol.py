"""Low-level HTTP/JSON transport for the WeChat iLink bot endpoints."""

from __future__ import annotations

import base64
import json
import re
import secrets
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import quote, urljoin, urlparse

import httpx

from weixin_ilink_client.constants import (
    DEFAULT_API_BASE_URL,
    DEFAULT_API_TIMEOUT_SECONDS,
    DEFAULT_BOT_TYPE,
    DEFAULT_CONFIG_TIMEOUT_SECONDS,
    DEFAULT_LONG_POLL_TIMEOUT_SECONDS,
    ILINK_APP_CLIENT_VERSION,
    ILINK_APP_ID,
    MAX_LOCAL_LOGIN_TOKENS,
    PROTOCOL_COMPAT_VERSION,
)
from weixin_ilink_client.errors import (
    ApiError,
    ConfigurationError,
    HttpError,
    ProtocolError,
    RequestTimeoutError,
    TransportError,
)
from weixin_ilink_client.types import WeixinCredentials

_PRODUCT_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}/[A-Za-z0-9_.+\-]{1,32}$")
_COMMENT_RE = re.compile(r"^[\x20-\x27\x2A-\x7E]{1,64}$")
_BOT_AGENT_MAX_BYTES = 256


def sanitize_bot_agent(raw: str | None) -> str:
    """Return a wire-safe UA-style ``bot_agent`` value."""

    if not raw or not raw.strip():
        return "weixin-ilink-client/0.1.0"

    raw_tokens = raw.strip().split()
    tokens: list[str] = []
    index = 0
    while index < len(raw_tokens):
        token = raw_tokens[index]
        if token.startswith("(") and not token.endswith(")"):
            parts = [token]
            while index + 1 < len(raw_tokens) and not parts[-1].endswith(")"):
                index += 1
                parts.append(raw_tokens[index])
            tokens.append(" ".join(parts))
        else:
            tokens.append(token)
        index += 1

    accepted: list[str] = []
    pending_product: str | None = None
    for token in tokens:
        if token.startswith("(") and token.endswith(")"):
            comment = token[1:-1]
            if pending_product and _COMMENT_RE.fullmatch(comment):
                accepted.append(f"{pending_product} ({comment})")
                pending_product = None
            elif pending_product:
                accepted.append(pending_product)
                pending_product = None
            continue
        if pending_product:
            accepted.append(pending_product)
            pending_product = None
        if _PRODUCT_RE.fullmatch(token):
            pending_product = token
    if pending_product:
        accepted.append(pending_product)
    if not accepted:
        return "weixin-ilink-client/0.1.0"

    result: list[str] = []
    current_bytes = 0
    for token in accepted:
        addition = len(token.encode("ascii")) + (1 if result else 0)
        if current_bytes + addition > _BOT_AGENT_MAX_BYTES:
            break
        result.append(token)
        current_bytes += addition
    return " ".join(result) or "weixin-ilink-client/0.1.0"


class IlinkTransport:
    """Reusable asynchronous transport with an injectable HTTPX client."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient | None = None,
        bot_agent: str | None = None,
        api_timeout_seconds: float = DEFAULT_API_TIMEOUT_SECONDS,
        config_timeout_seconds: float = DEFAULT_CONFIG_TIMEOUT_SECONDS,
        connect_timeout_seconds: float = 10.0,
    ) -> None:
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(follow_redirects=False)
        self.bot_agent = sanitize_bot_agent(bot_agent)
        self.api_timeout_seconds = max(0.1, api_timeout_seconds)
        self.config_timeout_seconds = max(0.1, config_timeout_seconds)
        self.connect_timeout_seconds = max(0.1, connect_timeout_seconds)

    async def start_qr_login(
        self,
        *,
        local_tokens: Sequence[str] = (),
        bot_type: str = DEFAULT_BOT_TYPE,
    ) -> dict[str, Any]:
        tokens = [token.strip() for token in local_tokens if token.strip()]
        body = {"local_token_list": tokens[-MAX_LOCAL_LOGIN_TOKENS:]}
        return await self._request_json(
            "POST",
            DEFAULT_API_BASE_URL,
            f"ilink/bot/get_bot_qrcode?bot_type={quote(bot_type, safe='')}",
            operation="get_bot_qrcode",
            body=body,
            timeout_seconds=self.api_timeout_seconds,
        )

    async def poll_qr_login(
        self,
        *,
        base_url: str,
        qrcode: str,
        verify_code: str | None = None,
        timeout_seconds: float = DEFAULT_LONG_POLL_TIMEOUT_SECONDS,
    ) -> dict[str, Any]:
        endpoint = f"ilink/bot/get_qrcode_status?qrcode={quote(qrcode, safe='')}"
        if verify_code:
            endpoint += f"&verify_code={quote(verify_code, safe='')}"
        return await self._request_json(
            "GET",
            base_url,
            endpoint,
            operation="get_qrcode_status",
            timeout_seconds=timeout_seconds,
            authenticated_headers=False,
        )

    async def get_updates(
        self,
        credentials: WeixinCredentials,
        *,
        cursor: str,
        timeout_seconds: float = DEFAULT_LONG_POLL_TIMEOUT_SECONDS,
    ) -> dict[str, Any]:
        return await self._request_json(
            "POST",
            credentials.base_url,
            "ilink/bot/getupdates",
            operation="getupdates",
            body={"get_updates_buf": cursor, "base_info": self.base_info()},
            token=credentials.bot_token,
            timeout_seconds=timeout_seconds,
        )

    async def get_upload_url(
        self, credentials: WeixinCredentials, payload: Mapping[str, Any]
    ) -> dict[str, Any]:
        body = dict(payload)
        body["base_info"] = self.base_info()
        return await self._request_json(
            "POST",
            credentials.base_url,
            "ilink/bot/getuploadurl",
            operation="getuploadurl",
            body=body,
            token=credentials.bot_token,
            timeout_seconds=self.api_timeout_seconds,
        )

    async def send_message(
        self, credentials: WeixinCredentials, message: Mapping[str, Any]
    ) -> None:
        response = await self._request_json(
            "POST",
            credentials.base_url,
            "ilink/bot/sendmessage",
            operation="sendmessage",
            body={"msg": dict(message), "base_info": self.base_info()},
            token=credentials.bot_token,
            timeout_seconds=self.api_timeout_seconds,
        )
        _raise_for_result(response, "sendmessage")

    async def get_config(
        self,
        credentials: WeixinCredentials,
        *,
        user_id: str,
        context_token: str = "",
    ) -> dict[str, Any]:
        response = await self._request_json(
            "POST",
            credentials.base_url,
            "ilink/bot/getconfig",
            operation="getconfig",
            body={
                "ilink_user_id": user_id,
                "context_token": context_token or None,
                "base_info": self.base_info(),
            },
            token=credentials.bot_token,
            timeout_seconds=self.config_timeout_seconds,
        )
        _raise_for_result(response, "getconfig")
        return response

    async def send_typing(
        self,
        credentials: WeixinCredentials,
        *,
        user_id: str,
        typing_ticket: str,
        status: int,
    ) -> None:
        response = await self._request_json(
            "POST",
            credentials.base_url,
            "ilink/bot/sendtyping",
            operation="sendtyping",
            body={
                "ilink_user_id": user_id,
                "typing_ticket": typing_ticket,
                "status": status,
                "base_info": self.base_info(),
            },
            token=credentials.bot_token,
            timeout_seconds=self.config_timeout_seconds,
        )
        _raise_for_result(response, "sendtyping")

    async def notify_start(self, credentials: WeixinCredentials) -> None:
        await self._notify(credentials, "notifystart")

    async def notify_stop(self, credentials: WeixinCredentials) -> None:
        await self._notify(credentials, "notifystop")

    async def upload_cdn(self, url: str, ciphertext: bytes) -> str:
        _validate_https_url(url)
        timeout = self._timeout(self.api_timeout_seconds)
        try:
            response = await self._client.post(
                url,
                headers={"Content-Type": "application/octet-stream"},
                content=ciphertext,
                timeout=timeout,
            )
        except httpx.TimeoutException as exc:
            raise RequestTimeoutError("CDN upload timed out") from exc
        except httpx.HTTPError as exc:
            raise TransportError(f"CDN upload failed: {exc}") from exc
        if response.status_code != 200:
            detail = response.headers.get("x-error-message", "")
            raise HttpError(response.status_code, "CDN upload", detail[:300])
        encrypted_param = str(response.headers.get("x-encrypted-param", "")).strip()
        if not encrypted_param:
            raise ProtocolError("CDN upload response is missing x-encrypted-param")
        return encrypted_param

    async def download_cdn(self, url: str, *, maximum_bytes: int) -> bytes:
        _validate_https_url(url)
        timeout = self._timeout(self.api_timeout_seconds)
        content_length_limit = max(1, maximum_bytes)
        chunks = bytearray()
        try:
            async with self._client.stream("GET", url, timeout=timeout) as response:
                if response.status_code != 200:
                    raise HttpError(response.status_code, "CDN download")
                declared = response.headers.get("content-length")
                if (
                    declared
                    and declared.isdigit()
                    and int(declared) > content_length_limit
                ):
                    raise ProtocolError(
                        "CDN response exceeds the configured media limit"
                    )
                async for chunk in response.aiter_bytes():
                    chunks.extend(chunk)
                    if len(chunks) > content_length_limit:
                        raise ProtocolError(
                            "CDN response exceeds the configured media limit"
                        )
        except (HttpError, ProtocolError):
            raise
        except httpx.TimeoutException as exc:
            raise RequestTimeoutError("CDN download timed out") from exc
        except httpx.HTTPError as exc:
            raise TransportError(f"CDN download failed: {exc}") from exc
        return bytes(chunks)

    def base_info(self) -> dict[str, str]:
        return {
            "channel_version": PROTOCOL_COMPAT_VERSION,
            "bot_agent": self.bot_agent,
        }

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _notify(self, credentials: WeixinCredentials, operation: str) -> None:
        response = await self._request_json(
            "POST",
            credentials.base_url,
            f"ilink/bot/msg/{operation}",
            operation=operation,
            body={"base_info": self.base_info()},
            token=credentials.bot_token,
            timeout_seconds=self.config_timeout_seconds,
        )
        _raise_for_result(response, operation)

    async def _request_json(
        self,
        method: str,
        base_url: str,
        endpoint: str,
        *,
        operation: str,
        body: Mapping[str, Any] | None = None,
        token: str = "",
        timeout_seconds: float,
        authenticated_headers: bool = True,
    ) -> dict[str, Any]:
        url = _endpoint_url(base_url, endpoint)
        headers = self._headers(token, authenticated=authenticated_headers)
        try:
            response = await self._client.request(
                method,
                url,
                headers=headers,
                content=(
                    json.dumps(body, ensure_ascii=True, separators=(",", ":"))
                    if body is not None
                    else None
                ),
                timeout=self._timeout(timeout_seconds),
            )
        except httpx.TimeoutException as exc:
            raise RequestTimeoutError(f"{operation} timed out") from exc
        except httpx.HTTPError as exc:
            raise TransportError(f"{operation} transport failed: {exc}") from exc
        if response.status_code < 200 or response.status_code >= 300:
            raise HttpError(
                response.status_code,
                operation,
                _safe_response_detail(response.text),
            )
        try:
            payload = response.json()
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ProtocolError(f"{operation} returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise ProtocolError(f"{operation} response must be a JSON object")
        return payload

    def _headers(self, token: str, *, authenticated: bool) -> dict[str, str]:
        headers = {
            "iLink-App-Id": ILINK_APP_ID,
            "iLink-App-ClientVersion": str(ILINK_APP_CLIENT_VERSION),
        }
        if authenticated:
            headers.update(
                {
                    "Content-Type": "application/json",
                    "AuthorizationType": "ilink_bot_token",
                    "X-WECHAT-UIN": _random_wechat_uin(),
                }
            )
            if token.strip():
                headers["Authorization"] = f"Bearer {token.strip()}"
        return headers

    def _timeout(self, read_seconds: float) -> httpx.Timeout:
        return httpx.Timeout(
            connect=self.connect_timeout_seconds,
            read=max(0.1, read_seconds),
            write=self.api_timeout_seconds,
            pool=self.connect_timeout_seconds,
        )


def build_cdn_download_url(cdn_base_url: str, encrypted_param: str) -> str:
    _validate_https_url(cdn_base_url)
    return (
        f"{cdn_base_url.rstrip('/')}/download?encrypted_query_param="
        f"{quote(encrypted_param, safe='')}"
    )


def build_cdn_upload_url(cdn_base_url: str, upload_param: str, file_key: str) -> str:
    _validate_https_url(cdn_base_url)
    return (
        f"{cdn_base_url.rstrip('/')}/upload?encrypted_query_param="
        f"{quote(upload_param, safe='')}&filekey={quote(file_key, safe='')}"
    )


def _endpoint_url(base_url: str, endpoint: str) -> str:
    _validate_https_url(base_url)
    return urljoin(f"{base_url.rstrip('/')}/", endpoint)


def _validate_https_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ConfigurationError("iLink URLs must use absolute HTTPS URLs")


def _random_wechat_uin() -> str:
    value = int.from_bytes(secrets.token_bytes(4), byteorder="big", signed=False)
    return base64.b64encode(str(value).encode("ascii")).decode("ascii")


def _safe_response_detail(value: str) -> str:
    sanitized = re.sub(
        r'(?i)("?(?:context_token|bot_token|authorization|token)"?\s*[:=]\s*)[^,}\s]+',
        r"\1***",
        value,
    )
    return sanitized[:500]


def _raise_for_result(payload: Mapping[str, Any], operation: str) -> None:
    raw_code = payload.get("ret", 0)
    code = (
        raw_code if isinstance(raw_code, int) and not isinstance(raw_code, bool) else 0
    )
    if code != 0:
        message = payload.get("errmsg", "")
        raise ApiError(code, operation, str(message) if message is not None else "")
