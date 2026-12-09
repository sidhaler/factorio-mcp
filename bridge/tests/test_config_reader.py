from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

import pytest

from factorio_mcp import config_reader
from factorio_mcp.config_reader import MAX_CONFIG_BYTES, read_config

SECRET_MARKERS = [
    "SECRET_GAME_PW_7f3a",
    "SECRET_TOKEN_91bc",
    "SECRET_USERNAME_2d4e",
    "SECRET_PASSWORD_c0ff",
    "SECRET_RCON_55aa",
]


def write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


def make_server_settings() -> dict[str, Any]:
    return {
        "name": "Test server",
        "description": "a public description",
        "tags": ["vanilla", "fun"],
        "max_players": 8,
        "visibility": {"public": False, "lan": True},
        "game_password": SECRET_MARKERS[0],
        "token": SECRET_MARKERS[1],
        "username": SECRET_MARKERS[2],
        "password": SECRET_MARKERS[3],
        "rcon_password": SECRET_MARKERS[4],
        "autosave_interval": 5,
        "allow_commands": "admins-only",
    }


def make_config_dir(tmp_path: Path) -> Path:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    write_json(config_dir / "server-settings.json", make_server_settings())
    write_json(
        config_dir / "map-settings.json",
        {"pollution": {"enabled": True}, "enemy_evolution": {"enabled": False}, "secret": "x"},
    )
    write_json(
        config_dir / "map-gen-settings.json",
        {"width": 512, "height": 512, "seed": 42, "api_token": SECRET_MARKERS[1]},
    )
    return config_dir


def test_secrets_never_returned(tmp_path: Path) -> None:
    config_dir = make_config_dir(tmp_path)
    mods_dir = tmp_path / "mods"
    mods_dir.mkdir()
    write_json(mods_dir / "mod-list.json", {"mods": [{"name": "base", "enabled": True}]})

    cfg = read_config(config_dir, mods_dir)

    dumped = cfg.model_dump_json()
    for marker in SECRET_MARKERS:
        assert marker not in dumped
    assert cfg.server is not None
    assert cfg.server["has_game_password"] is True
    assert cfg.errors == []


def test_has_game_password_false_when_empty_or_missing(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    write_json(config_dir / "server-settings.json", {"name": "x", "game_password": ""})

    cfg = read_config(config_dir)

    assert cfg.server is not None
    assert cfg.server["has_game_password"] is False
    assert "game_password" not in cfg.server


def test_unknown_keys_dropped(tmp_path: Path) -> None:
    config_dir = make_config_dir(tmp_path)

    cfg = read_config(config_dir)

    assert cfg.server is not None
    assert cfg.server["name"] == "Test server"
    assert cfg.server["description"] == "a public description"
    assert cfg.server["tags"] == ["vanilla", "fun"]
    assert "rcon_password" not in cfg.server
    assert "token" not in cfg.server
    assert cfg.map_settings is not None
    assert set(cfg.map_settings) == {"pollution", "enemy_evolution"}
    assert cfg.map_gen is not None
    assert set(cfg.map_gen) == {"width", "height", "seed"}


def test_missing_files_give_none_sections(tmp_path: Path) -> None:
    config_dir = tmp_path / "empty"
    config_dir.mkdir()

    cfg = read_config(config_dir)

    assert cfg.server is None
    assert cfg.map_settings is None
    assert cfg.map_gen is None
    assert cfg.mods is None
    assert cfg.errors == []


def test_mods_parsed_and_malformed_entries_skipped(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    mods_dir = tmp_path / "mods"
    mods_dir.mkdir()
    write_json(
        mods_dir / "mod-list.json",
        {
            "mods": [
                {"name": "base", "enabled": True},
                {"name": "mcp-advisor", "enabled": False},
                {"name": 5, "enabled": True},
                {"name": "no-flag"},
                "junk",
            ]
        },
    )

    cfg = read_config(config_dir, mods_dir)

    assert cfg.mods is not None
    assert [(m.name, m.enabled) for m in cfg.mods] == [("base", True), ("mcp-advisor", False)]


def test_mods_none_when_mods_dir_not_given(tmp_path: Path) -> None:
    config_dir = make_config_dir(tmp_path)

    cfg = read_config(config_dir, None)

    assert cfg.mods is None


def test_symlink_rejected(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    target = tmp_path / "elsewhere.json"
    write_json(target, make_server_settings())
    os.symlink(target, config_dir / "server-settings.json")

    cfg = read_config(config_dir)

    assert cfg.server is None
    assert cfg.errors == ["server-settings.json: not a regular file"]
    assert SECRET_MARKERS[0] not in cfg.model_dump_json()


def test_directory_in_place_of_file_rejected(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    (config_dir / "map-settings.json").mkdir(parents=True)

    cfg = read_config(config_dir)

    assert cfg.map_settings is None
    assert cfg.errors == ["map-settings.json: not a regular file"]


def test_oversized_file_rejected(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    big = '{"name": "' + "a" * (MAX_CONFIG_BYTES + 10) + '"}'
    (config_dir / "server-settings.json").write_text(big, encoding="utf-8")

    cfg = read_config(config_dir)

    assert cfg.server is None
    assert cfg.errors == ["server-settings.json: too large"]


def test_invalid_json_reported_without_content(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "server-settings.json").write_text(
        '{"game_password": "SECRET_GAME_PW_7f3a", oops', encoding="utf-8"
    )

    cfg = read_config(config_dir)

    assert cfg.server is None
    assert cfg.errors == ["server-settings.json: invalid JSON"]
    assert SECRET_MARKERS[0] not in cfg.model_dump_json()
    assert all(SECRET_MARKERS[0] not in e for e in cfg.errors)


def test_non_object_json_rejected(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    write_json(config_dir / "map-gen-settings.json", [1, 2, 3])

    cfg = read_config(config_dir)

    assert cfg.map_gen is None
    assert cfg.errors == ["map-gen-settings.json: invalid JSON"]


def test_deeply_nested_json_reported_as_invalid(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "server-settings.json").write_text("[" * 100000, encoding="utf-8")

    cfg = read_config(config_dir)

    assert cfg.server is None
    assert cfg.errors == ["server-settings.json: invalid JSON"]


def test_fifo_swapped_in_after_lstat_does_not_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A FIFO swapped in between lstat and open must not hang the reader (O_NONBLOCK)."""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    regular = tmp_path / "regular.json"
    write_json(regular, make_server_settings())
    os.mkfifo(config_dir / "server-settings.json")
    real_lstat = os.lstat

    def lstat_sees_regular_file(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if Path(path).name == "server-settings.json":
            return real_lstat(regular)
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(config_reader.os, "lstat", lstat_sees_regular_file)
    result: list[Any] = []
    worker = threading.Thread(target=lambda: result.append(read_config(config_dir)), daemon=True)
    worker.start()
    worker.join(5)
    assert not worker.is_alive(), "read_config blocked on a FIFO"
    (cfg,) = result
    assert cfg.server is None
    assert cfg.errors == ["server-settings.json: not a regular file"]


def test_open_uses_nofollow_and_nonblock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    write_json(config_dir / "server-settings.json", make_server_settings())
    flags: list[int] = []
    real_open = os.open

    def spy(path: Any, flag: int, *args: Any, **kwargs: Any) -> int:
        flags.append(flag)
        return real_open(path, flag, *args, **kwargs)

    monkeypatch.setattr(config_reader.os, "open", spy)
    cfg = read_config(config_dir)
    assert cfg.server is not None
    assert flags
    for flag in flags:
        assert flag & os.O_NOFOLLOW
        assert flag & os.O_NONBLOCK
