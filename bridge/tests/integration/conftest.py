"""Integration harness: a disposable headless Factorio 2.1.25 server in Docker.

Everything here targets the local test container only (127.0.0.1:27115). Nothing persistent is
written to the repo: the server's /factorio volume is a per-session temp directory.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import subprocess
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from factorio_mcp.protocol import ModClient
from factorio_mcp.rcon import RconClient, RconError

REPO_ROOT = Path(__file__).resolve().parents[3]
COMPOSE_FILE = REPO_ROOT / "deploy" / "test" / "docker-compose.test.yml"
RCON_HOST = "127.0.0.1"
RCON_PORT = 27115
STARTUP_TIMEOUT = 120.0
MOD_NAME = "mcp-advisor"


def _docker_reachable() -> bool:
    try:
        r = subprocess.run(
            ["docker", "info"],  # noqa: S607
            capture_output=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def _open_perms(path: Path, mode: int) -> None:
    # The container runs as uid 845; the bind mount must be writable by it.
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(mode)


class FactorioTestServer:
    """Start/stop/restart the test container, with or without the mod enabled."""

    def __init__(self, data_dir: Path, password: str) -> None:
        self.data_dir = data_dir
        self.password_file = data_dir / "config" / "rconpw"
        self._project = f"fmcp-it-{uuid.uuid4().hex[:8]}"
        self._password = password
        self._mod_zip: Path | None = None

    def _compose(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "FMCP_IT_DATA": str(self.data_dir)}
        return subprocess.run(  # noqa: S603
            ["docker", "compose", "-p", self._project, "-f", str(COMPOSE_FILE), *args],  # noqa: S607
            env=env,
            capture_output=True,
            text=True,
            check=check,
            timeout=300,
        )

    def _prepare(self, mods_enabled: bool) -> None:
        _open_perms(self.data_dir, 0o777)
        for sub in ("config", "mods", "saves", "script-output"):
            _open_perms(self.data_dir / sub, 0o777)
        self.password_file.write_text(self._password, encoding="utf-8")
        self.password_file.chmod(0o644)  # container uid must read it; dir is temp and per-session
        mods = self.data_dir / "mods"
        for old in mods.glob(f"{MOD_NAME}_*.zip"):
            old.unlink()
        if mods_enabled:
            if self._mod_zip is None:
                subprocess.run(  # noqa: S603
                    [str(REPO_ROOT / "scripts" / "build_mod.sh")], check=True, capture_output=True
                )
                zips = sorted((REPO_ROOT / "dist").glob(f"{MOD_NAME}_*.zip"))
                assert zips, "build_mod.sh produced no zip"
                self._mod_zip = zips[-1]
            (mods / self._mod_zip.name).write_bytes(self._mod_zip.read_bytes())
            (mods / self._mod_zip.name).chmod(0o644)
        entries = [{"name": "base", "enabled": True}]
        if mods_enabled:
            entries.append({"name": MOD_NAME, "enabled": True})
        (mods / "mod-list.json").write_text(json.dumps({"mods": entries}), encoding="utf-8")
        (mods / "mod-list.json").chmod(0o666)

    def start(self, mods_enabled: bool = True) -> None:
        self._prepare(mods_enabled)
        self._compose("up", "-d")
        self._wait_ready()

    def restart(self, mods_enabled: bool) -> None:
        """Recreate the container (same map) with the mod enabled or disabled."""
        self._compose("down", "-v", check=False)
        self.start(mods_enabled)

    def stop(self) -> None:
        self._compose("down", "-v", check=False)

    def logs(self) -> str:
        return self._compose("logs", "--no-color", "--tail", "60", check=False).stdout

    def _wait_ready(self) -> None:
        async def probe() -> str:
            client = RconClient(RCON_HOST, RCON_PORT, self.password_file, timeout=3.0)
            return await client.execute("/version")

        deadline = time.monotonic() + STARTUP_TIMEOUT
        last: Exception | None = None
        while time.monotonic() < deadline:
            try:
                # own thread: restart() may be called from inside a running event loop
                with ThreadPoolExecutor(max_workers=1) as pool:
                    reply = pool.submit(asyncio.run, probe()).result()
                if reply.strip():
                    return
            except (RconError, OSError) as exc:
                last = exc
            time.sleep(2.0)
        raise RuntimeError(
            f"Factorio did not answer /version within {STARTUP_TIMEOUT:.0f}s "
            f"(last error: {type(last).__name__}).\n{self.logs()}"
        )


@pytest.fixture(scope="session")
def factorio_server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[FactorioTestServer]:
    if not _docker_reachable():
        pytest.skip("Docker is not reachable; integration tests need a local Docker daemon")
    data_dir = tmp_path_factory.mktemp("factorio-data")
    server = FactorioTestServer(data_dir, secrets.token_urlsafe(24))
    try:
        server.start(mods_enabled=True)
        yield server
    finally:
        server.stop()


@pytest.fixture
def factorio_rcon(factorio_server: FactorioTestServer) -> RconClient:
    # Function-scoped (not session): RconClient binds to the running event loop, and
    # pytest-asyncio gives each test its own loop. Connecting is lazy and cheap.
    return RconClient(RCON_HOST, RCON_PORT, factorio_server.password_file)


@pytest.fixture
def mod_client(factorio_rcon: RconClient) -> ModClient:
    return ModClient(factorio_rcon)


@pytest.fixture
async def test_sc(factorio_rcon: RconClient) -> Callable[[str], Awaitable[str]]:
    # !!! NEVER point this helper at the production server. It runs arbitrary Lua via /sc and
    # !!! is only ever wired to the disposable local test container (127.0.0.1:27115).
    # The first /sc in a save only disables achievements and does NOT run (the reply is empty),
    # so warm up with no-op commands; once achievements are off they are cheap and harmless.
    for _ in range(2):
        await factorio_rcon.execute("/sc local _ = 1")

    async def run(lua: str) -> str:
        reply = await factorio_rcon.execute(f"/sc {lua}")
        if "achievement" in reply.lower():
            # First /sc in a save only disables achievements and asks to repeat the command.
            reply = await factorio_rcon.execute(f"/sc {lua}")
        return reply

    return run
