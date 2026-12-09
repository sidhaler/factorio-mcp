"""Bridge configuration loaded from FMCP_* environment variables."""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

MIN_SNAPSHOT_INTERVAL_S = 60
_HOST_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_ALLOWED_HOST_RE = re.compile(rf"({_HOST_LABEL}(?:\.{_HOST_LABEL})*)(?::([0-9]{{1,5}}))?")
_MAX_HOSTNAME_LEN = 253


@dataclass(frozen=True)
class Settings:
    rcon_host: str
    rcon_port: int
    rcon_password_file: Path
    config_dir: Path
    data_dir: Path
    listen_host: str
    listen_port: int
    trusted_proxy_cidr: ipaddress.IPv4Network | ipaddress.IPv6Network
    snapshot_interval_s: int
    # Host header allowlist (hostname[:port]); empty means FastMCP's default behaviour.
    allowed_hosts: tuple[str, ...] = ()


def _port(raw: str, name: str) -> int:
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if not 1 <= value <= 65535:
        raise ValueError(f"{name} must be an integer between 1 and 65535")
    return value


def _cidr(raw: str, name: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network:
    try:
        return ipaddress.ip_network(raw, strict=True)
    except ValueError as exc:
        raise ValueError(f"{name} must be a valid CIDR network") from exc


def _snapshot_interval(raw: str, name: str) -> int:
    try:
        value = int(raw)
    except ValueError:
        value = -1
    if value < MIN_SNAPSHOT_INTERVAL_S:
        raise ValueError(f"{name} must be an integer >= {MIN_SNAPSHOT_INTERVAL_S}")
    return value


def _allowed_hosts(raw: str, name: str) -> tuple[str, ...]:
    """Comma-separated ``hostname[:port]`` entries; no wildcards, schemes, paths or IPv6."""
    if not raw.strip():
        return ()
    hosts: list[str] = []
    for entry in raw.split(","):
        entry = entry.strip().lower()
        match = _ALLOWED_HOST_RE.fullmatch(entry)
        port = match.group(2) if match else None
        if (
            match is None
            or len(match.group(1)) > _MAX_HOSTNAME_LEN
            or (port is not None and not 1 <= int(port) <= 65535)
        ):
            raise ValueError(f"{name} must be a comma-separated list of hostname[:port] entries")
        hosts.append(entry)
    return tuple(hosts)


def load_settings(env: Mapping[str, str] = os.environ) -> Settings:
    """Build Settings from ``env``, applying defaults for unset variables.

    Raises ValueError naming the offending variable when a value is invalid.
    The RCON password is intentionally not read here; RconClient reads the
    password file at connect time.
    """

    def get(name: str, default: str) -> str:
        return env.get(name, default)

    return Settings(
        rcon_host=get("FMCP_RCON_HOST", "factorio"),
        rcon_port=_port(get("FMCP_RCON_PORT", "27015"), "FMCP_RCON_PORT"),
        rcon_password_file=Path(get("FMCP_RCON_PASSWORD_FILE", "/factorio-config/rconpw")),
        config_dir=Path(get("FMCP_CONFIG_DIR", "/factorio-config")),
        data_dir=Path(get("FMCP_DATA_DIR", "/data")),
        # The bridge runs inside a container and must accept traffic from the proxy.
        listen_host=get("FMCP_LISTEN_HOST", "0.0.0.0"),  # noqa: S104
        listen_port=_port(get("FMCP_LISTEN_PORT", "8000"), "FMCP_LISTEN_PORT"),
        trusted_proxy_cidr=_cidr(
            get("FMCP_TRUSTED_PROXY_CIDR", "172.16.0.0/12"), "FMCP_TRUSTED_PROXY_CIDR"
        ),
        snapshot_interval_s=_snapshot_interval(
            get("FMCP_SNAPSHOT_INTERVAL_S", "3600"), "FMCP_SNAPSHOT_INTERVAL_S"
        ),
        allowed_hosts=_allowed_hosts(get("FMCP_ALLOWED_HOSTS", ""), "FMCP_ALLOWED_HOSTS"),
    )
