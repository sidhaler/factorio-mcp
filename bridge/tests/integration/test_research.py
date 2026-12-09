from collections.abc import Awaitable, Callable

import pytest

from factorio_mcp.game import Game
from factorio_mcp.protocol import ModClient

pytestmark = pytest.mark.integration


async def test_new_game_has_trigger_techs(mod_client: ModClient) -> None:
    page = await Game(mod_client).technologies(filter="available", page_size=100)
    triggered = [t for t in page.items if t.trigger is not None]
    assert triggered
    assert all(t.unit is None for t in triggered)
    assert all("type" in (t.trigger or {}) for t in triggered)


async def test_research_reflects_scripted_research(
    mod_client: ModClient, test_sc: Callable[[str], Awaitable[str]]
) -> None:
    game = Game(mod_client)
    before = await game.research()
    assert "automation" not in before.researched
    everything = await game.technologies(filter="all", page_size=100)
    successors = [t for t in everything.items if "automation" in t.prerequisites]
    assert successors, "vanilla 2.1 has techs that require automation"
    # In vanilla, successors also need other prerequisites: research those too.
    others = sorted({p for t in successors for p in t.prerequisites} | {"automation"})
    for name in others:
        await test_sc(f'game.forces.player.technologies["{name}"].researched = true')
    after = await game.research()
    assert "automation" in after.researched
    assert "automation" not in after.available
    new = set(after.available) - set(before.available)
    assert new, "a successor of automation should have become available"
    detail = await game.technologies(names=sorted(new))
    assert {t.name for t in detail.items} == new
    assert any("automation" in t.prerequisites for t in detail.items)


async def test_tech_pagination_totals_consistent(mod_client: ModClient) -> None:
    game = Game(mod_client)
    first = await game.technologies(filter="all", page=1, page_size=20)
    assert first.total > 20
    seen = [t.name for t in first.items]
    pages = (first.total + 19) // 20
    for p in range(2, pages + 1):
        nxt = await game.technologies(filter="all", page=p, page_size=20)
        assert nxt.total == first.total
        seen.extend(t.name for t in nxt.items)
    assert len(seen) == first.total
    assert len(set(seen)) == first.total


async def test_unknown_tech_name_is_not_found(mod_client: ModClient) -> None:
    from factorio_mcp.protocol import ModError

    with pytest.raises(ModError) as exc:
        await mod_client.call("mcp_tech", {"names": ["no-such-tech"]})
    assert exc.value.code == "not_found"
    assert "no-such-tech" not in exc.value.message
