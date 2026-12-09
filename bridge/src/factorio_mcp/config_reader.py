"""Allowlisted reader for Factorio server configuration files.

Only the keys listed below ever leave this module. Secrets (passwords, tokens,
usernames) are never copied; the game password is reduced to a boolean.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

MAX_CONFIG_BYTES = 1024 * 1024

SERVER_KEYS = frozenset(
    {
        "name",
        "description",
        "tags",
        "max_players",
        "visibility",
        "require_user_verification",
        "max_upload_in_kilobytes_per_second",
        "minimum_latency_in_ticks",
        "ignore_player_limit_for_returning_players",
        "allow_commands",
        "autosave_interval",
        "autosave_slots",
        "afk_autokick_interval",
        "auto_pause",
        "only_admins_can_pause_the_game",
        "autosave_only_on_server",
        "non_blocking_saving",
    }
)
MAP_SETTINGS_KEYS = frozenset(
    {
        "difficulty_settings",
        "pollution",
        "enemy_evolution",
        "enemy_expansion",
        "unit_group",
        "path_finder",
        "max_failed_behavior_count",
    }
)
MAP_GEN_KEYS = frozenset(
    {
        "width",
        "height",
        "starting_area",
        "peaceful_mode",
        "no_enemies_mode",
        "autoplace_controls",
        "cliff_settings",
        "seed",
    }
)


class ModEntry(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    enabled: bool


class ServerConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    server: dict[str, Any] | None
    map_settings: dict[str, Any] | None
    map_gen: dict[str, Any] | None
    mods: list[ModEntry] | None
    errors: list[str]


def _load_object(path: Path, name: str, errors: list[str]) -> dict[str, Any] | None:
    """Read one JSON object from a regular, non-symlink file of bounded size.

    Errors name the file only; file contents and exception text are never reported.
    """
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        errors.append(f"{name}: unreadable")
        return None
    if not stat.S_ISREG(st.st_mode):
        errors.append(f"{name}: not a regular file")
        return None
    if st.st_size > MAX_CONFIG_BYTES:
        errors.append(f"{name}: too large")
        return None

    try:
        # O_NONBLOCK: a FIFO swapped in after the lstat must not block the open; the fstat
        # below then rejects it. Reads from a regular file are unaffected by the flag.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        errors.append(f"{name}: unreadable")
        return None
    try:
        with os.fdopen(fd, "rb") as handle:
            fst = os.fstat(handle.fileno())
            if not stat.S_ISREG(fst.st_mode):
                errors.append(f"{name}: not a regular file")
                return None
            if fst.st_size > MAX_CONFIG_BYTES:
                errors.append(f"{name}: too large")
                return None
            raw = handle.read(MAX_CONFIG_BYTES + 1)
    except OSError:
        errors.append(f"{name}: unreadable")
        return None
    if len(raw) > MAX_CONFIG_BYTES:
        errors.append(f"{name}: too large")
        return None

    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        errors.append(f"{name}: invalid JSON")
        return None
    if not isinstance(data, dict):
        errors.append(f"{name}: invalid JSON")
        return None
    return data


def _allowlist(data: dict[str, Any], keys: frozenset[str]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if k in keys}


def _parse_mods(data: dict[str, Any], errors: list[str]) -> list[ModEntry] | None:
    raw_mods = data.get("mods")
    if not isinstance(raw_mods, list):
        errors.append("mod-list.json: invalid mods array")
        return None
    mods: list[ModEntry] = []
    for entry in raw_mods:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        enabled = entry.get("enabled")
        if isinstance(name, str) and isinstance(enabled, bool):
            mods.append(ModEntry(name=name, enabled=enabled))
    return mods


def read_config(config_dir: Path, mods_dir: Path | None = None) -> ServerConfig:
    """Read the allowlisted view of a Factorio server's configuration.

    A missing file yields a ``None`` section without an error. A present but
    unusable file yields a ``None`` section plus a name-only entry in ``errors``.
    """
    errors: list[str] = []

    server: dict[str, Any] | None = None
    raw_server = _load_object(config_dir / "server-settings.json", "server-settings.json", errors)
    if raw_server is not None:
        server = _allowlist(raw_server, SERVER_KEYS)
        password = raw_server.get("game_password")
        server["has_game_password"] = isinstance(password, str) and password != ""

    map_settings: dict[str, Any] | None = None
    raw_map = _load_object(config_dir / "map-settings.json", "map-settings.json", errors)
    if raw_map is not None:
        map_settings = _allowlist(raw_map, MAP_SETTINGS_KEYS)

    map_gen: dict[str, Any] | None = None
    raw_gen = _load_object(config_dir / "map-gen-settings.json", "map-gen-settings.json", errors)
    if raw_gen is not None:
        map_gen = _allowlist(raw_gen, MAP_GEN_KEYS)

    mods: list[ModEntry] | None = None
    if mods_dir is not None:
        raw_mods = _load_object(mods_dir / "mod-list.json", "mod-list.json", errors)
        if raw_mods is not None:
            mods = _parse_mods(raw_mods, errors)

    return ServerConfig(
        server=server,
        map_settings=map_settings,
        map_gen=map_gen,
        mods=mods,
        errors=errors,
    )
