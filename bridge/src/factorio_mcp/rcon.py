"""Async RCON client for a Factorio headless server (Source RCON, single response packet)."""

from __future__ import annotations

import asyncio
import struct
from collections.abc import Awaitable, Callable
from pathlib import Path

_AUTH = 3
_EXEC = 2
_MAX_COMMAND_BYTES = 8192
_BACKOFF_START = 0.5
_BACKOFF_CAP = 10.0
_ID_MAX = 2**31 - 1


class RconError(Exception):
    """Base class for RCON failures."""


class RconAuthError(RconError):
    """The server rejected the RCON password."""


class RconUnavailable(RconError):
    """The server could not be reached or broke the protocol."""


def _frame(packet_id: int, ptype: int, body: bytes) -> bytes:
    return struct.pack("<iii", len(body) + 10, packet_id, ptype) + body + b"\x00\x00"


class RconClient:
    """Serialized RCON client; reconnects lazily with exponential backoff."""

    def __init__(
        self,
        host: str,
        port: int,
        password_file: Path,
        timeout: float = 5.0,
        max_response: int = 4 * 1024 * 1024,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._host = host
        self._port = port
        self._password_file = password_file
        self._timeout = timeout
        self._max_response = max_response
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._next_id = 1
        self._backoff = 0.0

    def __repr__(self) -> str:
        return f"RconClient(host={self._host!r}, port={self._port})"

    async def execute(self, command: str) -> str:
        data = command.encode("utf-8")
        if len(data) > _MAX_COMMAND_BYTES:
            raise ValueError(f"command too long ({len(data)} > {_MAX_COMMAND_BYTES} bytes)")
        if any(ch in command for ch in ("\n", "\r", "\x00")):
            raise ValueError("command must not contain newline, carriage return or NUL")
        async with self._lock:
            if self._writer is None:
                await self._connect()
            try:
                async with asyncio.timeout(self._timeout):
                    return await self._roundtrip(data)
            except (TimeoutError, OSError, asyncio.IncompleteReadError, RconUnavailable) as exc:
                await self._drop()
                if isinstance(exc, RconUnavailable):
                    raise
                raise RconUnavailable(f"RCON I/O failed: {type(exc).__name__}") from None
            except BaseException:
                self._close_now()  # e.g. cancellation: an unread reply would desync the stream
                raise

    async def close(self) -> None:
        async with self._lock:
            await self._drop()

    def _take_id(self) -> int:
        packet_id = self._next_id
        self._next_id = packet_id + 1 if packet_id < _ID_MAX else 1
        return packet_id

    def _close_now(self) -> None:
        writer, self._reader, self._writer = self._writer, None, None
        if writer is not None:
            writer.close()

    async def _drop(self) -> None:
        writer = self._writer
        self._close_now()
        if writer is not None:
            try:
                await writer.wait_closed()
            except OSError:  # ConnectionError is a subclass
                pass

    def _bump_backoff(self) -> None:
        self._backoff = (
            _BACKOFF_START if self._backoff == 0 else min(self._backoff * 2, _BACKOFF_CAP)
        )

    async def _connect(self) -> None:
        try:
            password = self._password_file.read_text(encoding="utf-8").strip()
        except OSError:
            raise RconUnavailable("RCON password file is missing or unreadable") from None
        if self._backoff:
            await self._sleep(self._backoff)
        try:
            async with asyncio.timeout(self._timeout):
                self._reader, self._writer = await asyncio.open_connection(self._host, self._port)
                await self._authenticate(password)
        except RconAuthError:
            self._bump_backoff()
            await self._drop()
            raise
        except (TimeoutError, OSError, asyncio.IncompleteReadError, RconUnavailable) as exc:
            self._bump_backoff()
            await self._drop()
            if isinstance(exc, RconUnavailable):
                raise
            raise RconUnavailable(f"RCON connect failed: {type(exc).__name__}") from None
        except BaseException:
            self._close_now()
            raise
        self._backoff = 0.0

    async def _authenticate(self, password: str) -> None:
        if self._writer is None:
            raise RconUnavailable("RCON connection not established")
        packet_id = self._take_id()
        self._writer.write(_frame(packet_id, _AUTH, password.encode("utf-8")))
        await self._writer.drain()
        reply_id, ptype, _ = await self._read_frame()
        if ptype == 0:  # some servers send an empty value packet before the auth response
            reply_id, ptype, _ = await self._read_frame()
        if reply_id == -1:
            raise RconAuthError("RCON authentication failed")
        if reply_id != packet_id:
            raise RconUnavailable("RCON auth reply id mismatch")

    async def _roundtrip(self, data: bytes) -> str:
        if self._writer is None:
            raise RconUnavailable("RCON connection not established")
        packet_id = self._take_id()
        self._writer.write(_frame(packet_id, _EXEC, data))
        await self._writer.drain()
        reply_id, ptype, body = await self._read_frame()
        if reply_id != packet_id or ptype != 0:
            raise RconUnavailable("RCON response id/type mismatch")
        return body.decode("utf-8", errors="replace")

    async def _read_frame(self) -> tuple[int, int, bytes]:
        reader = self._reader
        if reader is None:
            raise RconUnavailable("RCON connection not established")
        (size,) = struct.unpack("<i", await reader.readexactly(4))
        if size < 10 or size > self._max_response + 10:
            raise RconUnavailable(f"RCON frame size out of range: {size}")
        payload = await reader.readexactly(size)
        packet_id, ptype = struct.unpack("<ii", payload[:8])
        return packet_id, ptype, payload[8:-2]
