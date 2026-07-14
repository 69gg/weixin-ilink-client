"""Pluggable runtime state and secure JSON stores."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
from collections import deque
from pathlib import Path
from typing import Any, Protocol

from weixin_ilink_client.constants import SEEN_MESSAGE_LIMIT
from weixin_ilink_client.errors import ConfigurationError
from weixin_ilink_client.types import WeixinCredentials


class StateStore(Protocol):
    """Persistence contract used by the long-poll client."""

    async def get_cursor(self, account_id: str) -> str:
        """Return the last committed update cursor."""

    async def set_cursor(self, account_id: str, cursor: str) -> None:
        """Commit an update cursor."""

    async def get_context_token(self, account_id: str, peer_id: str) -> str:
        """Return the latest context token for a peer."""

    async def set_context_token(
        self, account_id: str, peer_id: str, token: str
    ) -> None:
        """Persist the latest context token for a peer."""

    async def has_seen(self, account_id: str, message_key: str) -> bool:
        """Return whether an inbound message was successfully handled."""

    async def mark_seen(self, account_id: str, message_key: str) -> None:
        """Record a successfully handled inbound message."""

    async def get_pause_until(self, account_id: str) -> float:
        """Return a UNIX timestamp until which requests should pause."""

    async def set_pause_until(self, account_id: str, timestamp: float) -> None:
        """Persist a stale-token cooldown deadline."""


class MemoryStateStore:
    """In-memory store suitable for tests and ephemeral integrations."""

    def __init__(self, *, seen_limit: int = SEEN_MESSAGE_LIMIT) -> None:
        self._cursors: dict[str, str] = {}
        self._context_tokens: dict[tuple[str, str], str] = {}
        self._seen: dict[str, deque[str]] = {}
        self._seen_sets: dict[str, set[str]] = {}
        self._pause_until: dict[str, float] = {}
        self._seen_limit = max(1, seen_limit)
        self._lock = asyncio.Lock()

    async def get_cursor(self, account_id: str) -> str:
        async with self._lock:
            return self._cursors.get(account_id, "")

    async def set_cursor(self, account_id: str, cursor: str) -> None:
        async with self._lock:
            self._cursors[account_id] = cursor

    async def get_context_token(self, account_id: str, peer_id: str) -> str:
        async with self._lock:
            return self._context_tokens.get((account_id, peer_id), "")

    async def set_context_token(
        self, account_id: str, peer_id: str, token: str
    ) -> None:
        async with self._lock:
            self._context_tokens[(account_id, peer_id)] = token

    async def has_seen(self, account_id: str, message_key: str) -> bool:
        async with self._lock:
            return message_key in self._seen_sets.get(account_id, set())

    async def mark_seen(self, account_id: str, message_key: str) -> None:
        async with self._lock:
            queue = self._seen.setdefault(account_id, deque())
            values = self._seen_sets.setdefault(account_id, set())
            if message_key in values:
                return
            queue.append(message_key)
            values.add(message_key)
            while len(queue) > self._seen_limit:
                values.discard(queue.popleft())

    async def get_pause_until(self, account_id: str) -> float:
        async with self._lock:
            return self._pause_until.get(account_id, 0.0)

    async def set_pause_until(self, account_id: str, timestamp: float) -> None:
        async with self._lock:
            self._pause_until[account_id] = timestamp


class JsonStateStore:
    """Single-process atomic JSON implementation of :class:`StateStore`."""

    def __init__(self, path: Path, *, seen_limit: int = SEEN_MESSAGE_LIMIT) -> None:
        self.path = path
        self._seen_limit = max(1, seen_limit)
        self._lock = asyncio.Lock()
        self._loaded = False
        self._data: dict[str, Any] = _empty_runtime_state()

    async def get_cursor(self, account_id: str) -> str:
        async with self._lock:
            await self._ensure_loaded()
            return _string_dict(self._data["cursors"]).get(account_id, "")

    async def set_cursor(self, account_id: str, cursor: str) -> None:
        async with self._lock:
            await self._ensure_loaded()
            _string_dict(self._data["cursors"])[account_id] = cursor
            await self._write()

    async def get_context_token(self, account_id: str, peer_id: str) -> str:
        async with self._lock:
            await self._ensure_loaded()
            tokens = _nested_string_dict(self._data["context_tokens"])
            return tokens.get(account_id, {}).get(peer_id, "")

    async def set_context_token(
        self, account_id: str, peer_id: str, token: str
    ) -> None:
        async with self._lock:
            await self._ensure_loaded()
            tokens = _nested_string_dict(self._data["context_tokens"])
            tokens.setdefault(account_id, {})[peer_id] = token
            await self._write()

    async def has_seen(self, account_id: str, message_key: str) -> bool:
        async with self._lock:
            await self._ensure_loaded()
            seen = _list_dict(self._data["seen"])
            return message_key in seen.get(account_id, [])

    async def mark_seen(self, account_id: str, message_key: str) -> None:
        async with self._lock:
            await self._ensure_loaded()
            seen = _list_dict(self._data["seen"])
            values = seen.setdefault(account_id, [])
            if message_key in values:
                return
            values.append(message_key)
            del values[: -self._seen_limit]
            await self._write()

    async def get_pause_until(self, account_id: str) -> float:
        async with self._lock:
            await self._ensure_loaded()
            pauses = _number_dict(self._data["pause_until"])
            return pauses.get(account_id, 0.0)

    async def set_pause_until(self, account_id: str, timestamp: float) -> None:
        async with self._lock:
            await self._ensure_loaded()
            _number_dict(self._data["pause_until"])[account_id] = timestamp
            await self._write()

    async def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._data = await asyncio.to_thread(_read_runtime_state, self.path)
        self._loaded = True

    async def _write(self) -> None:
        await asyncio.to_thread(_atomic_write_json, self.path, self._data)


class JsonCredentialStore:
    """Atomic alias-to-credentials store used by the bundled CLI."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = asyncio.Lock()

    async def list(self) -> dict[str, WeixinCredentials]:
        async with self._lock:
            payload = await asyncio.to_thread(_read_json_object, self.path)
            accounts = payload.get("accounts", {})
            if not isinstance(accounts, dict):
                return {}
            result: dict[str, WeixinCredentials] = {}
            for alias, raw in accounts.items():
                if not isinstance(alias, str) or not isinstance(raw, dict):
                    continue
                credentials = _credentials_from_dict(raw)
                if credentials is not None:
                    result[alias] = credentials
            return result

    async def get(self, alias: str) -> WeixinCredentials | None:
        return (await self.list()).get(alias)

    async def save(self, alias: str, credentials: WeixinCredentials) -> None:
        normalized = _normalize_alias(alias)
        async with self._lock:
            payload = await asyncio.to_thread(_read_json_object, self.path)
            accounts = payload.setdefault("accounts", {})
            if not isinstance(accounts, dict):
                accounts = {}
                payload["accounts"] = accounts
            accounts[normalized] = {
                "account_id": credentials.account_id,
                "bot_token": credentials.bot_token,
                "base_url": credentials.base_url,
                "user_id": credentials.user_id,
                "saved_at": time.time(),
            }
            payload["version"] = 1
            await asyncio.to_thread(_atomic_write_json, self.path, payload)

    async def remove(self, alias: str) -> bool:
        normalized = _normalize_alias(alias)
        async with self._lock:
            payload = await asyncio.to_thread(_read_json_object, self.path)
            accounts = payload.get("accounts", {})
            if not isinstance(accounts, dict) or normalized not in accounts:
                return False
            del accounts[normalized]
            await asyncio.to_thread(_atomic_write_json, self.path, payload)
            return True

    async def local_tokens(self, *, limit: int = 10) -> tuple[str, ...]:
        accounts = await self.list()
        tokens = [item.bot_token for item in accounts.values() if item.bot_token]
        return tuple(tokens[-max(0, limit) :])


def default_state_dir() -> Path:
    """Return the XDG-aware default state directory for the CLI."""

    configured = os.environ.get("XDG_STATE_HOME", "").strip()
    root = Path(configured).expanduser() if configured else Path.home() / ".local/state"
    return root / "weixin-ilink-client"


def _empty_runtime_state() -> dict[str, Any]:
    return {
        "version": 1,
        "cursors": {},
        "context_tokens": {},
        "seen": {},
        "pause_until": {},
    }


def _read_runtime_state(path: Path) -> dict[str, Any]:
    payload = _read_json_object(path)
    empty = _empty_runtime_state()
    for key in ("cursors", "context_tokens", "seen", "pause_until"):
        value = payload.get(key)
        if isinstance(value, dict):
            empty[key] = value
    return empty


def _read_json_object(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
        value = json.loads(raw)
    except FileNotFoundError:
        return {"version": 1, "accounts": {}}
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigurationError(f"cannot read state file {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ConfigurationError(f"state file {path} must contain a JSON object")
    return value


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary_path = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=True, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
        path.chmod(0o600)
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise


def _normalize_alias(alias: str) -> str:
    normalized = alias.strip()
    if not normalized:
        raise ConfigurationError("account alias cannot be empty")
    if any(character in normalized for character in ("/", "\\", "\x00")):
        raise ConfigurationError("account alias contains an invalid character")
    return normalized


def _credentials_from_dict(value: dict[str, Any]) -> WeixinCredentials | None:
    account_id = value.get("account_id")
    token = value.get("bot_token")
    base_url = value.get("base_url")
    user_id = value.get("user_id")
    if not isinstance(account_id, str) or not account_id:
        return None
    if not isinstance(token, str) or not token:
        return None
    if not isinstance(user_id, str) or not user_id:
        return None
    if not isinstance(base_url, str) or not base_url:
        return None
    return WeixinCredentials(account_id, token, base_url, user_id)


def _string_dict(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ConfigurationError("invalid string mapping in state")
    return value


def _nested_string_dict(value: object) -> dict[str, dict[str, str]]:
    if not isinstance(value, dict):
        raise ConfigurationError("invalid nested string mapping in state")
    return value


def _list_dict(value: object) -> dict[str, list[str]]:
    if not isinstance(value, dict):
        raise ConfigurationError("invalid list mapping in state")
    return value


def _number_dict(value: object) -> dict[str, float]:
    if not isinstance(value, dict):
        raise ConfigurationError("invalid number mapping in state")
    return value
