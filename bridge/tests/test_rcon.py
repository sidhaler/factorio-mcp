"""Tests for the RCON client, against an in-process fake RCON server."""

from __future__ import annotations

import asyncio
import contextlib
import struct
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest

from factorio_mcp.rcon import RconAuthError, RconClient, RconError, RconUnavailable

PASSWORD = "s3cret-test-pw"  # noqa: S105 - test value, only ever used against the fake server

AUTH, EXEC, RESPONSE = 3, 2, 0


def frame(packet_id: int, ptype: int, body: bytes) -> bytes:
    return struct.pack("<iii", len(body) + 10, packet_id, ptype) + body + b"\x00\x00"


async def read_frame(reader: asyncio.StreamReader) -> tuple[int, int, bytes]:
    (size,) = struct.unpack("<i", await reader.readexactly(4))
    data = await reader.readexactly(size)
    packet_id, ptype = struct.unpack("<ii", data[:8])
    return packet_id, ptype, data[8:-2]


class FakeRcon:
    """Minimal Factorio-style RCON server (single response packet per command)."""

    def __init__(self, password: str = PASSWORD) -> None:
        self.password = password
        self.handler: Callable[[str], str] = lambda cmd: f"echo:{cmd}"
        self.received: list[str] = []
        self.connections = 0
        self.drop_after_first_reply = False  # close the first connection after one reply
        self.reply_delay = 0.0  # seconds to wait before each reply
        self.silent = False  # never answer commands
        self.oversize_announce: int | None = None  # announce this size, send nothing else
        self.port = 0
        self._server: asyncio.Server | None = None

    async def start(self, port: int = 0) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        first = self.connections == 1
        try:
            packet_id, ptype, body = await read_frame(reader)
            assert ptype == AUTH
            ok = body.decode() == self.password
            writer.write(frame(packet_id if ok else -1, 2, b""))
            await writer.drain()
            if not ok:
                return
            while True:
                packet_id, ptype, body = await read_frame(reader)
                assert ptype == EXEC
                command = body.decode()
                self.received.append(command)
                if self.silent:
                    continue
                if self.oversize_announce is not None:
                    writer.write(struct.pack("<i", self.oversize_announce))
                    await writer.drain()
                    continue
                if self.reply_delay:
                    await asyncio.sleep(self.reply_delay)
                writer.write(frame(packet_id, RESPONSE, self.handler(command).encode()))
                await writer.drain()
                if first and self.drop_after_first_reply:
                    return
        except (asyncio.IncompleteReadError, ConnectionError):
            return
        finally:
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()


@pytest.fixture
async def fake() -> AsyncIterator[FakeRcon]:
    server = FakeRcon()
    await server.start()
    yield server
    await server.stop()


@pytest.fixture
def password_file(tmp_path: Path) -> Path:
    path = tmp_path / "rcon-password"
    path.write_text(PASSWORD + "\n")
    return path


@pytest.fixture
async def client(fake: FakeRcon, password_file: Path) -> AsyncIterator[RconClient]:
    rcon = RconClient("127.0.0.1", fake.port, password_file, timeout=2.0)
    yield rcon
    await rcon.close()


async def test_execute_roundtrip(fake: FakeRcon, client: RconClient) -> None:
    fake.handler = lambda cmd: "2.1.25" if cmd == "/version" else "?"
    assert await client.execute("/version") == "2.1.25"


async def test_empty_response_body(fake: FakeRcon, client: RconClient) -> None:
    fake.handler = lambda _cmd: ""
    assert await client.execute("/silent") == ""


async def test_utf8_roundtrip_and_replace(fake: FakeRcon, client: RconClient) -> None:
    fake.handler = lambda cmd: cmd
    assert await client.execute("/say zażółć") == "/say zażółć"


async def test_wrong_password_raises_auth_error(fake: FakeRcon, tmp_path: Path) -> None:
    bad = tmp_path / "bad-pw"
    bad.write_text("wrong-password-value\n")
    rcon = RconClient("127.0.0.1", fake.port, bad, timeout=2.0)
    with pytest.raises(RconAuthError) as excinfo:
        await rcon.execute("/version")
    assert "wrong-password-value" not in str(excinfo.value)
    assert "wrong-password-value" not in repr(excinfo.value)
    assert PASSWORD not in str(excinfo.value)
    assert "wrong-password-value" not in repr(rcon)
    assert isinstance(excinfo.value, RconError)
    # the socket is closed; the next execute retries the connection
    with pytest.raises(RconAuthError):
        await rcon.execute("/version")
    assert fake.connections == 2
    await rcon.close()


async def test_missing_password_file_raises_unavailable(fake: FakeRcon, tmp_path: Path) -> None:
    missing = tmp_path / "nope" / "pw"
    rcon = RconClient("127.0.0.1", fake.port, missing, timeout=2.0)
    with pytest.raises(RconUnavailable) as excinfo:
        await rcon.execute("/version")
    assert PASSWORD not in str(excinfo.value)
    assert fake.connections == 0


async def test_password_reread_on_every_connect(fake: FakeRcon, tmp_path: Path) -> None:
    path = tmp_path / "pw"
    path.write_text("wrong\n")
    rcon = RconClient("127.0.0.1", fake.port, path, timeout=2.0)
    with pytest.raises(RconAuthError):
        await rcon.execute("/version")
    path.write_text(PASSWORD + "\n")
    assert await rcon.execute("/version") == "echo:/version"
    await rcon.close()


async def test_reconnects_after_server_drop(fake: FakeRcon, client: RconClient) -> None:
    fake.drop_after_first_reply = True
    assert await client.execute("/a") == "echo:/a"
    with pytest.raises(RconUnavailable):
        await client.execute("/b")
    assert await client.execute("/c") == "echo:/c"
    assert fake.connections == 2


async def test_timeout_raises_unavailable(fake: FakeRcon, password_file: Path) -> None:
    fake.silent = True
    rcon = RconClient("127.0.0.1", fake.port, password_file, timeout=0.2)
    with pytest.raises(RconUnavailable):
        await rcon.execute("/version")
    await rcon.close()


async def test_oversized_frame_rejected(fake: FakeRcon, password_file: Path) -> None:
    max_response = 1024
    fake.oversize_announce = max_response + 11
    rcon = RconClient("127.0.0.1", fake.port, password_file, timeout=2.0, max_response=max_response)
    with pytest.raises(RconUnavailable):
        await rcon.execute("/version")
    await rcon.close()


async def test_undersized_frame_rejected(fake: FakeRcon, password_file: Path) -> None:
    fake.oversize_announce = 9
    rcon = RconClient("127.0.0.1", fake.port, password_file, timeout=2.0)
    with pytest.raises(RconUnavailable):
        await rcon.execute("/version")
    await rcon.close()


async def test_rejects_newline_and_long_commands(fake: FakeRcon, client: RconClient) -> None:
    for bad in ("/a\nb", "/a\rb", "/a\x00b", "/" + "x" * 8192):
        with pytest.raises(ValueError, match="command"):
            await client.execute(bad)
    assert fake.received == []
    assert fake.connections == 0
    # exactly 8192 bytes is fine
    assert await client.execute("/" + "x" * 8191) == "echo:/" + "x" * 8191


async def test_concurrent_calls_serialized(fake: FakeRcon, client: RconClient) -> None:
    async def slow(cmd: str) -> str:
        return await client.execute(cmd)

    results = await asyncio.gather(*(slow(f"/n{i}") for i in range(10)))
    assert results == [f"echo:/n{i}" for i in range(10)]
    assert fake.connections == 1


async def test_packet_ids_wrap(fake: FakeRcon, client: RconClient) -> None:
    client._next_id = 2**31 - 2
    for i in range(4):
        assert await client.execute(f"/w{i}") == f"echo:/w{i}"


async def _unused_port() -> int:
    server = await asyncio.start_server(lambda _r, _w: None, "127.0.0.1", 0)
    port: int = server.sockets[0].getsockname()[1]
    server.close()
    await server.wait_closed()
    return port


async def test_backoff_doubles_caps_and_resets(password_file: Path) -> None:
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    port = await _unused_port()
    rcon = RconClient("127.0.0.1", port, password_file, timeout=1.0, sleep=fake_sleep)
    for _ in range(8):
        with pytest.raises(RconUnavailable):
            await rcon.execute("/x")
    assert sleeps == [0.5, 1.0, 2.0, 4.0, 8.0, 10.0, 10.0]

    server = FakeRcon()
    await server.start(port)
    try:
        sleeps.clear()
        assert await rcon.execute("/ok") == "echo:/ok"  # still waits once, then succeeds
        assert sleeps == [10.0]
        await rcon.close()
        sleeps.clear()
        assert await rcon.execute("/ok2") == "echo:/ok2"
        assert sleeps == []  # reset after a successful auth
    finally:
        await rcon.close()
        await server.stop()


async def test_cancel_mid_request_then_next_call_succeeds(
    fake: FakeRcon, client: RconClient
) -> None:
    fake.reply_delay = 0.3
    task = asyncio.ensure_future(client.execute("/slow"))
    await asyncio.sleep(0.1)  # request written, reply not yet sent
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    fake.reply_delay = 0.0
    assert await client.execute("/next") == "echo:/next"
