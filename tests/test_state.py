from __future__ import annotations

import stat
from pathlib import Path

import pytest

from weixin_ilink_client.state import (
    JsonCredentialStore,
    JsonStateStore,
    MemoryStateStore,
)
from weixin_ilink_client.types import WeixinCredentials


@pytest.mark.asyncio
async def test_memory_store_bounds_seen_messages() -> None:
    store = MemoryStateStore(seen_limit=2)
    await store.mark_seen("a", "one")
    await store.mark_seen("a", "two")
    await store.mark_seen("a", "three")
    assert not await store.has_seen("a", "one")
    assert await store.has_seen("a", "three")


@pytest.mark.asyncio
async def test_json_state_roundtrip_and_permissions(tmp_path: Path) -> None:
    path = tmp_path / "runtime.json"
    first = JsonStateStore(path)
    await first.set_cursor("account", "cursor")
    await first.set_context_token("account", "peer", "secret")
    await first.mark_seen("account", "message")

    second = JsonStateStore(path)
    assert await second.get_cursor("account") == "cursor"
    assert await second.get_context_token("account", "peer") == "secret"
    assert await second.has_seen("account", "message")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.asyncio
async def test_credential_store_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "accounts.json"
    store = JsonCredentialStore(path)
    credentials = WeixinCredentials("account", "token", "https://api.example", "user")
    await store.save("personal", credentials)
    assert await store.get("personal") == credentials
    assert await store.local_tokens() == ("token",)
    assert await store.remove("personal")
    assert await store.get("personal") is None
