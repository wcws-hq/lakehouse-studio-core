# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Local serverless backend: real worker processes on this machine with the full cluster lifecycle.

Image     a venv per (python, packages) in the image cache (images_root), built once with uv (cold image)
          and reused (warm image). It holds dbt-duckdb and duckdb plus the pool's extra packages.
Cluster   data_dir("serverless","local","clusters",<cluster id>): a detached worker process (worker/local_worker.py),
          its DuckDB file and the task directories. See local_worker.py for the file protocol.
Lifecycle cold start = build image if missing, spawn worker. Idle for the pool's idle time: the worker exits and the
          cluster is STOPPED (disk kept) or DOWN (directory removed). A STOPPED cluster restarts as a warm start.
"""
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from app.env import runtime as env_runtime
from app.paths import data_dir
from app.serverless import bundle as bundles
from app.serverless.base import DEFAULT_PACKAGES, Backend, BackendError, Cancelled, LogFn, cfg
from app.subprocess_env import scrubbed

WORKER = bundles.WORKER_DIR / "local_worker.py"
START_TIMEOUT = 45
_image_lock = threading.Lock()


def cluster_dir(cluster: dict[str, Any]) -> Path:
    """The cluster's directory. Not created here: only provisioning creates it, so a deleted cluster stays deleted."""
    return data_dir("serverless", "local", "clusters") / cluster["id"]


def _packages(pool: dict[str, Any]) -> list[str]:
    extra = [p.strip() for p in cfg(pool)["packages"] if p.strip()]
    return [*DEFAULT_PACKAGES, *[p for p in extra if p not in DEFAULT_PACKAGES]]


def _python_version(pool: dict[str, Any]) -> str:
    return cfg(pool)["python"] or f"{sys.version_info.major}.{sys.version_info.minor}"


def images_root() -> Path:
    """Worker images are a rebuildable, content-addressed cache, so they live in the user cache directory rather than in the
    workspace data directory. That also keeps thousands of site-packages files out of the tree the dev server watches for *.py changes."""
    base = Path(os.environ.get("LAKEHOUSE_SERVERLESS_IMAGES") or Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "lakehouse-studio" / "serverless-images")
    base.mkdir(parents=True, exist_ok=True)
    return base


def image_dir(pool: dict[str, Any]) -> Path:
    key = hashlib.sha1(json.dumps([_python_version(pool), sorted(_packages(pool))]).encode()).hexdigest()[:12]
    return images_root() / key


def image_python(pool: dict[str, Any]) -> Path:
    return image_dir(pool) / "venv" / "bin" / "python"


def image_ready(pool: dict[str, Any]) -> bool:
    return (image_dir(pool) / "READY").exists()


def _run(argv: list[str], on_line: LogFn, cancel: threading.Event) -> int:
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    assert proc.stdout is not None
    for line in proc.stdout:
        on_line("  " + line.rstrip())
        if cancel.is_set():
            proc.kill()
            raise Cancelled()
    return proc.wait()


def ensure_image(pool: dict[str, Any], on_line: LogFn, cancel: threading.Event) -> Path:
    """Build the worker image if it does not exist. Returns the image's python."""
    with _image_lock:
        py = image_python(pool)
        if image_ready(pool):
            on_line(f"Worker image {image_dir(pool).name} found in cache")
            return py
        on_line(f"Building worker image {image_dir(pool).name}: Python {_python_version(pool)}, {', '.join(_packages(pool))}")
        target = image_dir(pool)
        shutil.rmtree(target, ignore_errors=True)
        uv = shutil.which("uv")
        if uv:
            steps = [[uv, "venv", "--python", _python_version(pool), str(target / "venv")],
                     [uv, "pip", "install", "--python", str(py), *_packages(pool)]]
        else:
            steps = [[sys.executable, "-m", "venv", str(target / "venv")], [str(py), "-m", "pip", "install", *_packages(pool)]]
        for argv in steps:
            if _run(argv, on_line, cancel) != 0:
                shutil.rmtree(target, ignore_errors=True)
                raise BackendError(f"Building the worker image failed ({' '.join(argv[:3])}). The output above has the reason.")
        try:
            verify = subprocess.run([str(py), "-c", "import duckdb, dbt.version as v; print(duckdb.__version__, v.__version__)"], capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            shutil.rmtree(target, ignore_errors=True)
            raise BackendError("The worker image did not import duckdb and dbt within 2 minutes") from None
        if verify.returncode != 0:
            shutil.rmtree(target, ignore_errors=True)
            raise BackendError(f"The worker image does not import duckdb and dbt: {(verify.stderr or verify.stdout).strip()[-300:]}")
        (target / "READY").write_text(verify.stdout.strip())
        on_line(f"Worker image ready (duckdb and dbt-core versions: {verify.stdout.strip()})")
        return py


def _read_state(root: Path) -> dict[str, Any] | None:
    try:
        return json.loads((root / "worker.json").read_text())
    except (OSError, json.JSONDecodeError):
        return None


def _alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class LocalBackend(Backend):
    kind = "local"

    def estimate(self, pool: dict[str, Any]) -> dict[str, Any]:
        rate = float(cfg(pool)["hourly_cost"] or 0)
        return {"hourly_cost": rate, "instance": "local worker process", "note": None if rate else "No cost per hour is set for this local pool, so the cost guard counts nothing."}

    def provision(self, pool: dict[str, Any], cluster: dict[str, Any], on_line: LogFn, cancel: threading.Event) -> dict[str, Any]:
        py = ensure_image(pool, on_line, cancel)
        root = cluster_dir(cluster)
        root.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(root / "inbox", ignore_errors=True)  # tasks queued for a worker that is gone are not run later
        return self._spawn(pool, cluster, py, on_line, cancel)

    def _spawn(self, pool: dict[str, Any], cluster: dict[str, Any], py: Path, on_line: LogFn, cancel: threading.Event) -> dict[str, Any]:
        root = cluster_dir(cluster)
        shutil.rmtree(root / "control", ignore_errors=True)
        prior = _read_state(root)
        (root / "worker.json").unlink(missing_ok=True)
        c = cfg(pool)
        argv = [str(py), str(WORKER), "--dir", str(root), "--python", str(py), "--idle-seconds", str(float(c["idle_minutes"]) * 60), "--idle-action", c["idle_action"]]
        log = open(root / "worker.log", "ab")
        # The allowlist every user-code process gets, the environment's own variables and secrets, and the worker's warehouse path: not the API
        # process's whole environment. Variables are fixed for the worker's lifetime.
        env = scrubbed({k: os.environ[k] for k in ("LAKEHOUSE_WORKER_DB",) if k in os.environ}, env_runtime.injected_variables())
        proc = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True, cwd=root, env=env)
        log.close()
        threading.Thread(target=proc.wait, daemon=True, name=f"serverless-reap-{proc.pid}").start()  # reap the exited worker: a zombie still answers kill(pid, 0)
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline:
            if cancel.is_set():
                proc.terminate()
                raise Cancelled()
            state = _read_state(root)
            if state and state.get("state") == "up" and state.get("pid") == proc.pid:
                on_line(f"Worker process {proc.pid} is up" + (" (restarted from a stopped cluster, disk kept)" if prior else ""))
                return {"meta_update": {"pid": proc.pid, "image": image_dir(pool).name, "dir": str(root)}}
            if proc.poll() is not None:
                tail = (root / "worker.log").read_text(errors="replace")[-400:] if (root / "worker.log").exists() else ""
                raise BackendError(f"The worker process exited during start (code {proc.returncode}). {tail.strip()}")
            time.sleep(0.1)
        proc.kill()
        raise BackendError(f"The worker process did not report ready within {START_TIMEOUT} seconds")

    def refresh(self, pool: dict[str, Any], cluster: dict[str, Any]) -> tuple[str, str | None]:
        root = cluster_dir(cluster)
        state = _read_state(root)
        if not root.exists():
            return "DOWN", "cluster directory is gone"
        if state is None:
            return "STOPPED", "worker not running"
        if state["state"] == "up" or state["state"] == "stopping":
            if _alive(state.get("pid")):
                return "UP", None
            return "STOPPED", "the worker process exited unexpectedly"
        if state["state"] == "down":
            return "DOWN", state.get("exit_reason")
        return "STOPPED", state.get("exit_reason")

    def execute(self, pool: dict[str, Any], cluster: dict[str, Any], run_id: int, bundle: Any, on_line: LogFn, cancel: threading.Event) -> int:
        root = cluster_dir(cluster)
        job = root / "jobs" / str(run_id)
        shutil.rmtree(job, ignore_errors=True)
        shutil.move(str(bundle), str(job))
        (root / "inbox" / str(run_id)).write_text("")
        out = job / "output.log"
        pos, buf, cancelled_at = 0, b"", None
        restarts = 0
        while True:
            if cancel.is_set() and cancelled_at is None:
                (job / "cancel").write_text("")
                cancelled_at = time.monotonic()
            if out.exists():
                with open(out, "rb") as f:
                    f.seek(pos)
                    chunk = f.read()
                pos += len(chunk)
                buf += chunk
                *lines, buf = buf.split(b"\n")
                for ln in lines:
                    on_line(ln.decode(errors="replace"))
            code_file = job / "exit"
            if code_file.exists():
                if out.exists() and out.stat().st_size > pos:
                    continue
                if buf:
                    on_line(buf.decode(errors="replace"))
                return int(code_file.read_text().strip())
            state = _read_state(root) or {}
            started = (job / "started").exists()
            alive = _alive(state.get("pid"))
            if not started and (not alive or state.get("state") in ("stopped", "down")):
                if cancelled_at is not None:
                    return 130
                restarts += 1
                if restarts > 2:
                    raise BackendError("The worker stopped before it picked up the task, and restarting it failed")
                on_line("The worker went idle just as the task arrived; starting it again")
                self._spawn(pool, cluster, image_python(pool), on_line, cancel)
            elif started and not alive:
                raise BackendError("The worker process died while running the task")
            time.sleep(0.15)

    def stop(self, pool: dict[str, Any], cluster: dict[str, Any], on_line: LogFn) -> None:
        self._halt(cluster, "stop", on_line)

    def down(self, pool: dict[str, Any], cluster: dict[str, Any], on_line: LogFn) -> None:
        self._halt(cluster, "down", on_line)
        shutil.rmtree(cluster_dir(cluster), ignore_errors=True)
        on_line("Cluster directory removed")

    @staticmethod
    def _halt(cluster: dict[str, Any], how: str, on_line: LogFn) -> None:
        root = cluster_dir(cluster)
        state = _read_state(root)
        pid = (state or {}).get("pid")
        if not _alive(pid):
            return
        (root / "control").mkdir(exist_ok=True)
        (root / "control" / how).write_text("")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and _alive(pid):
            time.sleep(0.1)
        if _alive(pid):
            on_line("The worker did not exit in time; terminating it")
            os.kill(pid, signal.SIGKILL)
        else:
            on_line(f"Worker process {pid} exited")


BACKEND = LocalBackend()
