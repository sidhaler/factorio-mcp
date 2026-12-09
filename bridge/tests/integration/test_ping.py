import json

import pytest

from factorio_mcp.protocol import ModClient
from factorio_mcp.rcon import RconClient

pytestmark = pytest.mark.integration


async def test_ping_returns_protocol_1(mod_client: ModClient) -> None:
    data = await mod_client.call("mcp_ping")
    assert data["protocol"] == 1
    assert data["game_version"].startswith("2.1")
    assert "nauvis" in data["surfaces"]


@pytest.mark.parametrize("param", ["[1,2]", '["a"]'])
async def test_json_array_parameter_is_bad_request(factorio_rcon: RconClient, param: str) -> None:
    # The real json_to_table decodes an array to an integer-keyed table: it must be refused.
    reply = json.loads(await factorio_rcon.execute(f"/mcp_ping {param}"))
    assert reply["ok"] is False
    assert reply["error"]["code"] == "bad_request"


@pytest.mark.parametrize("param", ["{}", "[]"])
async def test_empty_parameter_object_or_array_is_accepted(
    factorio_rcon: RconClient, param: str
) -> None:
    reply = json.loads(await factorio_rcon.execute(f"/mcp_ping {param}"))
    assert reply["ok"] is True
