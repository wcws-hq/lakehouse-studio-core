# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Fixtures: isolated Lakehouse Studio servers started through backend/run.sh with their own LAKEHOUSE_HOME and ports.

Nothing here touches a real workspace: every server gets a temporary data directory, and the test environment drops every
LAKEHOUSE_* variable of the caller. Set LAKEHOUSE_TEST_PORT to the first port of a free block of 40 to choose where servers
listen; by default free ports are picked.
"""
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"
OWNER_PASSWORD = "correct horse battery staple 42"


def _free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


_next_port = int(os.environ.get("LAKEHOUSE_TEST_PORT", "0")) or 29000 + (os.getpid() % 500) * 20


def _port_block() -> int:
    """A proxy port plus room for instance ports (`--instance-base-port` is the proxy port + 10)."""
    global _next_port
    while True:
        base = _next_port
        _next_port += 20
        if all(_free(p) for p in range(base, base + 14)):
            return base


def clean_env(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("LAKEHOUSE_")}
    env.update(extra)
    return env


@dataclass
class Server:
    url: str
    home: Path
    proc: subprocess.Popen[bytes]
    auth: bool


def _start(tmp_path_factory: pytest.TempPathFactory, auth: bool) -> Server:
    if not (BACKEND / "run.sh").is_file():
        pytest.skip("needs a full checkout (backend/run.sh)")
    home = tmp_path_factory.mktemp("lakehouse-home")
    shutil.copytree(BACKEND / "app" / "env" / "templates" / "dbt_project", home / "dbt_project")  # the original workspace expects a dbt project
    port = _port_block()
    env = clean_env(LAKEHOUSE_HOME=str(home), LAKEHOUSE_AUTH="enabled" if auth else "disabled")
    log = (home / "launcher.log").open("wb")
    proc = subprocess.Popen([str(BACKEND / "run.sh"), "--port", str(port), "--instance-base-port", str(port + 10)], cwd=BACKEND, env=env,
                            stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    url = f"http://127.0.0.1:{port}"
    server = Server(url, home, proc, auth)
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            pytest.fail(f"the server exited during start:\n{(home / 'launcher.log').read_text()[-2000:]}")
        try:
            # the proxy answers /api/health at once; the environment instance behind it needs several more seconds, and every other route waits for it
            if httpx.get(f"{url}/api/health", timeout=2).status_code == 200 and httpx.get(f"{url}/api/auth/status", timeout=30).status_code == 200 and httpx.get(f"{url}/api/about", timeout=30).status_code in (200, 401):
                return server
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    _stop(server)
    pytest.fail("the server did not become ready in 180 seconds")


def _stop(server: Server) -> None:
    try:
        os.killpg(server.proc.pid, signal.SIGTERM)
        server.proc.wait(timeout=30)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        try:
            os.killpg(server.proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    shutil.rmtree(server.home, ignore_errors=True)


@pytest.fixture(scope="session")
def open_server(tmp_path_factory: pytest.TempPathFactory):
    """Authentication off: one caller, the workspace owner."""
    server = _start(tmp_path_factory, auth=False)
    yield server
    _stop(server)


@pytest.fixture(scope="session")
def auth_server(tmp_path_factory: pytest.TempPathFactory):
    """Authentication on, with the owner account set up (password OWNER_PASSWORD). `server.owner` is its username."""
    server = _start(tmp_path_factory, auth=True)
    r = httpx.post(f"{server.url}/api/auth/setup", json={"email": "owner@example.com", "display_name": "Owner", "password": OWNER_PASSWORD}, headers={"Origin": server.url}, timeout=60)
    assert r.status_code == 200, r.text
    server.owner = r.json()["username"]  # type: ignore[attr-defined]
    yield server
    _stop(server)


@dataclass
class Result:
    code: int
    out: str
    err: str


class Cli:
    """Runs `python -m lakehouse_cli` as a real process: exit codes and streams are what a user sees."""

    def __init__(self, url: str, config: Path, **env: str) -> None:
        self.url, self.config, self.extra = url, config, env

    def __call__(self, *args: str, stdin: str | None = None, env: dict[str, str] | None = None) -> Result:
        e = clean_env(LAKEHOUSE_CONFIG=str(self.config), LAKEHOUSE_URL=self.url, COLUMNS="200", NO_COLOR="1", **self.extra, **(env or {}))
        r = subprocess.run([sys.executable, "-m", "lakehouse_cli", *args], input=stdin, capture_output=True, text=True, env=e, timeout=300)
        return Result(r.returncode, r.stdout, r.stderr)


@pytest.fixture()
def cli(open_server: Server, tmp_path: Path) -> Cli:
    return Cli(open_server.url, tmp_path / "config.toml")


@pytest.fixture()
def auth_cli(auth_server: Server, tmp_path: Path) -> Cli:
    return Cli(auth_server.url, tmp_path / "config.toml")


@pytest.fixture()
def lh(open_server: Server):
    from lakehouse_sdk import Client
    with Client(open_server.url) as client:
        yield client
