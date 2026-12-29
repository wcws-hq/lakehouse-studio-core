# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The process of one model-serving endpoint, started through the execution sandbox like a hosted app.

A registered model is code: `mlflow.pyfunc` imports the model's Python and unpickles its objects in the scoring process. That process therefore never runs as part of the API
and never gets the API's files. `app.sandbox.launch` starts it:

* with the sandbox helper installed (Linux) it is a systemd unit of its own: its directory `data/sandbox/serving/<id>` (the downloaded model and the copy of `guard.py`) is the
  only place it can write, it sees the system and the Python environment read-only and nothing else of the data directory, and it may bind only its own port;
* without the sandbox (macOS, or a Linux host without the helper) it degrades exactly as hosted apps and notebook kernels do: a child process of the API under the platform's OS user,
  wrapped by the apps' supervisor so it ends when the API does, and the log says so. The administrator's `execution_sandbox` setting `required` refuses to start it.

Only `guard.py` is copied next to the model (it imports nothing of the platform), so the model's code can import neither the platform's modules nor read its data. The per-start bearer
token still guards the port (`guard.BearerGuard`): the platform proxy is the only caller that knows it.
"""
import hashlib
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path

from app import sandbox, workers
from app.apps import runner as supervisor
from app.ml import guard, procs
from app.ml.procs import ManagedProcess, ProcessError, http_ok, port_in_use, tail
from app.sandbox import policy, workspace
from app.sandbox.spec import Handle, SandboxError

GUARD_FILE = Path(guard.__file__).resolve()
SUPERVISOR = Path(supervisor.__file__).resolve()  # the apps' supervisor: ends the process group when the owner (the API) dies
MODEL_DIR = "model"
STOP_GRACE_SECONDS = 8.0


def run_id(name: str) -> str:
    """The sandbox run name of endpoint `name`: unit and directory names allow only [a-z0-9-] up to 40 characters, endpoint names also `_` and up to 63, so a readable part plus a hash."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:24]
    return f"serve-{slug}-{hashlib.sha256(name.encode()).hexdigest()[:8]}"


def layout(name: str) -> workspace.RunLayout:
    return workspace.run_layout("serving", run_id(name))


def prepare(name: str) -> Path:
    """An empty run directory for endpoint `name` holding the copy of the guard; returns the directory the model is downloaded into."""
    lay = layout(name)
    sandbox.remove_tree(lay.root)
    workspace.materialize(lay, [GUARD_FILE])
    model = lay.root / MODEL_DIR
    model.mkdir(mode=0o700)
    return model


def remove(name: str) -> None:
    sandbox.remove_tree(layout(name).root)


class ServeProcess(ManagedProcess):
    """The scoring process of endpoint `name`: `uvicorn --factory guard:mlflow_serve` for the model in `model_path`, with `workers` worker processes."""

    def __init__(self, name: str, port: int, model_path: str, workers: int):
        self.name, self.model_path, self.workers = name, model_path, workers
        self.handle: Handle | None = None
        self.sandboxed: bool | None = None
        super().__init__(f"serve-{name}", [], health_url=f"http://127.0.0.1:{port}/health", marker="guard:mlflow_serve", port=port, guarded=True)

    @property
    def alive(self) -> bool:
        return self.handle is not None and self.handle.poll() is None

    @property
    def pid(self) -> int | None:
        return self.handle.pid if self.alive and self.handle is not None and sandbox.unsandboxed(self.handle) else None

    def crash_code(self) -> int | None:
        handle = self.handle
        if handle is None or self._reported or handle.poll() is None:
            return None
        self._reported = True
        return handle.poll()

    def _argv(self) -> list[str]:
        return [sys.executable, "-m", "uvicorn", "--factory", "guard:mlflow_serve", "--host", "127.0.0.1", "--port", str(self.port), "--workers", str(self.workers), "--no-access-log"]

    def _log(self, text: str) -> None:
        procs.LOG_DIR.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("ab") as f:
            f.write(text.encode())

    def _pump(self, handle: Handle) -> None:
        """Copy the output of a unit into the endpoint's log (the unit cannot write the file itself). Always drains the pipe, so the model is never blocked on its own log."""
        try:
            with self.log_path.open("ab", buffering=0) as log:
                while handle.stdout is not None:
                    line = handle.stdout.readline(64 * 1024)
                    if not line:
                        break
                    log.write(line)
        except (OSError, ValueError):  # the handle was closed under us: the endpoint is gone
            pass

    def _start(self, wait: float) -> None:
        with self.lock:  # only guards the spawn; waiting for health happens outside so stop() never blocks behind it
            self.report_crash()
            if not self.alive:
                workers.require_primary("starting a model endpoint")
                if port_in_use(self.port):
                    raise ProcessError(f"port {self.port} is already in use by another process")
                res = sandbox.resolve()
                lay = layout(self.name)
                self.token = secrets.token_urlsafe(32)
                layers = [{"PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1", "MLFLOW_DISABLE_AGENT_HINT": "1", "MLFLOW_HTTP_REQUEST_MAX_RETRIES": "1",
                           "MLFLOW_HTTP_REQUEST_BACKOFF_FACTOR": "1", "PYTHONPATH": str(lay.bin), guard.MODEL_PATH_ENV: self.model_path, guard.TOKEN_ENV: self.token}]
                if not res.sandboxed:  # the scoring process must find uvicorn of this environment
                    layers.insert(0, {"PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"})
                try:
                    if res.sandboxed:
                        sandbox.prepare_workspace(lay.root)
                    argv = self._argv() if res.sandboxed else [sys.executable, str(SUPERVISOR), str(os.getpid()), "--", *self._argv()]
                    spec = policy.app_spec(lay, res, argv=argv, env=policy.app_env(sandboxed=res.sandboxed, home=lay.home, layers=layers), port=self.port, name=run_id(self.name))
                    self._log(f"\n--- starting model endpoint {self.name} on 127.0.0.1:{self.port} at {time.strftime('%Y-%m-%d %H:%M:%S')} "
                              f"({'in a sandbox' if res.sandboxed else 'unsandboxed: the model runs as the Lakehouse Studio service user'}) ---\n")
                    handle = sandbox.launch(spec, log_path=None if res.sandboxed else self.log_path, resolution=res)
                except SandboxError as e:
                    raise ProcessError(str(e)) from None
                self.handle, self.sandboxed, self._reported = handle, res.sandboxed, False
                if handle.stdout is not None:
                    threading.Thread(target=self._pump, args=(handle,), name=f"serve-log-{self.name}", daemon=True).start()
        self._wait_ready(wait)

    def _wait_ready(self, wait: float) -> None:
        deadline = time.time() + wait
        while time.time() < deadline:
            handle = self.handle
            if handle is None or handle.poll() is not None:
                raise ProcessError(f"{self.key} exited with code {handle.poll() if handle else 'stopped'}\n{tail(self.log_path, 25)}")
            if http_ok(self.health_url):
                return
            time.sleep(0.4)
        self.stop()
        raise ProcessError(f"{self.key} did not become healthy within {int(wait)}s\n{tail(self.log_path, 25)}")

    def stop(self) -> None:
        with self.lock:
            handle, self.handle = self.handle, None
        if handle is None:
            return
        for act, grace in ((handle.terminate, STOP_GRACE_SECONDS), (handle.kill, 5.0)):
            act()
            try:
                handle.wait(grace)
                break
            except subprocess.TimeoutExpired:
                continue
        handle.close()

