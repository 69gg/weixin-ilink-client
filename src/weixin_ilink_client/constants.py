"""Wire-level constants for the supported iLink protocol revision."""

from __future__ import annotations

from typing import Final

PACKAGE_VERSION: Final = "0.1.3"
PROTOCOL_COMPAT_VERSION: Final = "2.4.6"
DEFAULT_BOT_AGENT: Final = f"weixin-ilink-client/{PACKAGE_VERSION}"
DEFAULT_CLI_BOT_AGENT: Final = f"weixin-ilink-client-cli/{PACKAGE_VERSION}"
ILINK_APP_ID: Final = "bot"
DEFAULT_API_BASE_URL: Final = "https://ilinkai.weixin.qq.com"
DEFAULT_CDN_BASE_URL: Final = "https://novac2c.cdn.weixin.qq.com/c2c"
DEFAULT_BOT_TYPE: Final = "3"
DEFAULT_API_TIMEOUT_SECONDS: Final = 15.0
DEFAULT_CONFIG_TIMEOUT_SECONDS: Final = 10.0
DEFAULT_LONG_POLL_TIMEOUT_SECONDS: Final = 35.0
DEFAULT_MEDIA_MAX_BYTES: Final = 100 * 1024 * 1024
DEFAULT_STALE_TOKEN_PAUSE_SECONDS: Final = 60 * 60.0
STALE_TOKEN_ERROR_CODE: Final = -14
QR_SESSION_TTL_SECONDS: Final = 5 * 60.0
MAX_LOCAL_LOGIN_TOKENS: Final = 10
SEEN_MESSAGE_LIMIT: Final = 2048
TENCENT_SILK_HEADER: Final = b"\x02#!SILK_V3"
SILK_ENCODING_TYPE: Final = 6
DEFAULT_VOICE_SAMPLE_RATE: Final = 24_000
DEFAULT_VOICE_BITS_PER_SAMPLE: Final = 16


def encode_client_version(version: str) -> int:
    """Encode ``major.minor.patch`` as the uint32 expected by iLink."""

    values: list[int] = []
    for part in version.split(".")[:3]:
        try:
            values.append(int(part))
        except ValueError:
            values.append(0)
    values.extend([0] * (3 - len(values)))
    major, minor, patch = values
    return ((major & 0xFF) << 16) | ((minor & 0xFF) << 8) | (patch & 0xFF)


ILINK_APP_CLIENT_VERSION: Final = encode_client_version(PROTOCOL_COMPAT_VERSION)
