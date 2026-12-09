"""``factorio-mcp serve``: wiring and uvicorn hardening options."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from factorio_mcp import cli


def test_serve_help_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["serve", "--help"]) == 0
    assert "serve" in capsys.readouterr().out


def test_serve_runs_uvicorn_with_hardened_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FMCP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FMCP_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("FMCP_RCON_PASSWORD_FILE", str(tmp_path / "rconpw"))
    monkeypatch.setenv("FMCP_LISTEN_HOST", "127.0.0.1")
    monkeypatch.setenv("FMCP_LISTEN_PORT", "8123")
    seen: dict[str, Any] = {}

    def fake_run(app: Any, **kwargs: Any) -> None:
        seen["app"] = app
        seen["kwargs"] = kwargs
        seen["umask"] = os.umask(0o077)  # read current value, set it back
        os.umask(seen["umask"])

    monkeypatch.setattr("uvicorn.run", fake_run)
    assert cli.main(["serve"]) == 0
    assert seen["kwargs"] == {
        "host": "127.0.0.1",
        "port": 8123,
        "proxy_headers": False,
        "server_header": False,
        "log_level": "info",
        "access_log": False,
        "limit_concurrency": 64,
        "timeout_keep_alive": 5,
    }
    assert callable(seen["app"])
    assert seen["umask"] == 0o077
    assert (tmp_path / "data" / "snapshots.sqlite3").exists()
    assert (tmp_path / "data" / "tokens.sqlite3").exists()
    assert (tmp_path / "data" / "snapshots.sqlite3").stat().st_mode & 0o077 == 0


def test_serve_invalid_settings_exit_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FMCP_LISTEN_PORT", "nope")
    assert cli.main(["serve"]) == 2
    assert "FMCP_LISTEN_PORT" in capsys.readouterr().err
