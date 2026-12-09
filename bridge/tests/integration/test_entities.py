"""Entity counters (mcp_entities / mcp_recount) against the real game.

The session server is shared by every integration module, so each test works on its own row of
the map and asserts deltas rather than absolute counts. Positions are near the spawn, where
chunks are generated in a fresh map.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

import pytest

from factorio_mcp.game import Game
from factorio_mcp.protocol import ModClient
from factorio_mcp.rcon import RconClient, RconError

from .conftest import RCON_HOST, RCON_PORT, FactorioTestServer

pytestmark = pytest.mark.integration

Sc = Callable[[str], Awaitable[str]]
SURFACE = "game.surfaces.nauvis"


def _create(name: str, x: float, y: float, extra: str = "") -> str:
    """Lua expression creating `name` at (x, y) for the player force."""
    return f'{SURFACE}.create_entity{{name="{name}", position={{{x}, {y}}}, force="player"{extra}}}'


def _at(name: str, x: float, y: float) -> str:
    """Lua expression: the entity `name` at (x, y), or nil."""
    return f'{SURFACE}.find_entity("{name}", {{{x}, {y}}})'


async def _ok(test_sc: Sc, lua: str) -> str:
    reply = await test_sc(lua)
    assert "Error" not in reply, reply
    return reply


# Every test row lives in this box; the timing test only uses create_entity, which ignores terrain.
ARENA = "{{-64, -64}, {-32, -32}}"


@pytest.fixture(autouse=True)
async def _flat_arena(test_sc: Sc) -> None:
    """Make the test rows independent of the random map.

    Each session generates a new map, so the rows may hold water, fish, trees, rocks or cliffs.
    create_entity ignores collisions but LuaEntity.revive does not: a ghost on water silently
    stays a ghost. Remove all neutral entities and pave the box before every test.
    """
    await _ok(
        test_sc,
        f"local s = {SURFACE}; "
        f'for _, e in pairs(s.find_entities_filtered{{area={ARENA}, force="neutral"}}) do '
        "e.destroy() end; "
        "local tiles = {}; for x = -64, -33 do for y = -64, -33 do "
        'tiles[#tiles + 1] = {name = "refined-concrete", position = {x, y}} end end; '
        "s.set_tiles(tiles)",
    )


async def _counts(game: Game) -> dict[str, int]:
    return dict((await game.entities("nauvis")).counts.get("nauvis", {}))


async def _settle(game: Game) -> dict[str, int]:
    """Counts after deferred on_object_destroyed events had a few ticks to arrive.

    With no players online the test server only advances when it handles a command, so a few
    cheap round trips are enough to get past the end of the next tick.
    """
    for _ in range(3):
        await game.entities("nauvis")
    return await _counts(game)


def _delta(before: dict[str, int], after: dict[str, int], name: str) -> int:
    return after.get(name, 0) - before.get(name, 0)


async def test_build_and_destroy_tracked(mod_client: ModClient, test_sc: Sc) -> None:
    game = Game(mod_client)
    before = await _counts(game)
    await _ok(test_sc, _create("wooden-chest", -60.5, -60.5, ", raise_built=true"))
    built = await _counts(game)
    assert _delta(before, built, "wooden-chest") == 1
    await _ok(test_sc, f"{_at('wooden-chest', -60.5, -60.5)}.destroy{{raise_destroy=true}}")
    after = await _counts(game)
    assert _delta(before, after, "wooden-chest") == 0


async def test_ghost_not_counted(mod_client: ModClient, test_sc: Sc) -> None:
    game = Game(mod_client)
    before = await _counts(game)
    reply = await test_sc(
        f'{SURFACE}.create_entity{{name="entity-ghost", inner_name="assembling-machine-1", '
        'position={-50.5, -56.5}, force="player", raise_built=true}'
    )
    assert "Error" not in reply
    after = await _settle(game)
    assert "entity-ghost" not in after
    assert _delta(before, after, "assembling-machine-1") == 0
    assert after == before


async def test_enemy_force_not_counted(mod_client: ModClient, test_sc: Sc) -> None:
    game = Game(mod_client)
    before = await _counts(game)
    reply = await test_sc(
        f'{SURFACE}.create_entity{{name="gun-turret", position={{-40, -52}}, force="enemy", '
        "raise_built=true}"
    )
    assert "Error" not in reply
    after = await _settle(game)
    assert after == before


async def test_counts_match_recount_after_mixed_sequence(
    mod_client: ModClient, test_sc: Sc
) -> None:
    game = Game(mod_client)
    before = await _counts(game)
    y = -48.5
    for i in range(5):
        await _ok(test_sc, _create("iron-chest", -60.5 + i, y, ", raise_built=true"))
    # died, scripted destroy, clone, ghost revive, built without raise, destroyed without raise
    await _ok(test_sc, f"{_at('iron-chest', -60.5, y)}.die()")
    await _ok(test_sc, f"{_at('iron-chest', -59.5, y)}.destroy{{raise_destroy=true}}")
    await _ok(
        test_sc,
        f"{SURFACE}.clone_entities{{entities={{{_at('iron-chest', -58.5, y)}}}, "
        "destination_offset={0, 2}}",
    )
    await _ok(
        test_sc,
        f'assert({SURFACE}.create_entity{{name="entity-ghost", inner_name="iron-chest", '
        f'position={{-50.5, {y}}}, force="player"}}.revive{{raise_revive=true}}) ',
    )
    await _ok(test_sc, _create("iron-chest", -49.5, y))  # no event: invisible until a recount
    await _ok(test_sc, f"{_at('iron-chest', -57.5, y)}.destroy()")
    settled = await _settle(game)
    # +5 built, -1 died, -1 destroyed, +1 clone, +1 revive, -1 unraised destroy = +4
    assert _delta(before, settled, "iron-chest") == 4
    result = await game.recount("nauvis")
    assert result.surface == "nauvis"
    # the unraised create_entity is the only thing events cannot see
    assert result.drift == 1
    assert result.after_total == result.before_total + 1
    again = await game.recount("nauvis")
    assert again.drift == 0
    assert _delta(before, await _counts(game), "iron-chest") == 5


async def test_fast_replace_keeps_counts_exact(mod_client: ModClient, test_sc: Sc) -> None:
    game = Game(mod_client)
    await game.recount("nauvis")
    before = await _counts(game)
    await _ok(test_sc, _create("transport-belt", -60.5, -44.5, ", raise_built=true"))
    reply = await test_sc(
        _create(
            "fast-transport-belt",
            -60.5,
            -44.5,
            ", fast_replace=true, spill=false, raise_built=true",
        )
    )
    assert "Error" not in reply
    after = await _settle(game)
    assert _delta(before, after, "transport-belt") == 0  # +1 built, -1 replaced
    assert _delta(before, after, "fast-transport-belt") == 1
    assert (await game.recount("nauvis")).drift == 0


async def test_destroy_without_raise_event(mod_client: ModClient, test_sc: Sc) -> None:
    """destroy() raises no script event; on_object_destroyed still catches it (exact)."""
    game = Game(mod_client)
    await game.recount("nauvis")
    before = await _counts(game)
    await _ok(test_sc, _create("steel-chest", -60.5, -40.5, ", raise_built=true"))
    assert _delta(before, await _counts(game), "steel-chest") == 1
    await _ok(test_sc, f"{_at('steel-chest', -60.5, -40.5)}.destroy()")
    after = await _settle(game)
    assert _delta(before, after, "steel-chest") == 0
    assert (await game.recount("nauvis")).drift == 0


async def test_recount_timing_5000_entities(mod_client: ModClient, test_sc: Sc) -> None:
    game = Game(mod_client)
    await game.recount("nauvis")
    await _ok(
        test_sc,
        f"{SURFACE}.request_to_generate_chunks({{50, 85}}, 3); "
        f"{SURFACE}.force_generate_chunk_requests()",
    )
    before = await _counts(game)
    # 100 x 50 wooden chests created WITHOUT raise_built: only a recount can see them.
    await _ok(
        test_sc,
        f"local s = {SURFACE}; for x = 0, 99 do for y = 0, 49 do "
        's.create_entity{name="wooden-chest", position={x + 0.5, y + 60.5}, force="player"} '
        "end end",
    )
    start = time.perf_counter()
    await game.entities("nauvis")
    baseline = time.perf_counter() - start
    start = time.perf_counter()
    first = await game.recount("nauvis")
    first_s = time.perf_counter() - start
    assert first.drift == 5000
    start = time.perf_counter()
    second = await game.recount("nauvis")
    second_s = time.perf_counter() - start
    assert second.drift == 0
    print(
        f"\nmcp_recount nauvis, {second.after_total} counted entities: "
        f"first {first_s * 1000:.1f} ms, steady {second_s * 1000:.1f} ms, "
        f"mcp_entities baseline {baseline * 1000:.1f} ms"
    )
    assert _delta(before, await _counts(game), "wooden-chest") == 5000
    # remove them without raising events: every one must still be subtracted
    await _ok(
        test_sc,
        f'for _, e in pairs({SURFACE}.find_entities_filtered{{name="wooden-chest", '
        "area={{0, 60}, {100, 110}}}) do e.destroy() end",
    )
    after = await _settle(game)
    assert _delta(before, after, "wooden-chest") == 0
    assert (await game.recount("nauvis")).drift == 0


async def _fresh_sc(server: FactorioTestServer) -> tuple[RconClient, Sc]:
    """A new RCON client (old ones die with the container) and a warmed-up /sc runner."""
    client = RconClient(RCON_HOST, RCON_PORT, server.password_file)
    for _ in range(3):
        try:
            await client.execute("/sc local _ = 1")
        except RconError:
            await asyncio.sleep(1.0)

    async def run(lua: str) -> str:
        reply = await client.execute(f"/sc {lua}")
        if "achievement" in reply.lower():
            reply = await client.execute(f"/sc {lua}")
        return reply

    return client, run


async def _save(client: RconClient) -> None:
    await client.execute("/server-save")
    await asyncio.sleep(3.0)


async def test_mod_added_to_existing_save_counts_existing_entities(
    factorio_server: FactorioTestServer, factorio_rcon: RconClient
) -> None:
    """Start without the mod, build, restart with it: on_init must count what is there."""
    await _save(factorio_rcon)
    await asyncio.to_thread(factorio_server.restart, mods_enabled=False)
    client, sc = await _fresh_sc(factorio_server)
    reply = await sc(
        f"local s = {SURFACE}; for i = 0, 6 do "
        's.create_entity{name="burner-inserter", position={-60.5 + i, -36.5}, force="player"} end'
    )
    assert "Error" not in reply
    await _save(client)
    await asyncio.to_thread(factorio_server.restart, mods_enabled=True)
    client, sc = await _fresh_sc(factorio_server)
    expected = await sc(
        f'rcon.print({SURFACE}.count_entities_filtered{{name="burner-inserter", force="player"}})'
    )
    game = Game(ModClient(client))
    counts = await _counts(game)
    assert int(expected.strip()) >= 7
    assert counts.get("burner-inserter", 0) == int(expected.strip())
    assert (await game.recount("nauvis")).drift == 0
