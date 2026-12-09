"""Tests for the mod protocol client, using a stub in place of a real RCON socket."""

from __future__ import annotations

import json

import pytest

from factorio_mcp.protocol import PROTOCOL_VERSION, ModClient, ModError
from factorio_mcp.rcon import RconAuthError, RconUnavailable


class StubRcon:
    def __init__(self, response: str = "", exc: Exception | None = None) -> None:
        self.response = response
        self.exc = exc
        self.sent: list[str] = []

    async def execute(self, command: str) -> str:
        self.sent.append(command)
        if self.exc is not None:
            raise self.exc
        return self.response


def envelope(**kw: object) -> str:
    return json.dumps({"v": 1, **kw})


async def test_call_builds_single_line_ascii_json() -> None:
    stub = StubRcon(envelope(ok=True, data={"x": 1}))
    result = await ModClient(stub).call("mcp_say", {"text": "zażółć\n"})
    assert result == {"x": 1}
    (line,) = stub.sent
    assert line.startswith("/mcp_say ")
    assert "\n" not in line
    assert line.isascii()
    assert json.loads(line.split(" ", 1)[1]) == {"text": "zażółć\n"}


async def test_call_without_params_sends_bare_command() -> None:
    stub = StubRcon(envelope(ok=True, data=None))
    await ModClient(stub).call("mcp_ping")
    assert stub.sent == ["/mcp_ping"]
    assert PROTOCOL_VERSION == 1


async def test_unknown_command_text_means_mod_missing() -> None:
    stub = StubRcon('Unknown command "mcp_ping".')
    with pytest.raises(ModError) as ei:
        await ModClient(stub).call("mcp_ping")
    assert ei.value.code == "unavailable"
    assert "mcp-advisor" in ei.value.message


async def test_non_object_json_means_mod_missing() -> None:
    with pytest.raises(ModError) as ei:
        await ModClient(StubRcon("[1,2]")).call("mcp_ping")
    assert ei.value.code == "unavailable"


async def test_version_mismatch() -> None:
    stub = StubRcon('{"v":2,"ok":true,"data":{}}')
    with pytest.raises(ModError) as ei:
        await ModClient(stub).call("mcp_ping")
    assert ei.value.code == "protocol_mismatch"


async def test_error_envelope_passthrough() -> None:
    stub = StubRcon('{"v":1,"ok":false,"error":{"code":"bad_request","message":"x"}}')
    with pytest.raises(ModError) as ei:
        await ModClient(stub).call("mcp_ping")
    assert (ei.value.code, ei.value.message) == ("bad_request", "x")
    assert str(ei.value) == "bad_request: x"


async def test_unknown_error_code_becomes_internal() -> None:
    stub = StubRcon('{"v":1,"ok":false,"error":{"code":"weird","message":"m"}}')
    with pytest.raises(ModError) as ei:
        await ModClient(stub).call("mcp_ping")
    assert ei.value.code == "internal"


async def test_error_message_is_clamped_and_sanitized() -> None:
    msg = "a\x1b[31m" + "b" * 1000
    stub = StubRcon(envelope(ok=False, error={"code": "internal", "message": msg}))
    with pytest.raises(ModError) as ei:
        await ModClient(stub).call("mcp_ping")
    assert len(ei.value.message) <= 300
    assert "\x1b" not in ei.value.message


async def test_malformed_error_body_is_internal() -> None:
    stub = StubRcon(envelope(ok=False, error="boom"))
    with pytest.raises(ModError) as ei:
        await ModClient(stub).call("mcp_ping")
    assert ei.value.code == "internal"


async def test_rcon_unavailable_maps() -> None:
    with pytest.raises(ModError) as ei:
        await ModClient(StubRcon(exc=RconUnavailable("down"))).call("mcp_ping")
    assert (ei.value.code, ei.value.message) == ("unavailable", "Game server is not reachable")


async def test_rcon_auth_error_maps_without_hinting_password() -> None:
    with pytest.raises(ModError) as ei:
        await ModClient(StubRcon(exc=RconAuthError("bad pw"))).call("mcp_ping")
    assert ei.value.code == "unavailable"
    assert "password" not in ei.value.message.lower()


async def test_too_large_request_is_bad_request() -> None:
    with pytest.raises(ModError) as ei:
        await ModClient(StubRcon(exc=ValueError("too long"))).call("mcp_ping", {"a": 1})
    assert (ei.value.code, ei.value.message) == ("bad_request", "request too large")


@pytest.mark.parametrize("name", ["mcp_ping; /sc", "ping", "mcp_", "MCP_ping", "mcp_" + "a" * 33])
async def test_rejects_bad_command_name(name: str) -> None:
    stub = StubRcon()
    with pytest.raises(ValueError, match="command"):
        await ModClient(stub).call(name)
    assert stub.sent == []


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
async def test_non_finite_params_rejected_before_sending(bad: float) -> None:
    stub = StubRcon(envelope(ok=True, data=None))
    with pytest.raises(ValueError, match="finite"):
        await ModClient(stub).call("mcp_x", {"n": bad})
    assert stub.sent == []


async def test_boolean_version_is_not_protocol_1() -> None:
    stub = StubRcon('{"v":true,"ok":true,"data":{}}')
    with pytest.raises(ModError) as ei:
        await ModClient(stub).call("mcp_ping")
    assert ei.value.code == "protocol_mismatch"


async def test_deeply_nested_reply_is_protocol_error() -> None:
    depth = 100_000
    stub = StubRcon('{"v":1,"ok":true,"data":' + "[" * depth + "]" * depth + "}")
    with pytest.raises(ModError) as ei:
        await ModClient(stub).call("mcp_ping")
    assert ei.value.code == "protocol_mismatch"
    assert ei.value.message == "malformed response from mod"
