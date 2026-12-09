from __future__ import annotations

import ipaddress
from pathlib import Path

import pytest

from factorio_mcp.settings import Settings, load_settings


def test_defaults() -> None:
    s = load_settings({})
    assert s == Settings(
        rcon_host="factorio",
        rcon_port=27015,
        rcon_password_file=Path("/factorio-config/rconpw"),
        config_dir=Path("/factorio-config"),
        data_dir=Path("/data"),
        listen_host="0.0.0.0",  # noqa: S104
        listen_port=8000,
        trusted_proxy_cidr=ipaddress.ip_network("172.16.0.0/12"),
        snapshot_interval_s=3600,
    )


def test_overrides() -> None:
    s = load_settings(
        {
            "FMCP_RCON_HOST": "rcon.local",
            "FMCP_RCON_PORT": "1",
            "FMCP_RCON_PASSWORD_FILE": "/run/pw",
            "FMCP_CONFIG_DIR": "/cfg",
            "FMCP_DATA_DIR": "/var/data",
            "FMCP_LISTEN_HOST": "127.0.0.1",
            "FMCP_LISTEN_PORT": "65535",
            "FMCP_TRUSTED_PROXY_CIDR": "10.0.0.0/8",
            "FMCP_SNAPSHOT_INTERVAL_S": "60",
        }
    )
    assert s.rcon_host == "rcon.local"
    assert s.rcon_port == 1
    assert s.rcon_password_file == Path("/run/pw")
    assert s.config_dir == Path("/cfg")
    assert s.data_dir == Path("/var/data")
    assert s.listen_host == "127.0.0.1"
    assert s.listen_port == 65535
    assert s.trusted_proxy_cidr == ipaddress.ip_network("10.0.0.0/8")
    assert s.snapshot_interval_s == 60


def test_ipv6_cidr_accepted() -> None:
    s = load_settings({"FMCP_TRUSTED_PROXY_CIDR": "fd00::/8"})
    assert s.trusted_proxy_cidr == ipaddress.ip_network("fd00::/8")


@pytest.mark.parametrize("value", ["abc", "0", "-1", "70000", ""])
def test_bad_port_raises(value: str) -> None:
    with pytest.raises(ValueError, match="FMCP_RCON_PORT"):
        load_settings({"FMCP_RCON_PORT": value})


@pytest.mark.parametrize("value", ["0", "65536", "http"])
def test_bad_listen_port_raises(value: str) -> None:
    with pytest.raises(ValueError, match="FMCP_LISTEN_PORT"):
        load_settings({"FMCP_LISTEN_PORT": value})


@pytest.mark.parametrize("value", ["not-a-cidr", "10.0.0.0/33", "172.16.0.1/12"])
def test_bad_cidr_raises(value: str) -> None:
    with pytest.raises(ValueError, match="FMCP_TRUSTED_PROXY_CIDR"):
        load_settings({"FMCP_TRUSTED_PROXY_CIDR": value})


@pytest.mark.parametrize("value", ["59", "0", "-60", "abc", "1.5"])
def test_snapshot_interval_below_minimum_or_invalid_raises(value: str) -> None:
    with pytest.raises(ValueError, match="FMCP_SNAPSHOT_INTERVAL_S"):
        load_settings({"FMCP_SNAPSHOT_INTERVAL_S": value})


def test_snapshot_interval_minimum_accepted() -> None:
    assert load_settings({"FMCP_SNAPSHOT_INTERVAL_S": "60"}).snapshot_interval_s == 60


def test_error_does_not_echo_long_value() -> None:
    secret_like = "x" * 500
    with pytest.raises(ValueError) as exc:
        load_settings({"FMCP_RCON_PORT": secret_like})
    assert secret_like not in str(exc.value)


@pytest.mark.parametrize("value", [None, "", "   "])
def test_allowed_hosts_unset_or_empty_means_none(value: str | None) -> None:
    env = {} if value is None else {"FMCP_ALLOWED_HOSTS": value}
    assert load_settings(env).allowed_hosts == ()


def test_allowed_hosts_parsed_and_lowercased() -> None:
    s = load_settings({"FMCP_ALLOWED_HOSTS": "Mcp.Example.Com, localhost:8443 ,10.89.250.20"})
    assert s.allowed_hosts == ("mcp.example.com", "localhost:8443", "10.89.250.20")


@pytest.mark.parametrize(
    "value",
    [
        "*",
        "*.example.com",
        "evil.example/x",
        "http://mcp.example.com",
        "a b",
        "a,,b",
        "mcp.example.com,",
        "host:0",
        "host:99999",
        "host:",
        "-bad.example",
        "bad-.example",
        "[::1]",
        "a" * 64 + ".example",
        "x." * 130 + "com",
    ],
)
def test_bad_allowed_hosts_raise(value: str) -> None:
    with pytest.raises(ValueError, match="FMCP_ALLOWED_HOSTS"):
        load_settings({"FMCP_ALLOWED_HOSTS": value})
