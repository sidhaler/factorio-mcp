"""Static bearer tokens: SQLite store and FastMCP token verifier.

Security model:

* A token is ``fmcp_`` + 43 base64url chars encoding 32 random bytes (256 bits).
  Only its SHA-256 hex digest is stored; the plaintext is returned exactly once
  by :meth:`TokenStore.create`. A fast hash is sufficient because the input has
  full 256-bit entropy, so offline guessing of a leaked digest is infeasible.
* Input is format-checked against a strict ASCII allowlist before any database
  access, so garbage never reaches SQLite and costs no thread hop.
* Lookup is by digest with a parameterized query, followed by a constant-time
  comparison of the stored digest (defence in depth).
* Revocation and expiry are checked against the database on every call (no
  cache), so ``token revoke`` takes effect on the next request.
* Rows are never deleted: revoked and expired tokens remain as an audit trail.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import sqlite3
import stat
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastmcp.server.auth import AccessToken, TokenVerificationError, TokenVerifier

logger = logging.getLogger(__name__)

SCOPES = frozenset({"factorio:read", "factorio:chat"})
TOKEN_PREFIX = "fmcp_"  # noqa: S105 - public format prefix, not a secret
REVOKE_ALL = "all"
MAX_NAME_LEN = 64
MAX_EXPIRES_IN = timedelta(days=365)
LAST_USED_RESOLUTION = timedelta(seconds=60)

_TOKEN_RE = re.compile(r"fmcp_[A-Za-z0-9_-]{43}")
_ID_RE = re.compile(r"[0-9a-f]{12}")
_ID_ATTEMPTS = 5

Clock = Callable[[], datetime]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tokens (
    id TEXT PRIMARY KEY CHECK (length(id) = 12),
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 64),
    token_sha256 TEXT NOT NULL UNIQUE CHECK (length(token_sha256) = 64),
    scopes TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT,
    revoked_at TEXT,
    last_used_at TEXT
)
"""

_SELECT = (
    "SELECT id, name, token_sha256, scopes, created_at, expires_at, revoked_at, last_used_at "
    "FROM tokens"
)
_INSERT = (
    "INSERT INTO tokens (id, name, token_sha256, scopes, created_at, expires_at) "
    "VALUES (?, ?, ?, ?, ?, ?)"
)

_Row = tuple[str, str, str, str, str, str | None, str | None, str | None]


@dataclass(frozen=True)
class TokenInfo:
    """Token metadata. Deliberately carries neither the token nor its hash."""

    id: str
    name: str
    scopes: frozenset[str]
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None

    def status(self, now: datetime) -> str:
        if self.revoked_at is not None:
            return "revoked"
        if self.expires_at is not None and now >= self.expires_at:
            return "expired"
        return "active"


def is_well_formed(token: str) -> bool:
    """Cheap syntactic check; never touches the database."""
    return isinstance(token, str) and _TOKEN_RE.fullmatch(token) is not None


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _generate_token() -> str:
    body = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    return TOKEN_PREFIX + body


def validate_name(name: str) -> str:
    name = name.strip()
    if not 1 <= len(name) <= MAX_NAME_LEN or not name.isprintable():
        raise ValueError(f"name must be 1..{MAX_NAME_LEN} printable characters")
    return name


def validate_scopes(scopes: Iterable[str]) -> frozenset[str]:
    result = frozenset(scopes)
    if not result:
        raise ValueError("at least one scope is required")
    unknown = result - SCOPES
    if unknown:
        raise ValueError(f"unknown scope(s); allowed: {', '.join(sorted(SCOPES))}")
    return result


def validate_expires_in(expires_in: timedelta | None) -> timedelta | None:
    if expires_in is None:
        return None
    if not timedelta(0) < expires_in <= MAX_EXPIRES_IN:
        raise ValueError("expiry must be positive and at most 365 days")
    return expires_in


def validate_token_id(token_id: str) -> str:
    if token_id != REVOKE_ALL and _ID_RE.fullmatch(token_id) is None:
        raise ValueError("token id must be 12 lowercase hex characters or 'all'")
    return token_id


def _fmt(dt: datetime) -> str:
    # Fixed width so stored values also sort lexicographically.
    return dt.astimezone(UTC).isoformat(timespec="microseconds")


def _parse(raw: str | None) -> datetime | None:
    return None if raw is None else datetime.fromisoformat(raw)


def _info(row: _Row) -> TokenInfo:
    created = _parse(row[4])
    if created is None:  # pragma: no cover - NOT NULL column
        raise RuntimeError("token row without created_at")
    return TokenInfo(
        id=row[0],
        name=row[1],
        # Allowlist on read too: a tampered row can never grant an unknown scope.
        scopes=frozenset(row[3].split()) & SCOPES,
        created_at=created,
        expires_at=_parse(row[5]),
        revoked_at=_parse(row[6]),
        last_used_at=_parse(row[7]),
    )


def _open_private(db_path: Path) -> None:
    """Create ``db_path`` as a private regular file, or tighten an existing one.

    ``O_NOFOLLOW`` refuses a symlink planted at the path; ``O_NOCTTY`` and the
    regular-file check refuse devices and FIFOs.
    """
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NOCTTY
    fd = os.open(db_path, flags, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(f"{db_path.name} is not a regular file")
        if stat.S_IMODE(st.st_mode) & 0o077:
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


class TokenStore:
    def __init__(self, db_path: Path, clock: Clock | None = None) -> None:
        self._clock: Clock = clock or (lambda: datetime.now(UTC))
        db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _open_private(db_path)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, timeout=5.0, check_same_thread=False)
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute(_SCHEMA)
            self._conn.commit()
        # SQLite gives -wal/-shm the main file's mode; tighten defensively anyway.
        for suffix in ("-wal", "-shm"):
            sidecar = db_path.with_name(db_path.name + suffix)
            if sidecar.exists() and not sidecar.is_symlink():
                sidecar.chmod(0o600)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _now(self) -> datetime:
        now = self._clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return now.astimezone(UTC)

    def create(
        self, name: str, scopes: set[str], expires_in: timedelta | None
    ) -> tuple[str, TokenInfo]:
        """Create a token; the plaintext is returned here and never again."""
        name = validate_name(name)
        scope_set = validate_scopes(scopes)
        expires_in = validate_expires_in(expires_in)
        now = self._now()
        expires_at = now + expires_in if expires_in is not None else None
        token = _generate_token()
        token_hash = _digest(token)
        with self._lock:
            for _ in range(_ID_ATTEMPTS):
                token_id = secrets.token_hex(6)
                try:
                    self._conn.execute(
                        _INSERT,
                        (
                            token_id,
                            name,
                            token_hash,
                            " ".join(sorted(scope_set)),
                            _fmt(now),
                            _fmt(expires_at) if expires_at is not None else None,
                        ),
                    )
                except sqlite3.IntegrityError:  # pragma: no cover - 48-bit id collision
                    self._conn.rollback()
                    continue
                self._conn.commit()
                break
            else:  # pragma: no cover
                raise RuntimeError("could not allocate a unique token id")
        info = TokenInfo(
            id=token_id,
            name=name,
            scopes=scope_set,
            created_at=now,
            expires_at=expires_at,
            revoked_at=None,
            last_used_at=None,
        )
        return token, info

    def verify(self, token: str) -> TokenInfo | None:
        """Return metadata for a valid, unrevoked, unexpired token, else None.

        Raises ``sqlite3.Error`` if the store cannot be read (callers must fail
        closed); a failure to record ``last_used_at`` is swallowed.
        """
        if not is_well_formed(token):
            return None
        token_hash = _digest(token)
        now = self._now()
        with self._lock:
            row: _Row | None = self._conn.execute(
                _SELECT + " WHERE token_sha256 = ?",
                (token_hash,),
            ).fetchone()
        if row is None or not hmac.compare_digest(row[2], token_hash):
            return None
        info = _info(row)
        if info.status(now) != "active":
            return None
        if info.last_used_at is None or now - info.last_used_at >= LAST_USED_RESOLUTION:
            self._touch(info.id, now)
        return info

    def _touch(self, token_id: str, now: datetime) -> None:
        try:
            with self._lock:
                self._conn.execute(
                    "UPDATE tokens SET last_used_at = ? WHERE id = ?", (_fmt(now), token_id)
                )
                self._conn.commit()
        except sqlite3.Error:
            logger.warning("could not record last_used_at for token id %s", token_id)
            try:
                with self._lock:
                    self._conn.rollback()
            except sqlite3.Error:
                pass

    def list(self) -> list[TokenInfo]:
        with self._lock:
            rows: list[_Row] = self._conn.execute(
                _SELECT + " ORDER BY created_at, rowid"
            ).fetchall()
        return [_info(row) for row in rows]

    def revoke(self, token_id: str) -> int:
        """Revoke one token by id, or every unrevoked token with ``"all"``.

        Returns the number of tokens newly revoked (0 for an unknown or already
        revoked id). Raises ValueError for a malformed id.
        """
        validate_token_id(token_id)
        now = _fmt(self._now())
        with self._lock:
            if token_id == REVOKE_ALL:
                cur = self._conn.execute(
                    "UPDATE tokens SET revoked_at = ? WHERE revoked_at IS NULL", (now,)
                )
            else:
                cur = self._conn.execute(
                    "UPDATE tokens SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                    (now, token_id),
                )
            self._conn.commit()
            return cur.rowcount


class DbTokenVerifier(TokenVerifier):
    """FastMCP verifier backed by :class:`TokenStore`."""

    def __init__(
        self,
        store: TokenStore,
        *,
        base_url: str | None = None,
        required_scopes: list[str] | None = None,
    ) -> None:
        super().__init__(base_url=base_url, required_scopes=required_scopes)
        self._store = store

    async def verify_token(self, token: str) -> AccessToken | None:
        if not is_well_formed(token):
            return None
        try:
            info = await asyncio.to_thread(self._store.verify, token)
        except sqlite3.Error as exc:
            # Fail closed without reporting the credential as invalid.
            raise TokenVerificationError("token store unavailable") from exc
        if info is None:
            return None
        expires_at = int(info.expires_at.timestamp()) if info.expires_at is not None else None
        return AccessToken(
            token=token,
            client_id=f"static:{info.id}",
            scopes=sorted(info.scopes),
            expires_at=expires_at,
        )
