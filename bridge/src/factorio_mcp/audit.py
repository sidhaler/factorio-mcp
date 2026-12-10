"""Audit log: one JSON line per tool call. Arguments, results and tokens are never logged."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Callable, Collection
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import Middleware, MiddlewareContext

from factorio_mcp.private_files import ensure_private_file

MAX_BYTES = 5 * 1024 * 1024
BACKUP_COUNT = 20  # 5 MB x 21 files max on the data volume
ANONYMOUS = "anonymous"
UNKNOWN_TOOL = "unknown"
RATE_LIMITED = "rate_limited"
RATE_LIMITED_WINDOW_S = 60.0
MAX_TRACKED_CLIENTS = 1024
_CODE_RE = re.compile(r"[a-z_]{1,32}(?=:)")


def args_digest(args: dict[str, Any] | None) -> str:
    """SHA-256 of the canonical JSON form of ``args`` (lets calls be correlated, not read)."""
    canonical = json.dumps(
        args or {}, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def error_code(exc: BaseException) -> str:
    """The ``<code>`` of a ``"<code>: <message>"`` ToolError, else a coarse class label."""
    match = _CODE_RE.match(str(exc)) if isinstance(exc, ToolError) else None
    if match is not None:
        return match.group(0)
    return "tool_error" if isinstance(exc, ToolError) else "internal"


class AuditLog:
    def __init__(
        self, path: Path, max_bytes: int = MAX_BYTES, backup_count: int = BACKUP_COUNT
    ) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Private (0600, no symlinks) before the handler opens it.
        ensure_private_file(path)
        self._handler = RotatingFileHandler(
            path, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8"
        )
        self._logger = logging.Logger(f"factorio_mcp.audit.{id(self)}")
        self._logger.addHandler(self._handler)
        self._handler.setFormatter(logging.Formatter("%(message)s"))

    def record(
        self,
        *,
        client_id: str,
        tool: str,
        ok: bool,
        error_code: str | None,
        duration_ms: float,
        args: dict[str, Any] | None,
        rate_limited_suppressed: int = 0,
    ) -> None:
        entry: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "client_id": client_id,
            "tool": tool,
            "ok": ok,
            "error_code": error_code,
            "duration_ms": round(duration_ms, 2),
            "args_sha256": args_digest(args),
        }
        if rate_limited_suppressed:
            entry["rate_limited_suppressed"] = rate_limited_suppressed
        self._logger.info(json.dumps(entry, separators=(",", ":")))

    def close(self) -> None:
        self._logger.removeHandler(self._handler)
        self._handler.close()


class _RateLimitState:
    """Per-client coalescing state: when the last rate_limited entry was written, drops since."""

    __slots__ = ("suppressed", "window_start")

    def __init__(self, window_start: float) -> None:
        self.window_start = window_start
        self.suppressed = 0


class AuditMiddleware(Middleware):
    """Audit every ``tools/call``.

    Only names of tools registered on this server are logged; anything else (a client-chosen
    string of any length) is logged as the constant ``"unknown"`` with ``error_code``
    ``"unknown_tool"``, so a caller cannot bloat or rotate away the audit log with huge names.

    ``rate_limited`` refusals are unbounded (they are not charged to the per-client budget), so
    they are coalesced per client: the first one per ``RATE_LIMITED_WINDOW_S`` is written, the
    rest are only counted. The next entry written for that client carries the dropped count as
    ``rate_limited_suppressed``. Every other entry is written as-is.
    """

    def __init__(
        self,
        log: AuditLog,
        known_tools: Collection[str],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._log = log
        self._known = known_tools
        self._clock = clock
        self._rl_state: OrderedDict[str, _RateLimitState] = OrderedDict()

    def _suppress_or_take_count(self, client_id: str, code: str | None) -> tuple[bool, int]:
        """Return ``(write, suppressed_count_to_attach)`` for one finished call."""
        state = self._rl_state.get(client_id)
        if code != RATE_LIMITED:
            if state is None:
                return True, 0
            count, state.suppressed = state.suppressed, 0
            return True, count
        now = self._clock()
        if state is not None and now - state.window_start < RATE_LIMITED_WINDOW_S:
            state.suppressed += 1
            return False, 0
        if state is None:
            if len(self._rl_state) >= MAX_TRACKED_CLIENTS:
                self._rl_state.popitem(last=False)
            state = self._rl_state[client_id] = _RateLimitState(now)
        else:
            self._rl_state.move_to_end(client_id)
            state.window_start = now
        count, state.suppressed = state.suppressed, 0
        return True, count

    async def on_call_tool(self, context: MiddlewareContext[Any], call_next: Any) -> Any:
        token = get_access_token()
        client_id = token.client_id if token is not None else ANONYMOUS
        tool_name = context.message.name
        known = tool_name in self._known
        started = time.perf_counter()
        code: str | None = None
        try:
            return await call_next(context)
        except asyncio.CancelledError:
            # A client disconnect or shutdown: record it as a failed call, then propagate.
            code = "cancelled"
            raise
        except Exception as exc:
            code = error_code(exc)
            raise
        finally:
            if code is not None and code != RATE_LIMITED and not known:
                code = "unknown_tool"
            write, suppressed = self._suppress_or_take_count(client_id, code)
            if write:
                self._log.record(
                    client_id=client_id,
                    tool=tool_name if known else UNKNOWN_TOOL,
                    ok=code is None,
                    error_code=code,
                    duration_ms=(time.perf_counter() - started) * 1000,
                    args=context.message.arguments,
                    rate_limited_suppressed=suppressed,
                )
