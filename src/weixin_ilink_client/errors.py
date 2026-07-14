"""Public exception hierarchy for the iLink client."""

from __future__ import annotations


class WeixinIlinkError(Exception):
    """Base exception for all package errors."""


class ConfigurationError(WeixinIlinkError):
    """Raised when local client configuration is invalid."""


class AuthenticationError(WeixinIlinkError):
    """Raised when QR login or stored credentials are invalid."""


class ProtocolError(WeixinIlinkError):
    """Raised when the remote service returns an invalid payload."""


class HttpError(WeixinIlinkError):
    """Raised for non-successful HTTP responses."""

    def __init__(self, status_code: int, operation: str, detail: str = "") -> None:
        self.status_code = status_code
        self.operation = operation
        self.detail = detail
        suffix = f": {detail}" if detail else ""
        super().__init__(f"{operation} failed with HTTP {status_code}{suffix}")


class TransportError(WeixinIlinkError):
    """Raised when DNS, TCP, TLS, or another transport operation fails."""


class RequestTimeoutError(TransportError):
    """Raised when an HTTP request exceeds its configured timeout."""


class ApiError(WeixinIlinkError):
    """Raised when an iLink response contains a non-zero result code."""

    def __init__(self, code: int, operation: str, message: str = "") -> None:
        self.code = code
        self.operation = operation
        self.message = message
        suffix = f": {message}" if message else ""
        super().__init__(f"{operation} failed with code {code}{suffix}")


class SessionPausedError(ApiError):
    """Raised while a stale-token cooldown is active."""

    def __init__(self, retry_after_seconds: float) -> None:
        self.retry_after_seconds = max(0.0, retry_after_seconds)
        super().__init__(
            -14,
            "session",
            f"retry after {self.retry_after_seconds:.0f} seconds",
        )


class MediaError(WeixinIlinkError):
    """Raised when media encryption, upload, or download fails."""


class MediaTooLargeError(MediaError):
    """Raised before media larger than the configured limit is transferred."""

    def __init__(self, actual_bytes: int, maximum_bytes: int) -> None:
        self.actual_bytes = actual_bytes
        self.maximum_bytes = maximum_bytes
        super().__init__(
            f"media is {actual_bytes} bytes, limit is {maximum_bytes} bytes"
        )


class UnsupportedCapabilityError(WeixinIlinkError):
    """Raised for operations unsupported by the current iLink protocol."""
