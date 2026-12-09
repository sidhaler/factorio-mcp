import pytest

from factorio_mcp.protocol import ModClient

pytestmark = pytest.mark.integration


async def test_chat_prints(mod_client: ModClient) -> None:
    data = await mod_client.call("mcp_chat", {"text": "hello [gps=1,1] from test"})
    assert data["sent"] is True
