# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Managed child processes (mlflow server, mlflow models serve, feast serve).

Children run in their own session, log to backend/data/ml/logs/<key>.log, are recorded in a pid file so a hard-killed API
cannot leave orphans behind (they are reaped on the next import), and are stopped when the API process exits. They get an allowlisted
environment (`app.subprocess_env`), never the API process's whole one. `guarded` children (model serving, Feast) are started with a fresh
random bearer token that `app.ml.guard` requires on every request except the health probes; `auth_headers()` is how the platform's own calls send it.
"""
import atexit
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Mapping

import httpx

from app import diagnostics, workers
from app.ml import ML_DIR, guard
from app.subprocess_env import scrubbed

LOG_DIR = ML_DIR / "logs"
PID_DIR = ML_DIR / "pids"


class ProcessError(Exception):
    """A managed process could not be started or did not become healthy."""


def _command_of(pid: int) -> str:
    try:
        return subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _kill_group(pid: int, sig: int) -> None:
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        pass
    except PermissionError:
        pass


def _is_ours(pid: int, marker: str) -> bool:
    """True when pid is a session leader whose command line contains the marker (guards against pid reuse)."""
    try:
        return os.getpgid(pid) == pid and marker in _command_of(pid)
    except ProcessLookupError:
        return False


def _reap_orphans() -> None:
    if not workers.is_primary():
        return
    PID_DIR.mkdir(parents=True, exist_ok=True)
    for f in PID_DIR.glob("*.json"):
        try:
            info = json.loads(f.read_text())
            pid, marker = int(info["pid"]), str(info["marker"])
        except (ValueError, KeyError, OSError):
            f.unlink(missing_ok=True)
            continue
        if _is_ours(pid, marker):
            _kill_group(pid, signal.SIGTERM)
            deadline = time.time() + 5
            while time.time() < deadline and _is_ours(pid, marker):
                time.sleep(0.1)
            if _is_ours(pid, marker):
                _kill_group(pid, signal.SIGKILL)
        f.unlink(missing_ok=True)


_reap_orphans()
_registry: dict[str, "ManagedProcess"] = {}


def tail(path: Path, lines: int = 200) -> str:
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 256_000))
            data = fh.read().decode("utf-8", "replace")
    except OSError:
        return ""
    return "\n".join(data.splitlines()[-lines:])


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def http_ok(url: str, timeout: float = 1.5) -> bool:
    try:
        return httpx.get(url, timeout=timeout).status_code < 500
    except httpx.HTTPError:
        return False


class ManagedProcess:
    def __init__(self, key: str, argv: list[str], *, health_url: str, marker: str, port: int, cwd: Path | None = None, env: Mapping[str, str] | None = None,
                 guarded: bool = False, token: str | None = None):
        self.key = key
        self.argv = argv
        self.health_url = health_url
        self.cwd = cwd
        self.guarded = guarded  # started with a bearer token that app.ml.guard checks (mlflow models serve, feast serve, the MLflow tracking server)
        self.fixed_token = token  # the platform's own credential (app.ml.SERVER_TOKEN) is the same on every start; without one a guarded process gets a new random token each time
        self.token = ""
        venv_bin = str(Path(sys.executable).parent)  # mlflow shells out to `uvicorn`, which must resolve to this environment
        # An allowlist, not a copy of the API process's environment: that holds the signing key, provider keys and cloud credentials.
        self.env = scrubbed({"PATH": f"{venv_bin}{os.pathsep}{os.environ.get('PATH', '')}", "MLFLOW_DISABLE_AGENT_HINT": "1",
                             "MLFLOW_HTTP_REQUEST_MAX_RETRIES": "1", "MLFLOW_HTTP_REQUEST_BACKOFF_FACTOR": "1"}, dict(env or {}))
        self.log_path = LOG_DIR / f"{key}.log"
        self.proc: subprocess.Popen[bytes] | None = None
        self.lock = threading.RLock()
        self.port = port
        self.marker = marker  # looked up in `ps` before killing a pid from a stale pid file
        self.source = "sidecar:" + ("feast" if key == "feast-serve" else f"serving:{key[len('serve-'):]}" if key.startswith("serve-") else key)  # the diagnostics source and group
        self._reported = False  # the exit of the current process was recorded (see crash_code)
        _registry[key] = self

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    @property
    def pid(self) -> int | None:
        return self.proc.pid if self.alive and self.proc else None

    def auth_headers(self) -> dict[str, str]:
        """The header the platform must send to a guarded process (see app.ml.guard); empty for an unguarded one."""
        return {"Authorization": f"Bearer {self.token}"} if self.guarded and self.token else {}

    def healthy(self) -> bool:
        return self.alive and http_ok(self.health_url)

    def crash_code(self) -> int | None:
        """The exit code of a process that ended on its own, returned once. stop() clears `proc`, so a deliberate stop never counts."""
        proc = self.proc
        if proc is None or self._reported or proc.poll() is None:
            return None
        self._reported = True
        return proc.returncode

    def report_crash(self) -> None:
        code = self.crash_code()
        if code is not None:
            diagnostics.capture("background", f"{self.key} exited unexpectedly with code {code}", source=self.source, group=self.source, context={"exit_code": code})

    def start(self, wait: float = 60) -> None:
        try:
            self._start(wait)
        except ProcessError:
            code = self.proc.poll() if self.proc is not None else None
            self._reported = True
            diagnostics.capture("background", f"{self.key} failed to start", source=self.source, group=self.source, context={"exit_code": code})
            raise
        diagnostics.succeeded(self.source, self.source)

    def _start(self, wait: float) -> None:
        with self.lock:  # only guards the spawn; waiting for health happens outside so stop() never blocks behind it
            self.report_crash()  # a process that died since the last start is recorded before it is replaced
            if not self.alive:
                workers.require_primary("starting a managed process")
                if port_in_use(self.port):
                    raise ProcessError(f"port {self.port} is already in use by another process")
                LOG_DIR.mkdir(parents=True, exist_ok=True)
                PID_DIR.mkdir(parents=True, exist_ok=True)
                log = self.log_path.open("ab")
                log.write(f"\n--- starting {' '.join(self.argv)} at {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n".encode())
                log.flush()
                try:
                    self.token = (self.fixed_token or secrets.token_urlsafe(32)) if self.guarded else ""  # a random one is new on every start; only the proxy code that calls this process learns it
                    env = {**self.env, guard.TOKEN_ENV: self.token} if self.guarded else self.env
                    self.proc = subprocess.Popen(self.argv, cwd=self.cwd, env=env, stdout=log, stderr=subprocess.STDOUT,
                                                 stdin=subprocess.DEVNULL, start_new_session=True)
                    self._reported = False
                except OSError as e:
                    raise ProcessError(f"cannot start {self.argv[0]}: {e}") from e
                finally:
                    log.close()
                (PID_DIR / f"{self.key}.json").write_text(json.dumps({"pid": self.proc.pid, "marker": self.marker}))
        self._wait_ready(wait)

    def _wait_ready(self, wait: float) -> None:
        deadline = time.time() + wait
        while time.time() < deadline:
            proc = self.proc
            if proc is None or proc.poll() is not None:
                raise ProcessError(f"{self.key} exited with code {proc.returncode if proc else 'stopped'}\n{tail(self.log_path, 25)}")
            if http_ok(self.health_url):
                return
            time.sleep(0.4)
        self.stop()
        raise ProcessError(f"{self.key} did not become healthy within {int(wait)}s\n{tail(self.log_path, 25)}")

    def stop(self) -> None:
        with self.lock:
            proc, self.proc = self.proc, None
            (PID_DIR / f"{self.key}.json").unlink(missing_ok=True)
        if proc is not None and proc.poll() is None:
            _kill_group(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                _kill_group(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)


def forget(key: str) -> None:
    p = _registry.pop(key, None)
    if p:
        p.stop()


def stop_all() -> None:
    for p in list(_registry.values()):
        p.stop()


def report_crashes() -> None:
    """Record every managed process that exited on its own since the last call (the sidecar probe calls this every 15 seconds)."""
    for p in list(_registry.values()):
        p.report_crash()


atexit.register(stop_all)
