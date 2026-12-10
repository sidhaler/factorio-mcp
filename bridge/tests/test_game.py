"""Tests for the Game facade, using a stub ModClient."""

from __future__ import annotations

from typing import Any, cast

import pytest

from factorio_mcp.game import Game
from factorio_mcp.protocol import ModClient


class StubMod:
    def __init__(self, response: Any) -> None:
        self.response = response
        self.calls: list[tuple[str, dict[str, Any] | None]] = []

    async def call(self, command: str, params: dict[str, Any] | None = None) -> Any:
        self.calls.append((command, params))
        return self.response


def game_with(response: Any) -> tuple[Game, StubMod]:
    stub = StubMod(response)
    return Game(cast(ModClient, stub)), stub


async def test_production_parses_entries() -> None:
    game, stub = game_with(
        {
            "surface": "nauvis",
            "kind": "item",
            "precision": "one_minute",
            "entries": [
                {"name": "iron-plate", "produced_per_min": 90.5, "consumed_per_min": 10, "x": 1}
            ],
        }
    )
    rates = await game.production(precision="one_minute", top=5, names=["iron-plate"])
    assert rates.entries[0].name == "iron-plate"
    assert rates.entries[0].produced_per_min == 90.5
    assert stub.calls == [
        (
            "mcp_production",
            {
                "surface": "nauvis",
                "kind": "item",
                "precision": "one_minute",
                "mode": "rate",
                "top": 5,
                "names": ["iron-plate"],
            },
        )
    ]


async def test_production_tolerates_empty_table_as_dict() -> None:
    game, _ = game_with(
        {"surface": "nauvis", "kind": "item", "precision": "ten_minutes", "entries": {}}
    )
    assert (await game.production()).entries == []


async def test_production_rejects_top_201_before_rcon() -> None:
    game, stub = game_with({})
    with pytest.raises(ValueError, match="top"):
        await game.production(top=201)
    with pytest.raises(ValueError, match="top"):
        await game.production(top=0)
    assert stub.calls == []


async def test_production_rejects_bad_names_before_rcon() -> None:
    game, stub = game_with({})
    with pytest.raises(ValueError, match="names"):
        await game.production(names=["a"] * 51)
    with pytest.raises(ValueError, match="names"):
        await game.production(names=[""])
    with pytest.raises(ValueError, match="names"):
        await game.production(names=["x" * 201])
    assert stub.calls == []


async def test_production_totals_accepts_empty_list_as_dict() -> None:
    game, stub = game_with(
        {"surface": "nauvis", "kind": "fluid", "produced": [], "consumed": {"water": 3}}
    )
    totals = await game.production_totals("nauvis", "fluid")
    assert totals.produced == {}
    assert totals.consumed == {"water": 3}
    assert stub.calls[0][1] == {"surface": "nauvis", "kind": "fluid", "mode": "totals"}


async def test_ping_returns_server_status() -> None:
    game, _ = game_with(
        {
            "protocol": 1,
            "mod_version": "0.1.0",
            "game_version": "2.1.25",
            "tick": 5,
            "ticks_played": 6,
            "players_online": [],
            "surfaces": ["nauvis"],
        }
    )
    status = await game.ping()
    assert status.game_version == "2.1.25" and status.surfaces == ["nauvis"]
    assert status.players_online == []


async def test_tech_page_size_101_rejected() -> None:
    game, stub = game_with({})
    with pytest.raises(ValueError, match="page_size"):
        await game.technologies(page_size=101)
    with pytest.raises(ValueError, match="page_size"):
        await game.technologies(page_size=0)
    with pytest.raises(ValueError, match="page"):
        await game.technologies(page=0)
    with pytest.raises(ValueError, match="names"):
        await game.technologies(names=["a"] * 51)
    with pytest.raises(ValueError, match="names"):
        await game.technologies(names=[""])
    assert stub.calls == []


async def test_technologies_parses_page_and_sends_params() -> None:
    game, stub = game_with(
        {
            "page": 1,
            "page_size": 50,
            "total": 2,
            "items": [
                {
                    "name": "automation",
                    "researched": False,
                    "enabled": True,
                    "level": 1,
                    "max_level": 1,
                    "prerequisites": {},
                    "unit": {
                        "ingredients": [{"name": "automation-science-pack", "amount": 1}],
                        "count": 10,
                        "seconds": 10.0,
                    },
                    "trigger": None,
                    "unlocks_recipes": ["assembling-machine-1"],
                },
                {
                    "name": "steel-processing",
                    "researched": False,
                    "enabled": True,
                    "level": 1,
                    "max_level": 4294967295,
                    "prerequisites": [],
                    "unit": None,
                    "trigger": {"type": "craft-item", "item": "iron-plate", "count": 50},
                    "unlocks_recipes": {},
                },
            ],
        }
    )
    page = await game.technologies(filter="all")
    assert stub.calls == [("mcp_tech", {"page": 1, "page_size": 50, "filter": "all"})]
    assert page.total == 2
    assert page.items[0].unit is not None and page.items[0].unit.count == 10
    assert page.items[0].prerequisites == []
    assert page.items[1].trigger == {"type": "craft-item", "item": "iron-plate", "count": 50}
    assert page.items[1].unlocks_recipes == []


async def test_research_parses_status() -> None:
    game, _ = game_with({"current": None, "queue": {}, "researched": [], "available": ["a"]})
    status = await game.research()
    assert status.current is None and status.queue == [] and status.available == ["a"]


async def test_entities_all_surfaces_tolerates_empty_tables() -> None:
    game, stub = game_with({"counts": {"nauvis": {"wooden-chest": 3}, "platform-1": []}})
    result = await game.entities()
    assert result.counts == {"nauvis": {"wooden-chest": 3}, "platform-1": {}}
    assert stub.calls == [("mcp_entities", {})]


async def test_entities_for_one_surface_sends_it() -> None:
    game, stub = game_with({"counts": []})
    result = await game.entities("nauvis")
    assert result.counts == {}
    assert stub.calls == [("mcp_entities", {"surface": "nauvis"})]


async def test_entities_rejects_bad_surface_before_rcon() -> None:
    game, stub = game_with({})
    with pytest.raises(ValueError, match="surface"):
        await game.entities("")
    with pytest.raises(ValueError, match="surface"):
        await game.recount("x" * 201)
    assert stub.calls == []


async def test_recount_parses_result() -> None:
    game, stub = game_with({"surface": "nauvis", "before_total": 10, "after_total": 12, "drift": 2})
    result = await game.recount("nauvis")
    assert (result.surface, result.before_total, result.after_total, result.drift) == (
        "nauvis",
        10,
        12,
        2,
    )
    assert stub.calls == [("mcp_recount", {"surface": "nauvis"})]


async def test_chat_sanitizes_then_calls_mod() -> None:
    game, stub = game_with({"sent": True})
    await game.chat("[gps=1,1]\nhi")
    assert stub.calls == [("mcp_chat", {"text": "(gps=1,1) hi"})]


async def test_chat_rejects_empty() -> None:
    game, stub = game_with({"sent": True})
    with pytest.raises(ValueError):
        await game.chat("​")
    assert stub.calls == []


async def test_production_rejects_bad_surface_before_rcon() -> None:
    game, stub = game_with({})
    with pytest.raises(ValueError, match="surface"):
        await game.production(surface="")
    with pytest.raises(ValueError, match="surface"):
        await game.production(surface="x" * 201)
    assert stub.calls == []
