"""``factorio-mcp`` command line: ``serve`` and static token management.

Exit codes: 0 success, 1 operational failure (or ``revoke ID`` matched nothing),
2 invalid usage or input (nothing is written to the database in that case).

``token create`` prints the plaintext token, and nothing else, on stdout so it
can be piped; metadata goes to stderr. No command ever prints a token hash.
"""

from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NoReturn

from factorio_mcp.settings import load_settings
from factorio_mcp.tokens import (
    MAX_EXPIRES_IN,
    REVOKE_ALL,
    TokenInfo,
    TokenStore,
    validate_expires_in,
    validate_name,
    validate_scopes,
    validate_token_id,
)

DB_FILENAME = "tokens.sqlite3"
_SCOPE_ALIASES = {
    "read": "factorio:read",
    "chat": "factorio:chat",
    "factorio:read": "factorio:read",
    "factorio:chat": "factorio:chat",
}
# ASCII digits only: ``\d`` would also accept non-ASCII decimal digits.
_EXPIRES_RE = re.compile(r"([0-9]{1,9})([dhm])")
_UNITS = {"d": timedelta(days=1), "h": timedelta(hours=1), "m": timedelta(minutes=1)}


class UsageError(Exception):
    """Invalid command line input; maps to exit code 2."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise UsageError(message)


def parse_scopes(raw: str) -> set[str]:
    parts = raw.split(",")
    scopes: set[str] = set()
    for part in parts:
        scope = _SCOPE_ALIASES.get(part.strip())
        if scope is None:
            allowed = ", ".join(k for k in _SCOPE_ALIASES if ":" not in k)
            raise UsageError(f"unknown or empty scope; allowed: {allowed}")
        scopes.add(scope)
    return set(validate_scopes(scopes))


def parse_expires(raw: str | None) -> timedelta | None:
    if raw is None:
        return None
    match = _EXPIRES_RE.fullmatch(raw)
    if match is None:
        raise UsageError("--expires must look like 30d, 12h or 45m")
    amount = int(match.group(1))
    unit = _UNITS[match.group(2)]
    if amount < 1 or amount * unit > MAX_EXPIRES_IN:
        raise UsageError("--expires must be between 1m and 365d")
    return validate_expires_in(amount * unit)


def _build_parser() -> argparse.ArgumentParser:
    common = _Parser(add_help=False)
    common.add_argument(
        "--db",
        type=Path,
        default=None,
        help=f"token database (default: $FMCP_DATA_DIR/{DB_FILENAME})",
    )

    parser = _Parser(prog="factorio-mcp")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    commands.add_parser("serve", help="run the MCP server")
    token = commands.add_parser("token", help="manage static bearer tokens")
    actions = token.add_subparsers(dest="action", required=True, parser_class=_Parser)

    create = actions.add_parser("create", parents=[common], help="create a token")
    create.add_argument("--name", required=True, help="label, 1..64 printable characters")
    create.add_argument("--scopes", required=True, help="comma separated: read,chat")
    create.add_argument("--expires", default=None, help="lifetime such as 30d, 12h, 45m")

    actions.add_parser("list", parents=[common], help="list tokens (never shows secrets)")

    revoke = actions.add_parser("revoke", parents=[common], help="revoke a token")
    revoke.add_argument("token_id", metavar="ID|all")
    return parser


def _db_path(arg: Path | None) -> Path:
    if arg is not None:
        return arg
    try:
        settings = load_settings()
    except ValueError as exc:
        raise UsageError(str(exc)) from exc
    return settings.data_dir / DB_FILENAME


def _fmt(dt: datetime | None, default: str = "-") -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt is not None else default


def _cmd_create(args: argparse.Namespace) -> int:
    # Validate everything before the database is opened or created.
    try:
        name = validate_name(args.name)
    except ValueError as exc:
        raise UsageError(str(exc)) from exc
    scopes = parse_scopes(args.scopes)
    expires_in = parse_expires(args.expires)
    store = TokenStore(_db_path(args.db))
    try:
        token, info = store.create(name, scopes, expires_in)
    finally:
        store.close()
    print(
        f"created token id={info.id} name={info.name} "
        f"scopes={','.join(sorted(info.scopes))} expires={_fmt(info.expires_at, 'never')}",
        file=sys.stderr,
    )
    print("store it now; it cannot be shown again", file=sys.stderr)
    print(token, flush=True)
    return 0


def _render(infos: list[TokenInfo], now: datetime) -> str:
    header = ("ID", "NAME", "SCOPES", "CREATED", "EXPIRES", "LAST_USED", "STATUS")
    rows = [header] + [
        (
            i.id,
            i.name,
            ",".join(sorted(i.scopes)),
            _fmt(i.created_at),
            _fmt(i.expires_at, "never"),
            _fmt(i.last_used_at),
            i.status(now),
        )
        for i in infos
    ]
    widths = [max(len(r[c]) for r in rows) for c in range(len(header))]
    return "\n".join(
        "  ".join(v.ljust(w) for v, w in zip(r, widths, strict=True)).rstrip() for r in rows
    )


def _cmd_list(args: argparse.Namespace) -> int:
    store = TokenStore(_db_path(args.db))
    try:
        infos = store.list()
    finally:
        store.close()
    print(_render(infos, datetime.now(UTC)))
    return 0


def _cmd_revoke(args: argparse.Namespace) -> int:
    try:
        token_id = validate_token_id(args.token_id)
    except ValueError as exc:
        raise UsageError(str(exc)) from exc
    store = TokenStore(_db_path(args.db))
    try:
        count = store.revoke(token_id)
    finally:
        store.close()
    print(f"revoked {count} token(s)")
    return 0 if count > 0 or token_id == REVOKE_ALL else 1


def _cmd_serve(_args: argparse.Namespace) -> int:
    # Imported here so the token commands do not pay for FastMCP's import time.
    import uvicorn

    from factorio_mcp.game import Game
    from factorio_mcp.protocol import ModClient
    from factorio_mcp.rcon import RconClient
    from factorio_mcp.server import build_http_app, build_server
    from factorio_mcp.snapshots import SnapshotStore

    try:
        settings = load_settings()
    except ValueError as exc:
        raise UsageError(str(exc)) from exc
    rcon = RconClient(settings.rcon_host, settings.rcon_port, settings.rcon_password_file)
    game = Game(ModClient(rcon))
    snapshots = SnapshotStore(settings.data_dir / "snapshots.sqlite3")
    tokens = TokenStore(settings.data_dir / DB_FILENAME)
    server = build_server(settings, game, snapshots, tokens, on_shutdown=rcon.close)
    app = build_http_app(server, settings)
    try:
        uvicorn.run(
            app,
            host=settings.listen_host,
            port=settings.listen_port,
            # The failed-auth limiter resolves X-Forwarded-For itself, from trusted peers only.
            proxy_headers=False,
            server_header=False,
            log_level="info",
            access_log=False,
            # Bound total concurrent connections (503 beyond) and drop idle keep-alives fast.
            limit_concurrency=64,
            timeout_keep_alive=5,
        )
    finally:
        tokens.close()
        snapshots.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    # Files created by this process (database, -wal, -shm) must be private.
    old_umask = os.umask(0o077)
    try:
        args = _build_parser().parse_args(argv)
        if args.command == "serve":
            return _cmd_serve(args)
        handlers = {"create": _cmd_create, "list": _cmd_list, "revoke": _cmd_revoke}
        return handlers[args.action](args)
    except UsageError as exc:
        print(f"factorio-mcp: error: {exc}", file=sys.stderr)
        return 2
    except SystemExit as exc:  # --help
        return exc.code if isinstance(exc.code, int) else 2
    except (OSError, sqlite3.Error) as exc:
        print(f"factorio-mcp: error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        os.umask(old_umask)


if __name__ == "__main__":
    sys.exit(main())
