"""Client for the mcp-advisor mod's JSON-over-RCON protocol (bridge side)."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, Protocol

from factorio_mcp.rcon import RconAuthError, RconUnavailable

PROTOCOL_VERSION = 1

_COMMAND_RE = re.compile(r"mcp_[a-z_]{1,32}")
_KNOWN_CODES = frozenset(
    {
        "bad_request",
        "not_found",
        "internal",
        "unavailable",
        "protocol_mismatch",
        "rate_limited",
        "forbidden",
    }
)
_MAX_MESSAGE = 300
_MOD_MISSING = "mcp-advisor mod is not installed or not loaded"


class ModError(Exception):
    """An error reported by (or on the way to) the mod."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code, message)
        self.code = code
        self.message = message

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


class _Executor(Protocol):
    async def execute(self, command: str) -> str: ...


def _clean(text: str) -> str:
    """Treat mod-supplied text as data: drop control characters, clamp length."""
    return "".join(ch for ch in text if ch.isprintable())[:_MAX_MESSAGE]


class ModClient:
    def __init__(self, rcon: _Executor) -> None:
        self._rcon = rcon

    async def call(self, command: str, params: Mapping[str, Any] | None = None) -> Any:
        if not _COMMAND_RE.fullmatch(command):
            raise ValueError("invalid command name")
        line = "/" + command
        if params:
            try:
                encoded = json.dumps(
                    params, separators=(",", ":"), ensure_ascii=True, allow_nan=False
                )
            except ValueError:
                raise ValueError("parameters must be finite JSON values") from None
            line += " " + encoded
        try:
            raw = await self._rcon.execute(line)
        except (RconUnavailable, RconAuthError):
            raise ModError("unavailable", "Game server is not reachable") from None
        except ValueError:
            raise ModError("bad_request", "request too large") from None
        return self._parse(raw)

    @staticmethod
    def _parse(raw: str) -> Any:
        try:
            body = json.loads(raw)
        except ValueError:
            raise ModError("unavailable", _MOD_MISSING) from None
        except RecursionError:
            raise ModError("protocol_mismatch", "malformed response from mod") from None
        if not isinstance(body, dict):
            raise ModError("unavailable", _MOD_MISSING)
        version = body.get("v")
        # bool is an int subclass and True == 1, so it has to be excluded explicitly.
        if isinstance(version, bool) or version != PROTOCOL_VERSION:
            raise ModError("protocol_mismatch", "mod speaks an unsupported protocol version")
        if body.get("ok") is True:
            return body.get("data")
        error = body.get("error")
        if not isinstance(error, dict):
            raise ModError("internal", "malformed error response from mod")
        code = error.get("code")
        message = error.get("message")
        raise ModError(
            code if isinstance(code, str) and code in _KNOWN_CODES else "internal",
            _clean(message) if isinstance(message, str) else "unknown error",
        )
