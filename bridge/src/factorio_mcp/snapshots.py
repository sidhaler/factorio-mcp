"""Game-state snapshots (SQLite) and diffs between them."""

from __future__ import annotations

import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from factorio_mcp.game import Game
from factorio_mcp.private_files import ensure_private_file

TICKS_PER_MINUTE = 3600  # 60 ticks/s
MAX_LABEL_LEN = 80
MAX_PAYLOAD_BYTES = 5 * 1024 * 1024
Kind = Literal["manual", "auto"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('manual','auto')),
    created_at TEXT NOT NULL,
    game_tick INTEGER NOT NULL,
    payload_json TEXT NOT NULL
)
"""


class SnapshotNotFound(LookupError):
    """No snapshot with the requested id."""


class SnapshotPayload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tick: int
    entities: dict[str, dict[str, int]]
    researched: list[str]
    produced: dict[str, dict[str, float]]
    consumed: dict[str, dict[str, float]]


class SnapshotMeta(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: int
    label: str
    kind: Kind
    created_at: str
    game_tick: int


class TopProduced(BaseModel):
    model_config = ConfigDict(frozen=True)

    surface: str
    name: str
    amount: float
    per_min: float


class SnapshotDiff(BaseModel):
    model_config = ConfigDict(frozen=True)

    ticks_elapsed: int
    minutes_elapsed: float
    entities_added: dict[str, dict[str, int]]
    entities_removed: dict[str, dict[str, int]]
    research_completed: list[str]
    top_produced: list[TopProduced]


def _validate_label(label: str) -> str:
    label = label.strip()
    if not 1 <= len(label) <= MAX_LABEL_LEN or not label.isprintable():
        raise ValueError(f"label must be 1..{MAX_LABEL_LEN} printable characters")
    return label


class SnapshotStore:
    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Private (0600, no symlinks) before sqlite touches it.
        ensure_private_file(db_path)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute(_SCHEMA)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def add(self, label: str, payload: SnapshotPayload, kind: Kind) -> int:
        label = _validate_label(label)
        if kind not in ("manual", "auto"):
            raise ValueError("kind must be 'manual' or 'auto'")
        raw = payload.model_dump_json()
        if len(raw.encode()) > MAX_PAYLOAD_BYTES:
            raise ValueError("snapshot payload exceeds 5 MiB")
        created = datetime.now(UTC).isoformat()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO snapshots (label, kind, created_at, game_tick, payload_json) "
                "VALUES (?, ?, ?, ?, ?)",
                (label, kind, created, payload.tick, raw),
            )
            self._conn.commit()
            rowid = cur.lastrowid
        if rowid is None:  # pragma: no cover
            raise RuntimeError("insert returned no id")
        return rowid

    def list(self, limit: int = 50) -> list[SnapshotMeta]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, label, kind, created_at, game_tick FROM snapshots "
                "ORDER BY id DESC LIMIT ?",
                (max(0, limit),),
            ).fetchall()
        return [
            SnapshotMeta(id=r[0], label=r[1], kind=r[2], created_at=r[3], game_tick=r[4])
            for r in rows
        ]

    def get(self, snapshot_id: int) -> SnapshotPayload:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload_json FROM snapshots WHERE id = ?", (snapshot_id,)
            ).fetchone()
        if row is None:
            raise SnapshotNotFound(snapshot_id)
        return SnapshotPayload.model_validate_json(row[0])

    def prune(self, keep: int, kind: Kind) -> int:
        """Delete all but the newest ``keep`` snapshots of ``kind``; other kinds are untouched."""
        if kind not in ("manual", "auto"):
            raise ValueError("kind must be 'manual' or 'auto'")
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM snapshots WHERE kind = ? AND id NOT IN "
                "(SELECT id FROM snapshots WHERE kind = ? ORDER BY id DESC LIMIT ?)",
                (kind, kind, max(0, keep)),
            )
            self._conn.commit()
            return cur.rowcount


async def take_snapshot(game: Game) -> SnapshotPayload:
    status = await game.ping()
    entities = await game.entities()
    research = await game.research()
    produced: dict[str, dict[str, float]] = {}
    consumed: dict[str, dict[str, float]] = {}
    for surface in status.surfaces:
        produced[surface] = {}
        consumed[surface] = {}
        for kind in ("item", "fluid"):
            totals = await game.production_totals(surface, kind)
            prefix = "fluid:" if kind == "fluid" else ""
            for name, amount in totals.produced.items():
                produced[surface][prefix + name] = amount
            for name, amount in totals.consumed.items():
                consumed[surface][prefix + name] = amount
    return SnapshotPayload(
        tick=status.tick,
        entities=entities.counts,
        researched=research.researched,
        produced=produced,
        consumed=consumed,
    )


def _count_deltas(
    a: dict[str, dict[str, int]], b: dict[str, dict[str, int]]
) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, int]]]:
    added: dict[str, dict[str, int]] = {}
    removed: dict[str, dict[str, int]] = {}
    for surface in sorted(a.keys() | b.keys()):
        before = a.get(surface, {})
        after = b.get(surface, {})
        for name in sorted(before.keys() | after.keys()):
            delta = after.get(name, 0) - before.get(name, 0)
            if delta > 0:
                added.setdefault(surface, {})[name] = delta
            elif delta < 0:
                removed.setdefault(surface, {})[name] = -delta
    return added, removed


def diff(a: SnapshotPayload, b: SnapshotPayload, top: int = 30) -> SnapshotDiff:
    if b.tick < a.tick:
        raise ValueError("snapshot b is older than snapshot a")
    ticks = b.tick - a.tick
    minutes = ticks / TICKS_PER_MINUTE
    added, removed = _count_deltas(a.entities, b.entities)
    rows: list[TopProduced] = []
    for surface, totals in b.produced.items():
        before = a.produced.get(surface, {})
        for name, total in totals.items():
            amount = total - before.get(name, 0.0)
            if amount > 0:
                per_min = amount / minutes if minutes > 0 else 0.0
                rows.append(TopProduced(surface=surface, name=name, amount=amount, per_min=per_min))
    rows.sort(key=lambda r: (-r.amount, r.name, r.surface))
    return SnapshotDiff(
        ticks_elapsed=ticks,
        minutes_elapsed=minutes,
        entities_added=added,
        entities_removed=removed,
        research_completed=sorted(set(b.researched) - set(a.researched)),
        top_produced=rows[: max(0, top)],
    )
