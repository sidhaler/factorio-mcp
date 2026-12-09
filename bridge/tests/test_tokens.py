from __future__ import annotations

import base64
import hashlib
import os
import sqlite3
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastmcp.server.auth import AccessToken, TokenVerificationError

from factorio_mcp.tokens import SCOPES, DbTokenVerifier, TokenStore

T0 = datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC)


class FakeClock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, delta: timedelta) -> None:
        self.now += delta


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "tokens.sqlite3"


@pytest.fixture
def store(db_path: Path, clock: FakeClock) -> TokenStore:
    return TokenStore(db_path, clock=clock)


def _raw_db_bytes(db_path: Path) -> bytes:
    return b"".join(p.read_bytes() for p in db_path.parent.glob(db_path.name + "*"))


def _row_count(db_path: Path) -> int:
    conn = sqlite3.connect(db_path)
    try:
        (count,) = conn.execute("SELECT COUNT(*) FROM tokens").fetchone()
    finally:
        conn.close()
    return int(count)


def test_scopes_constant() -> None:
    assert frozenset({"factorio:read", "factorio:chat"}) == SCOPES


def test_token_format_and_entropy(store: TokenStore) -> None:
    tokens = [store.create(f"t{i}", {"factorio:read"}, None)[0] for i in range(100)]
    assert len(set(tokens)) == 100
    for token in tokens:
        assert token.startswith("fmcp_")
        assert len(token) == 48
        body = token.removeprefix("fmcp_")
        assert len(base64.urlsafe_b64decode(body + "=")) == 32


def test_create_returns_info(store: TokenStore) -> None:
    token, info = store.create("  laptop  ", {"factorio:read", "factorio:chat"}, timedelta(days=30))
    assert len(info.id) == 12
    int(info.id, 16)
    assert info.name == "laptop"
    assert info.scopes == frozenset({"factorio:read", "factorio:chat"})
    assert info.created_at == T0
    assert info.expires_at == T0 + timedelta(days=30)
    assert info.revoked_at is None
    assert info.last_used_at is None
    verified = store.verify(token)
    assert verified is not None
    assert verified.id == info.id


def test_plaintext_never_stored(store: TokenStore, db_path: Path) -> None:
    token, _ = store.create("t", {"factorio:read"}, None)
    raw = _raw_db_bytes(db_path)
    assert token.encode() not in raw
    assert token.removeprefix("fmcp_").encode() not in raw
    # Only the SHA-256 digest is persisted.
    assert hashlib.sha256(token.encode()).hexdigest().encode() in raw


def test_revoked_and_expired_rejected(store: TokenStore, clock: FakeClock) -> None:
    revoked, info = store.create("r", {"factorio:read"}, None)
    expiring, _ = store.create("e", {"factorio:read"}, timedelta(hours=1))
    assert store.verify(revoked) is not None
    assert store.revoke(info.id) == 1
    assert store.verify(revoked) is None
    assert store.verify(expiring) is not None
    clock.advance(timedelta(hours=2))
    assert store.verify(expiring) is None


def test_expiry_boundary(store: TokenStore, clock: FakeClock) -> None:
    token, _ = store.create("e", {"factorio:read"}, timedelta(hours=1))
    clock.now = T0 + timedelta(hours=1) - timedelta(microseconds=1)
    assert store.verify(token) is not None
    clock.now = T0 + timedelta(hours=1)
    assert store.verify(token) is None


def test_revoke_semantics(store: TokenStore) -> None:
    a, info_a = store.create("a", {"factorio:read"}, None)
    b, _ = store.create("b", {"factorio:chat"}, None)
    c, _ = store.create("c", {"factorio:chat"}, None)
    assert store.revoke("0123456789ab") == 0
    assert store.revoke(info_a.id) == 1
    assert store.revoke(info_a.id) == 0
    assert store.revoke("all") == 2
    assert store.revoke("all") == 0
    for token in (a, b, c):
        assert store.verify(token) is None
    # Rows are kept for the audit trail.
    assert len(store.list()) == 3
    assert all(t.revoked_at is not None for t in store.list())


@pytest.mark.parametrize("bad_id", ["", "ALL", "0123456789AB", "0123456789a", "x' OR '1'='1"])
def test_revoke_rejects_malformed_id(store: TokenStore, bad_id: str) -> None:
    with pytest.raises(ValueError):
        store.revoke(bad_id)


class ExplodingConnection:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"database touched via {name}")


@pytest.mark.parametrize(
    "token",
    [
        "",
        "fmcp_",
        "fmcp_" + "A" * 42,
        "fmcp_" + "A" * 44,
        "FMCP_" + "A" * 43,
        "fmcp_" + "A" * 42 + "=",
        "fmcp_" + "A" * 42 + "\n",
        "fmcp_" + "A" * 42 + "é",
        "Bearer fmcp_" + "A" * 43,
        "fmcp_" + "A" * 43 + "\n",
        "x" * 100_000,
    ],
)
def test_malformed_token_rejected_without_db_hit(
    store: TokenStore, monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    monkeypatch.setattr(store, "_conn", ExplodingConnection())
    assert store.verify(token) is None


def test_wellformed_unknown_token_rejected(store: TokenStore) -> None:
    store.create("a", {"factorio:read"}, None)
    assert store.verify("fmcp_" + "A" * 43) is None


@pytest.mark.parametrize(
    "scopes",
    [
        {"factorio:admin"},
        {"factorio:read", "factorio:write"},
        {"read"},
        {"FACTORIO:READ"},
        set(),
    ],
)
def test_unknown_scope_rejected_on_create(
    store: TokenStore, db_path: Path, scopes: set[str]
) -> None:
    with pytest.raises(ValueError):
        store.create("t", scopes, None)
    assert _row_count(db_path) == 0


@pytest.mark.parametrize("name", ["", "   ", "x" * 65, "evil\x1b[2J", "tab\there", "rtl‮"])
def test_invalid_name_rejected(store: TokenStore, db_path: Path, name: str) -> None:
    with pytest.raises(ValueError):
        store.create(name, {"factorio:read"}, None)
    assert _row_count(db_path) == 0


@pytest.mark.parametrize(
    "expires_in", [timedelta(0), timedelta(seconds=-1), timedelta(days=365, seconds=1)]
)
def test_invalid_expiry_rejected(store: TokenStore, expires_in: timedelta) -> None:
    with pytest.raises(ValueError):
        store.create("t", {"factorio:read"}, expires_in)


def test_naive_clock_rejected(db_path: Path) -> None:
    store = TokenStore(db_path, clock=lambda: datetime(2026, 1, 1))
    with pytest.raises(ValueError):
        store.create("t", {"factorio:read"}, None)


def test_db_file_mode_0600(db_path: Path) -> None:
    old = os.umask(0o022)
    try:
        store = TokenStore(db_path)
        store.create("t", {"factorio:read"}, None)
    finally:
        os.umask(old)
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(db_path.parent.stat().st_mode) == 0o700
    for sidecar in db_path.parent.glob(db_path.name + "-*"):
        assert stat.S_IMODE(sidecar.stat().st_mode) == 0o600, sidecar.name


def test_existing_permissive_db_is_tightened(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True)
    db_path.touch()
    db_path.chmod(0o644)
    TokenStore(db_path)
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600


def test_symlinked_db_path_refused(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.sqlite3"
    target.touch()
    link = tmp_path / "tokens.sqlite3"
    link.symlink_to(target)
    with pytest.raises(OSError):
        TokenStore(link)


def test_list_returns_metadata(store: TokenStore) -> None:
    store.create("a", {"factorio:read"}, None)
    store.create("b", {"factorio:chat"}, timedelta(days=1))
    infos = store.list()
    assert [i.name for i in infos] == ["a", "b"]
    assert not hasattr(infos[0], "token_sha256")


def test_last_used_at_throttled(store: TokenStore, clock: FakeClock) -> None:
    token, _ = store.create("t", {"factorio:read"}, None)
    assert store.verify(token) is not None
    assert store.list()[0].last_used_at == T0
    clock.advance(timedelta(seconds=30))
    assert store.verify(token) is not None
    assert store.list()[0].last_used_at == T0
    clock.advance(timedelta(seconds=31))
    assert store.verify(token) is not None
    assert store.list()[0].last_used_at == T0 + timedelta(seconds=61)


def test_last_used_update_failure_does_not_fail_verify(store: TokenStore, db_path: Path) -> None:
    token, _ = store.create("t", {"factorio:read"}, None)
    store._conn.execute("PRAGMA query_only = ON")
    assert store.verify(token) is not None


async def test_verifier_returns_access_token(store: TokenStore) -> None:
    token, info = store.create("t", {"factorio:read", "factorio:chat"}, timedelta(days=1))
    verifier = DbTokenVerifier(store)
    result = await verifier.verify_token(token)
    assert isinstance(result, AccessToken)
    assert result.token == token
    assert result.client_id == f"static:{info.id}"
    assert result.scopes == ["factorio:chat", "factorio:read"]
    assert result.expires_at == int((T0 + timedelta(days=1)).timestamp())


async def test_verifier_no_expiry(store: TokenStore) -> None:
    token, _ = store.create("t", {"factorio:read"}, None)
    result = await DbTokenVerifier(store).verify_token(token)
    assert result is not None
    assert result.expires_at is None


async def test_verifier_rejects_invalid(store: TokenStore) -> None:
    token, info = store.create("t", {"factorio:read"}, None)
    verifier = DbTokenVerifier(store)
    assert await verifier.verify_token("fmcp_" + "B" * 43) is None
    assert await verifier.verify_token("garbage") is None
    store.revoke(info.id)
    assert await verifier.verify_token(token) is None


async def test_verifier_db_failure_is_verification_error(store: TokenStore) -> None:
    token, _ = store.create("t", {"factorio:read"}, None)
    store.close()
    with pytest.raises(TokenVerificationError):
        await DbTokenVerifier(store).verify_token(token)


async def test_verifier_with_mcp_bearer_backend(store: TokenStore) -> None:
    """End-to-end through the MCP SDK's Starlette authentication backend."""
    from mcp.server.auth.middleware.bearer_auth import BearerAuthBackend
    from starlette.requests import HTTPConnection

    token, info = store.create("t", {"factorio:read"}, None)
    backend = BearerAuthBackend(DbTokenVerifier(store))

    def conn(authorization: str) -> HTTPConnection:
        return HTTPConnection(
            {"type": "http", "headers": [(b"authorization", authorization.encode())]}
        )

    result = await backend.authenticate(conn(f"Bearer {token}"))
    assert result is not None
    credentials, user = result
    assert credentials.scopes == ["factorio:read"]
    assert user.access_token.client_id == f"static:{info.id}"
    assert await backend.authenticate(conn("Bearer fmcp_" + "C" * 43)) is None
    store.revoke(info.id)
    assert await backend.authenticate(conn(f"Bearer {token}")) is None


def test_unknown_scope_in_db_is_never_granted(store: TokenStore) -> None:
    token, info = store.create("t", {"factorio:read"}, None)
    store._conn.execute(
        "UPDATE tokens SET scopes = ? WHERE id = ?", ("factorio:read factorio:admin", info.id)
    )
    store._conn.commit()
    verified = store.verify(token)
    assert verified is not None
    assert verified.scopes == frozenset({"factorio:read"})
