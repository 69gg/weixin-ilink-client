"""Minimal command-line interface for local account diagnostics."""

from __future__ import annotations

import argparse
import asyncio
import sys
from contextlib import suppress
from importlib.metadata import version
from pathlib import Path

import qrcode

from weixin_ilink_client.auth import QrLoginManager
from weixin_ilink_client.client import AsyncWeixinIlinkClient
from weixin_ilink_client.constants import DEFAULT_CLI_BOT_AGENT
from weixin_ilink_client.errors import WeixinIlinkError
from weixin_ilink_client.protocol import IlinkTransport
from weixin_ilink_client.state import (
    JsonCredentialStore,
    JsonStateStore,
    default_state_dir,
)
from weixin_ilink_client.types import InboundMessage, QrStatus, WeixinCredentials


def main() -> None:
    """Run the CLI and translate expected failures into a concise exit status."""

    parser = _build_parser()
    args = parser.parse_args()
    try:
        exit_code = asyncio.run(_dispatch(args))
    except KeyboardInterrupt:
        print("\n已取消。", file=sys.stderr)
        exit_code = 130
    except WeixinIlinkError as exc:
        print(f"错误: {exc}", file=sys.stderr)
        exit_code = 1
    raise SystemExit(exit_code)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="weixin-ilink",
        description="Unofficial async WeChat iLink client diagnostics",
    )
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=default_state_dir(),
        help="local state directory (default: %(default)s)",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {version('weixin-ilink-client')}",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    login = commands.add_parser("login", help="connect an account using a QR code")
    login.add_argument("--alias", default="default", help="local account alias")

    commands.add_parser("status", help="list locally stored account status")

    listen = commands.add_parser("listen", help="print incoming messages")
    listen.add_argument("alias", nargs="?", default="default")

    logout = commands.add_parser("logout", help="remove local credentials")
    logout.add_argument("alias", nargs="?", default="default")
    return parser


async def _dispatch(args: argparse.Namespace) -> int:
    state_dir = Path(args.state_dir).expanduser().resolve()
    credentials = JsonCredentialStore(state_dir / "accounts.json")
    command = str(args.command)
    if command == "login":
        return await _login(credentials, str(args.alias))
    if command == "status":
        return await _status(credentials)
    if command == "listen":
        return await _listen(credentials, state_dir, str(args.alias))
    if command == "logout":
        return await _logout(credentials, str(args.alias))
    raise RuntimeError(f"unknown command: {command}")


async def _login(store: JsonCredentialStore, alias: str) -> int:
    manager = QrLoginManager(transport=IlinkTransport(bot_agent=DEFAULT_CLI_BOT_AGENT))
    try:
        local_tokens = await store.local_tokens()
        session = await manager.start(local_tokens=local_tokens)
        _print_qr(session.qrcode_url)
        print("请使用微信扫描二维码并确认。")
        while True:
            result = await manager.poll(session)
            if result.credentials is not None:
                await store.save(alias, result.credentials)
                account_id = _redact(result.credentials.account_id)
                print(f"已保存账号 {alias} ({account_id}).")
                return 0
            if result.already_connected:
                print("服务端报告该账号已经绑定; 本地凭据未更改.")
                return 0
            if result.status is QrStatus.NEED_VERIFY_CODE:
                code = await asyncio.to_thread(input, "请输入微信显示的数字: ")
                manager.submit_verify_code(session, code)
                continue
            if result.status in (QrStatus.EXPIRED, QrStatus.VERIFY_CODE_BLOCKED):
                if session.refresh_count >= 3:
                    print("二维码多次失效, 登录已停止.", file=sys.stderr)
                    return 1
                await manager.refresh(session, local_tokens=local_tokens)
                _print_qr(session.qrcode_url)
                continue
            await asyncio.sleep(1.0)
    finally:
        await manager.aclose()


async def _status(store: JsonCredentialStore) -> int:
    accounts = await store.list()
    if not accounts:
        print("没有本地账号。")
        return 0
    for alias, item in sorted(accounts.items()):
        print(
            f"{alias}: account={_redact(item.account_id)} "
            f"user={_redact(item.user_id)} base={item.base_url}"
        )
    return 0


async def _listen(store: JsonCredentialStore, state_dir: Path, alias: str) -> int:
    credentials = await _required_credentials(store, alias)
    runtime_state = JsonStateStore(state_dir / f"{_safe_alias(alias)}.state.json")
    client = AsyncWeixinIlinkClient(
        credentials,
        transport=IlinkTransport(bot_agent=DEFAULT_CLI_BOT_AGENT),
        state_store=runtime_state,
    )

    async def print_message(message: InboundMessage) -> None:
        summary = message.text or "<media>"
        print(
            f"[{message.created_at_ms}] {_redact(message.from_user_id)}: {summary}",
            flush=True,
        )

    try:
        async with client:
            await client.run(print_message)
    finally:
        await client.aclose()
    return 0


async def _logout(store: JsonCredentialStore, alias: str) -> int:
    credentials = await store.get(alias)
    if credentials is None:
        print(f"账号 {alias} 不存在。")
        return 0
    client = AsyncWeixinIlinkClient(credentials)
    try:
        await client.start()
    except WeixinIlinkError as exc:
        print(f"停止通知失败, 仍将删除本地凭据: {exc}", file=sys.stderr)
    finally:
        await client.aclose()
    await store.remove(alias)
    print(f"已删除账号 {alias} 的本地凭据。")
    return 0


async def _required_credentials(
    store: JsonCredentialStore, alias: str
) -> WeixinCredentials:
    credentials = await store.get(alias)
    if credentials is None:
        from weixin_ilink_client.errors import ConfigurationError

        raise ConfigurationError(f"account alias does not exist: {alias}")
    return credentials


def _print_qr(value: str) -> None:
    code = qrcode.QRCode(border=1)
    code.add_data(value)
    code.make(fit=True)
    with suppress(AttributeError, OSError):
        code.print_ascii(invert=True)
    print(f"二维码链接: {value}")


def _redact(value: str) -> str:
    if len(value) <= 8:
        return "***"
    return f"{value[:4]}...{value[-4:]}"


def _safe_alias(value: str) -> str:
    return "".join(character if character.isalnum() else "_" for character in value)


if __name__ == "__main__":
    main()
