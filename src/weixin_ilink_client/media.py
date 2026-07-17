"""AES and CDN media helpers."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import mimetypes
import secrets
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from weixin_ilink_client.constants import (
    DEFAULT_CDN_BASE_URL,
    DEFAULT_MEDIA_MAX_BYTES,
    DEFAULT_VOICE_BITS_PER_SAMPLE,
    DEFAULT_VOICE_SAMPLE_RATE,
    SILK_ENCODING_TYPE,
)
from weixin_ilink_client.errors import (
    HttpError,
    MediaError,
    MediaTooLargeError,
    ProtocolError,
    TransportError,
    UnsupportedCapabilityError,
)
from weixin_ilink_client.protocol import (
    IlinkTransport,
    build_cdn_download_url,
    build_cdn_upload_url,
)
from weixin_ilink_client.types import (
    DownloadedMedia,
    MediaKind,
    MessageItem,
    MessageItemType,
    UploadedMedia,
    UploadMediaType,
    WeixinCredentials,
)

_AES_BLOCK_BITS = 128
_AES_KEY_BYTES = 16
logger = logging.getLogger(__name__)


def aes_ecb_padded_size(plaintext_size: int) -> int:
    """Return ciphertext size after PKCS7 padding."""

    if plaintext_size < 0:
        raise ValueError("plaintext size cannot be negative")
    return ((plaintext_size // _AES_KEY_BYTES) + 1) * _AES_KEY_BYTES


def encrypt_aes_ecb(plaintext: bytes, key: bytes) -> bytes:
    _validate_key(key)
    padder = padding.PKCS7(_AES_BLOCK_BITS).padder()
    padded = padder.update(plaintext) + padder.finalize()
    encryptor = Cipher(algorithms.AES128(key), modes.ECB()).encryptor()
    return encryptor.update(padded) + encryptor.finalize()


def decrypt_aes_ecb(ciphertext: bytes, key: bytes) -> bytes:
    _validate_key(key)
    if not ciphertext or len(ciphertext) % _AES_KEY_BYTES != 0:
        raise MediaError("AES ciphertext must be a non-empty multiple of 16 bytes")
    decryptor = Cipher(algorithms.AES128(key), modes.ECB()).decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()
    unpadder = padding.PKCS7(_AES_BLOCK_BITS).unpadder()
    try:
        return unpadder.update(padded) + unpadder.finalize()
    except ValueError as exc:
        raise MediaError("media has invalid AES padding") from exc


def parse_wire_aes_key(encoded: str) -> bytes:
    """Parse both raw-key and ASCII-hex-key base64 variants seen in iLink."""

    try:
        decoded = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise MediaError("media AES key is not valid base64") from exc
    if len(decoded) == _AES_KEY_BYTES:
        return decoded
    if len(decoded) == 32:
        try:
            key = bytes.fromhex(decoded.decode("ascii"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise MediaError("media AES key contains invalid hexadecimal data") from exc
        _validate_key(key)
        return key
    raise MediaError("media AES key must decode to 16 bytes or 32 ASCII hex bytes")


def encode_wire_aes_key(key: bytes) -> str:
    """Encode the key in the ASCII-hex base64 form used by official sends."""

    _validate_key(key)
    return base64.b64encode(key.hex().encode("ascii")).decode("ascii")


async def upload_media(
    transport: IlinkTransport,
    credentials: WeixinCredentials,
    *,
    peer_id: str,
    content: bytes,
    kind: MediaKind,
    file_name: str,
    cdn_base_url: str = DEFAULT_CDN_BASE_URL,
    maximum_bytes: int = DEFAULT_MEDIA_MAX_BYTES,
    maximum_attempts: int = 3,
) -> UploadedMedia:
    """Encrypt and upload one image, video, file, or voice payload."""

    if len(content) > maximum_bytes:
        raise MediaTooLargeError(len(content), maximum_bytes)
    if not content:
        raise MediaError("cannot upload empty media")
    media_type = {
        MediaKind.IMAGE: UploadMediaType.IMAGE,
        MediaKind.VIDEO: UploadMediaType.VIDEO,
        MediaKind.FILE: UploadMediaType.FILE,
        MediaKind.VOICE: UploadMediaType.VOICE,
    }[kind]
    file_key = secrets.token_hex(16)
    aes_key = secrets.token_bytes(_AES_KEY_BYTES)
    ciphertext = encrypt_aes_ecb(content, aes_key)
    attempts = max(1, maximum_attempts)
    upload_url_payload = {
        "filekey": file_key,
        "media_type": int(media_type),
        "to_user_id": peer_id,
        "rawsize": len(content),
        "rawfilemd5": hashlib.md5(content, usedforsecurity=False).hexdigest(),
        "filesize": len(ciphertext),
        "no_need_thumb": True,
        "aeskey": aes_key.hex(),
    }
    response: dict[str, Any] | None = None
    for attempt in range(1, attempts + 1):
        try:
            response = await transport.get_upload_url(
                credentials,
                upload_url_payload,
            )
            break
        except HttpError as exc:
            if 400 <= exc.status_code < 500 or attempt == attempts:
                raise
        except TransportError:
            if attempt == attempts:
                raise
        delay = _retry_delay_seconds(attempt)
        logger.warning(
            "retrying getuploadurl after transient failure: attempt=%s/%s delay=%.1fs",
            attempt,
            attempts,
            delay,
        )
        await asyncio.sleep(delay)
    if response is None:
        raise MediaError("getuploadurl did not return a response")
    full_url = _optional_string(response.get("upload_full_url"))
    upload_param = _optional_string(response.get("upload_param"))
    if full_url:
        upload_url = full_url
    elif upload_param:
        upload_url = build_cdn_upload_url(cdn_base_url, upload_param, file_key)
    else:
        raise ProtocolError("getuploadurl returned neither URL nor upload parameter")

    download_param = ""
    for attempt in range(1, attempts + 1):
        try:
            download_param = await transport.upload_cdn(upload_url, ciphertext)
            break
        except HttpError as exc:
            if 400 <= exc.status_code < 500 or attempt == attempts:
                raise
        except TransportError:
            if attempt == attempts:
                raise
        delay = _retry_delay_seconds(attempt)
        logger.warning(
            "retrying CDN upload after transient failure: attempt=%s/%s delay=%.1fs",
            attempt,
            attempts,
            delay,
        )
        await asyncio.sleep(delay)
    if not download_param:
        raise MediaError("CDN upload did not return a download parameter")
    return UploadedMedia(
        kind=kind,
        file_key=file_key,
        download_param=download_param,
        aes_key=aes_key,
        plaintext_size=len(content),
        ciphertext_size=len(ciphertext),
        file_name=Path(file_name).name or "file.bin",
    )


async def download_media(
    transport: IlinkTransport,
    item: MessageItem,
    *,
    cdn_base_url: str = DEFAULT_CDN_BASE_URL,
    maximum_bytes: int = DEFAULT_MEDIA_MAX_BYTES,
) -> DownloadedMedia:
    """Download and decrypt one inbound media item."""

    kind = item.media_kind
    if kind is None or item.media is None:
        raise MediaError("message item does not contain downloadable media")
    media = item.media
    if media.full_url:
        url = media.full_url
    elif media.encrypt_query_param:
        url = build_cdn_download_url(cdn_base_url, media.encrypt_query_param)
    else:
        raise MediaError("media item has no CDN URL or encrypted parameter")

    key: bytes | None = None
    if item.image_aes_key_hex:
        try:
            key = bytes.fromhex(item.image_aes_key_hex)
        except ValueError as exc:
            raise MediaError("image AES key contains invalid hexadecimal data") from exc
        _validate_key(key)
    elif media.aes_key:
        key = parse_wire_aes_key(media.aes_key)

    encrypted = await transport.download_cdn(
        url,
        maximum_bytes=aes_ecb_padded_size(maximum_bytes),
    )
    content = decrypt_aes_ecb(encrypted, key) if key is not None else encrypted
    if len(content) > maximum_bytes:
        raise MediaTooLargeError(len(content), maximum_bytes)
    file_name, content_type = _media_metadata(item, kind)
    return DownloadedMedia(kind, content, content_type, file_name)


def uploaded_media_item(uploaded: UploadedMedia) -> dict[str, Any]:
    """Build the single wire ``MessageItem`` for an uploaded object."""

    media = {
        "encrypt_query_param": uploaded.download_param,
        "aes_key": encode_wire_aes_key(uploaded.aes_key),
        "encrypt_type": 1,
    }
    if uploaded.kind is MediaKind.IMAGE:
        return {
            "type": int(MessageItemType.IMAGE),
            "image_item": {
                "media": media,
                "mid_size": uploaded.ciphertext_size,
            },
        }
    if uploaded.kind is MediaKind.VIDEO:
        return {
            "type": int(MessageItemType.VIDEO),
            "video_item": {
                "media": media,
                "video_size": uploaded.ciphertext_size,
            },
        }
    if uploaded.kind is MediaKind.FILE:
        return {
            "type": int(MessageItemType.FILE),
            "file_item": {
                "media": media,
                "file_name": uploaded.file_name,
                "len": str(uploaded.plaintext_size),
            },
        }
    raise UnsupportedCapabilityError("outbound voice is not supported by iLink")


def uploaded_voice_item(
    uploaded: UploadedMedia,
    *,
    duration_ms: int,
    sample_rate: int = DEFAULT_VOICE_SAMPLE_RATE,
    bits_per_sample: int = DEFAULT_VOICE_BITS_PER_SAMPLE,
) -> dict[str, Any]:
    """Build the wire ``MessageItem`` for an uploaded Tencent SILK voice."""

    if uploaded.kind is not MediaKind.VOICE:
        raise MediaError("uploaded media is not a voice payload")
    if duration_ms <= 0:
        raise MediaError("voice duration must be positive")
    if sample_rate <= 0 or bits_per_sample <= 0:
        raise MediaError("voice audio metadata must be positive")
    return {
        "type": int(MessageItemType.VOICE),
        "voice_item": {
            "media": {
                "encrypt_query_param": uploaded.download_param,
                "aes_key": encode_wire_aes_key(uploaded.aes_key),
                "encrypt_type": 1,
            },
            "encode_type": SILK_ENCODING_TYPE,
            "bits_per_sample": bits_per_sample,
            "sample_rate": sample_rate,
            "playtime": duration_ms,
        },
    }


def _media_metadata(item: MessageItem, kind: MediaKind) -> tuple[str, str]:
    if kind is MediaKind.FILE:
        name = Path(item.file_name).name or "file.bin"
        content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
        return name, content_type
    if kind is MediaKind.IMAGE:
        return "image.bin", "application/octet-stream"
    if kind is MediaKind.VIDEO:
        return "video.mp4", "video/mp4"
    return "voice.silk", "audio/silk"


def _validate_key(key: bytes) -> None:
    if len(key) != _AES_KEY_BYTES:
        raise MediaError("AES-128 key must contain exactly 16 bytes")


def _optional_string(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _retry_delay_seconds(attempt: int) -> float:
    return float(min(2 ** max(0, attempt - 1), 4))
