from collections.abc import Awaitable, Callable

import pytest

from factorio_mcp.game import Game
from factorio_mcp.protocol import ModClient, ModError

pytestmark = pytest.mark.integration


async def test_production_after_flow(
    mod_client: ModClient, test_sc: Callable[[str], Awaitable[str]]
) -> None:
    await test_sc(
        'game.forces.player.get_item_production_statistics("nauvis").on_flow("iron-plate", 10)'
    )
    game = Game(mod_client)
    totals = await game.production_totals("nauvis", "item")
    assert totals.produced["iron-plate"] >= 10
    rates = await game.production(precision="one_minute", names=["iron-plate"])
    assert [e.name for e in rates.entries] == ["iron-plate"]
    assert rates.entries[0].produced_per_min > 0


async def test_fluid_kind_works(mod_client: ModClient) -> None:
    rates = await Game(mod_client).production(kind="fluid", top=5)
    assert rates.kind == "fluid"


async def test_unknown_item_is_not_found(mod_client: ModClient) -> None:
    with pytest.raises(ModError) as exc:
        await mod_client.call("mcp_production", {"names": ["no-such-item"]})
    assert exc.value.code == "not_found"


@pytest.mark.parametrize("name", ["[gps=1,1]", "ż" * 60, ""])
async def test_weird_names_are_bad_request_or_not_found(mod_client: ModClient, name: str) -> None:
    with pytest.raises(ModError) as exc:
        await mod_client.call("mcp_production", {"names": [name]})
    assert exc.value.code in {"bad_request", "not_found"}
