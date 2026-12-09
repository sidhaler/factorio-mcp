from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path

import pytest

from factorio_mcp.cli import main
from factorio_mcp.tokens import TokenStore

TOKEN_RE = re.compile(r"fmcp_[A-Za-z0-9_-]{43}")


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "data" / "tokens.sqlite3"


def create(
    db: Path, capsys: pytest.CaptureFixture[str], *extra: str, name: str = "laptop"
) -> tuple[int, str, str]:
    code = main(["token", "create", "--db", str(db), "--name", name, *extra])
    out, err = capsys.readouterr()
    return code, out, err


def test_create_prints_only_token_on_stdout(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = create(db, capsys, "--scopes", "read,chat", "--expires", "30d")
    assert code == 0
    lines = out.splitlines()
    assert len(lines) == 1
    token = lines[0]
    assert TOKEN_RE.fullmatch(token)
    assert token not in err
    assert "laptop" in err
    assert "factorio:chat" in err and "factorio:read" in err
    info = TokenStore(db).verify(token)
    assert info is not None
    assert info.scopes == frozenset({"factorio:read", "factorio:chat"})
    assert info.expires_at is not None


def test_create_without_expiry(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = create(db, capsys, "--scopes", "read")
    assert code == 0
    info = TokenStore(db).verify(out.strip())
    assert info is not None
    assert info.expires_at is None
    assert "never" in err


def test_full_scope_names_accepted(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = create(db, capsys, "--scopes", "factorio:read")
    assert code == 0
    info = TokenStore(db).verify(out.strip())
    assert info is not None
    assert info.scopes == frozenset({"factorio:read"})


@pytest.mark.parametrize("scopes", ["admin", "read,admin", "", ",", "read,,chat", "READ", "*"])
def test_unknown_or_empty_scope_exit_2_no_db_write(
    db: Path, capsys: pytest.CaptureFixture[str], scopes: str
) -> None:
    code, out, _ = create(db, capsys, "--scopes", scopes)
    assert code == 2
    assert out == ""
    assert not db.exists()


@pytest.mark.parametrize(
    "expires",
    ["30", "30x", "0d", "0m", "366d", "8761h", "-1d", "1.5d", "٣d", " 3d", "9" * 50 + "d"],
)
def test_bad_expires_exit_2(db: Path, capsys: pytest.CaptureFixture[str], expires: str) -> None:
    code, out, _ = create(db, capsys, "--scopes", "read", f"--expires={expires}")
    assert code == 2
    assert out == ""
    assert not db.exists()


@pytest.mark.parametrize("expires", ["365d", "8760h", "1m", "12h"])
def test_good_expires(db: Path, capsys: pytest.CaptureFixture[str], expires: str) -> None:
    code, out, _ = create(db, capsys, "--scopes", "read", "--expires", expires)
    assert code == 0
    assert TOKEN_RE.fullmatch(out.strip())


@pytest.mark.parametrize("name", ["", "   ", "x" * 65, "bad\x1b[31mname"])
def test_bad_name_exit_2(db: Path, capsys: pytest.CaptureFixture[str], name: str) -> None:
    code, out, _ = create(db, capsys, "--scopes", "read", name=name)
    assert code == 2
    assert out == ""
    assert not db.exists()


def test_cli_list_has_no_secrets(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _, tok_a, _ = create(db, capsys, "--scopes", "read", name="alpha")
    _, tok_b, _ = create(db, capsys, "--scopes", "chat", "--expires", "1d", name="beta")
    tokens = [tok_a.strip(), tok_b.strip()]
    assert main(["token", "list", "--db", str(db)]) == 0
    out, err = capsys.readouterr()
    combined = out + err
    assert "alpha" in out and "beta" in out
    for token in tokens:
        assert token not in combined
        assert token.removeprefix("fmcp_") not in combined
        assert hashlib.sha256(token.encode()).hexdigest() not in combined
        assert hashlib.sha256(token.encode()).hexdigest()[:12] not in combined
    assert "fmcp_" not in combined
    ids = [i.id for i in TokenStore(db).list()]
    for token_id in ids:
        assert token_id in out


def test_list_shows_status(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    create(db, capsys, "--scopes", "read", name="alpha")
    token_id = TokenStore(db).list()[0].id
    assert main(["token", "revoke", "--db", str(db), token_id]) == 0
    capsys.readouterr()
    assert main(["token", "list", "--db", str(db)]) == 0
    out, _ = capsys.readouterr()
    assert "revoked" in out


def test_revoke_exit_codes(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _, tok, _ = create(db, capsys, "--scopes", "read")
    create(db, capsys, "--scopes", "read", name="second")
    token_id = TokenStore(db).list()[0].id
    assert main(["token", "revoke", "--db", str(db), token_id]) == 0
    assert TokenStore(db).verify(tok.strip()) is None
    # Already revoked / unknown id: nothing changed -> 1.
    assert main(["token", "revoke", "--db", str(db), token_id]) == 1
    assert main(["token", "revoke", "--db", str(db), "0123456789ab"]) == 1
    # Malformed id -> usage error.
    assert main(["token", "revoke", "--db", str(db), "nope"]) == 2
    assert main(["token", "revoke", "--db", str(db), "all"]) == 0
    assert all(i.revoked_at is not None for i in TokenStore(db).list())
    # "all" with nothing left to revoke is still a success.
    assert main(["token", "revoke", "--db", str(db), "all"]) == 0


@pytest.mark.parametrize(
    "argv",
    [[], ["token"], ["token", "create"], ["bogus"], ["token", "create", "--name", "x"]],
)
def test_usage_errors_exit_2(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert main(argv) == 2
    out, _ = capsys.readouterr()
    assert out == ""


def test_malformed_revoke_id_does_not_create_db(
    db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["token", "revoke", "--db", str(db), "../../etc"]) == 2
    assert not db.exists()


def test_help_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--help"]) == 0
    assert "token" in capsys.readouterr().out


def test_db_files_private_and_umask_restored(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    old = os.umask(0o022)
    try:
        assert create(db, capsys, "--scopes", "read")[0] == 0
        assert os.umask(0o022) == 0o022  # main restored the caller's umask
    finally:
        os.umask(old)
    files = list(db.parent.glob(db.name + "*"))
    assert files
    for path in files:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600, path.name
    assert stat.S_IMODE(db.parent.stat().st_mode) == 0o700


def test_default_db_from_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FMCP_DATA_DIR", str(tmp_path / "datadir"))
    assert main(["token", "list"]) == 0
    assert (tmp_path / "datadir" / "tokens.sqlite3").exists()


def test_invalid_settings_exit_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FMCP_RCON_PORT", "nope")
    assert main(["token", "list"]) == 2


def test_unusable_db_exit_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "real"
    target.touch()
    link = tmp_path / "tokens.sqlite3"
    link.symlink_to(target)
    assert main(["token", "list", "--db", str(link)]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err
