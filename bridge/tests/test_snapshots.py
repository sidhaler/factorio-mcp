from __future__ import annotations

import os
import sqlite3
import stat
from pathlib import Path
from typing import Any, cast

import pytest

from factorio_mcp.game import (
    EntityCounts,
    Game,
    ProductionTotals,
    ResearchStatus,
    ServerStatus,
)
from factorio_mcp.snapshots import (
    SnapshotNotFound,
    SnapshotPayload,
    SnapshotStore,
    diff,
    take_snapshot,
)


def payload(
    tick: int = 0,
    entities: dict[str, dict[str, int]] | None = None,
    researched: list[str] | None = None,
    produced: dict[str, dict[str, float]] | None = None,
) -> SnapshotPayload:
    return SnapshotPayload(
        tick=tick,
        entities=entities or {},
        researched=researched or [],
        produced=produced or {},
        consumed={},
    )


def test_diff_entities_added_and_removed() -> None:
    a = payload(entities={"nauvis": {"belt": 10, "inserter": 5, "pole": 3}, "gone": {"x": 1}})
    b = payload(
        tick=60,
        entities={"nauvis": {"belt": 15, "inserter": 2, "pole": 3}, "new": {"y": 4}},
    )
    d = diff(a, b)
    assert d.entities_added == {"nauvis": {"belt": 5}, "new": {"y": 4}}
    assert d.entities_removed == {"nauvis": {"inserter": 3}, "gone": {"x": 1}}


def test_diff_research_completed_is_set_difference() -> None:
    a = payload(researched=["a", "b"])
    b = payload(tick=1, researched=["c", "b", "a", "d"])
    assert diff(a, b).research_completed == ["c", "d"]


def test_diff_production_rates_use_elapsed_minutes() -> None:
    a = payload(produced={"nauvis": {"iron": 100.0, "copper": 50.0, "same": 5.0}})
    b = payload(
        tick=7200,
        produced={"nauvis": {"iron": 700.0, "copper": 650.0, "same": 5.0, "new": 10.0}},
    )
    d = diff(a, b)
    assert d.ticks_elapsed == 7200
    assert d.minutes_elapsed == 2.0
    assert [(t.name, t.amount, t.per_min) for t in d.top_produced] == [
        ("copper", 600.0, 300.0),
        ("iron", 600.0, 300.0),
        ("new", 10.0, 5.0),
    ]
    assert len(diff(a, b, top=1).top_produced) == 1


def test_diff_zero_elapsed_gives_zero_rate() -> None:
    a = payload(produced={"s": {"i": 1.0}})
    b = payload(produced={"s": {"i": 5.0}})
    assert diff(a, b).top_produced[0].per_min == 0.0


def test_diff_rejects_b_older_than_a() -> None:
    with pytest.raises(ValueError):
        diff(payload(tick=10), payload(tick=5))


def test_store_roundtrip_and_prune_keeps_newest_200(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path / "sub" / "snap.db")
    p = payload(tick=7, entities={"s": {"e": 1}}, researched=["r"])
    first = store.add("one", p, "auto")
    assert store.get(first) == p
    for i in range(204):
        store.add(f"n{i}", payload(tick=i), "auto")
    assert store.prune(keep=200, kind="auto") == 5
    metas = store.list(limit=500)
    assert len(metas) == 200
    assert metas[0].id > metas[-1].id
    assert metas[-1].kind == "auto"
    with pytest.raises(SnapshotNotFound):
        store.get(first)
    mode = stat.S_IMODE(os.stat(tmp_path / "sub" / "snap.db").st_mode)
    assert mode == 0o600


def test_label_length_limited_to_80(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path / "s.db")
    store.add("x" * 80, payload(), "manual")
    for bad in ("x" * 81, "", "   ", "bad\nlabel"):
        with pytest.raises(ValueError):
            store.add(bad, payload(), "manual")


def test_payload_size_cap(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path / "s.db")
    big = payload(entities={"s": {f"e{i}": i for i in range(400_000)}})
    with pytest.raises(ValueError):
        store.add("big", big, "manual")


def test_get_unknown_id_raises_snapshot_not_found(tmp_path: Path) -> None:
    with pytest.raises(SnapshotNotFound) as info:
        SnapshotStore(tmp_path / "s.db").get(99)
    assert isinstance(info.value, LookupError)
    assert not isinstance(info.value, KeyError)


class FakeGame:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def ping(self) -> ServerStatus:
        self.calls.append("ping")
        return ServerStatus(
            protocol=1,
            mod_version="0",
            game_version="2",
            tick=1234,
            ticks_played=1234,
            players_online=[],
            surfaces=["nauvis", "vulcanus"],
        )

    async def entities(self, surface: str | None = None) -> EntityCounts:
        self.calls.append("entities")
        return EntityCounts(counts={"nauvis": {"belt": 2}})

    async def research(self) -> ResearchStatus:
        self.calls.append("research")
        return ResearchStatus(queue=[], researched=["automation"], available=[])

    async def production_totals(self, surface: str, kind: str) -> ProductionTotals:
        self.calls.append(f"prod:{surface}:{kind}")
        name = "water" if kind == "fluid" else "iron"
        return ProductionTotals(
            surface=surface, kind=cast(Any, kind), produced={name: 3.0}, consumed={name: 1.0}
        )


async def test_take_snapshot_collects_everything() -> None:
    game = FakeGame()
    snap = await take_snapshot(cast(Game, game))
    assert game.calls[0] == "ping"
    assert snap.tick == 1234
    assert snap.entities == {"nauvis": {"belt": 2}}
    assert snap.researched == ["automation"]
    assert snap.produced["vulcanus"] == {"iron": 3.0, "fluid:water": 3.0}
    assert snap.consumed["nauvis"] == {"iron": 1.0, "fluid:water": 1.0}


def test_prune_is_per_kind(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path / "s.db")
    manual = [store.add(f"m{i}", payload(tick=i), "manual") for i in range(6)]
    auto = [store.add(f"a{i}", payload(tick=i), "auto") for i in range(6)]
    assert store.prune(keep=2, kind="auto") == 4
    kinds = {m.id: m.kind for m in store.list(limit=100)}
    assert [i for i in manual if i in kinds] == manual  # manual untouched
    assert [i for i in auto if i in kinds] == auto[-2:]
    assert store.prune(keep=3, kind="manual") == 3
    kinds = {m.id: m.kind for m in store.list(limit=100)}
    assert [i for i in manual if i in kinds] == manual[-3:]
    assert [i for i in auto if i in kinds] == auto[-2:]
    with pytest.raises(ValueError):
        store.prune(keep=1, kind="other")  # type: ignore[arg-type]


def test_symlinked_db_path_refused(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.db"
    target.touch()
    link = tmp_path / "snapshots.sqlite3"
    link.symlink_to(target)
    with pytest.raises(OSError):
        SnapshotStore(link)


def test_existing_db_is_tightened_to_0600(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    db.touch()
    db.chmod(0o644)
    SnapshotStore(db).close()
    assert stat.S_IMODE(db.stat().st_mode) == 0o600


def test_close_releases_the_connection(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path / "s.db")
    store.close()
    with pytest.raises(sqlite3.ProgrammingError):
        store.get(1)
