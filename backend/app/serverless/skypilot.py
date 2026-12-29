# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SkyPilot backend: serverless clusters on AWS, Google Cloud, Azure and DigitalOcean from stored cloud connections.

SkyPilot (`sky`, a uv tool) is driven as a subprocess and through its own Python (worker/skybridge.py). Each cloud
connection gets an isolated environment: HOME, SkyPilot state (~/.sky), its ssh keys and its API server port all live under
data_dir("serverless","sky",<connection id>), so the real ~/.sky, ~/.ssh and ~/.aws are never read or written.
Credentials are written from the encrypted connection for the duration of each call and removed (see credentials.py).

Lifecycle mapping
  cold start   sky launch -c <cluster> -i <idle> [--down] <provision task>        (INIT -> UP)
  warm start   sky start -y <cluster> -i <idle> [--down]                           (STOPPED -> UP)
  run          sky exec <cluster> <task yaml>   workdir = the task bundle, output streamed back, exit code = task outcome
  idle         SkyPilot's own autostop on the cluster (-i minutes, stop or down); nothing here has to be running
  stop / down  sky stop -y / sky down -y
  cancel       sky cancel <cluster> <job id> -y
"""
import functools
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import yaml

from app.cloud import vault
from app.paths import data_dir
from app.serverless import bundle as bundles
from app.paths import port
from app.serverless.base import SKY_CLOUD, Backend, BackendError, Cancelled, LogFn, cfg
from app.serverless.credentials import CredentialError, credentials
from app.stores import cloud as cloud_store
from app.stores import serverless as store
from app.subprocess_env import scrubbed

PORT_RANGE = (port("skypilot", 46600), port("skypilot", 46900))
LAUNCH_TIMEOUT = 45 * 60
JOB_ID = re.compile(r"(?:Job submitted, ID|Job ID):?\s*(\d+)")
RAY_PREFIX = re.compile(r"^\((?:[^)]*pid=\d+[^)]*)\)\s?")
BRIDGE = bundles.WORKER_DIR / "skybridge.py"
_last_use: dict[str, float] = {}

SETUP = r"""set -e
export PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null 2>&1; then pip3 install --user -q uv || python3 -m pip install --user -q uv; fi
if [ ! -x "$HOME/lakehouse-venv/bin/python" ]; then uv venv --python {python} "$HOME/lakehouse-venv"; fi
uv pip install --python "$HOME/lakehouse-venv/bin/python" {packages}
mkdir -p "$HOME/.lakehouse"
{extra}
"""


# ---------------------------------------------------------------- the sky tool

def sky_binary() -> Path | None:
    found = os.environ.get("LAKEHOUSE_SKY_BIN") or shutil.which("sky") or str(Path.home() / ".local" / "bin" / "sky")
    path = Path(found)
    return path if path.exists() else None


def tool_bin() -> Path:
    sky = sky_binary()
    if sky is None:
        raise BackendError("SkyPilot is not installed. Install it with `uv tool install \"skypilot[aws,gcp,azure]\"`.")
    return sky.resolve().parent


def tool_python() -> Path:
    return tool_bin() / "python"


@functools.cache
def version() -> str | None:
    sky = sky_binary()
    if sky is None:
        return None
    with tempfile.TemporaryDirectory() as home:  # --version must not create ~/.sky in the real home
        r = subprocess.run([str(sky), "--version"], capture_output=True, text=True, timeout=60, env=scrubbed({"HOME": home}))
    return r.stdout.strip() or None


# ---------------------------------------------------------------- isolated environments

class Env:
    """One connection's SkyPilot environment."""

    def __init__(self, connection_id: str):
        self.connection_id = connection_id
        self.base = data_dir("serverless", "sky", connection_id)
        self.base.chmod(0o700)
        self.home = self.base / "home"
        self.home.mkdir(exist_ok=True, mode=0o700)
        self.port = store.env_port(connection_id, *PORT_RANGE, _port_free)

    def vars(self) -> dict[str, str]:
        path = os.pathsep.join([str(tool_bin()), "/usr/local/bin", "/usr/bin", "/bin", "/opt/homebrew/bin", "/usr/sbin", "/sbin"])
        return {"HOME": str(self.home), "PATH": path, "SKYPILOT_API_SERVER_LOCAL_PORT": str(self.port), "SKYPILOT_DISABLE_USAGE_COLLECTION": "1",
                "NO_COLOR": "1", "TERM": "dumb", "LANG": "en_US.UTF-8", "PYTHONUNBUFFERED": "1", "USER": os.environ.get("USER", "lakehouse")}


def _port_free(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def run(env: Env, args: list[str], on_line: LogFn | None = None, cancel: threading.Event | None = None, timeout: float | None = None,
        secrets: tuple[dict[str, Any], ...] = ()) -> tuple[int, list[str]]:
    """Run a sky command in an environment. Streams lines to on_line, returns (exit code, all lines). Secrets are scrubbed from every line."""
    sky = sky_binary()
    if sky is None:
        raise BackendError("SkyPilot is not installed")
    _last_use[env.connection_id] = time.monotonic()
    proc = subprocess.Popen([str(sky), *args], env=env.vars(), cwd=env.base, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            text=True, errors="replace", start_new_session=True)
    assert proc.stdout is not None
    lines: list[str] = []
    deadline = time.monotonic() + timeout if timeout else None
    watcher_done = threading.Event()

    def watch() -> None:
        while not watcher_done.wait(0.5):
            if (cancel is not None and cancel.is_set()) or (deadline is not None and time.monotonic() > deadline):
                try:
                    os.killpg(proc.pid, signal.SIGINT)
                except ProcessLookupError:
                    return
                if watcher_done.wait(8):
                    return
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                return

    threading.Thread(target=watch, daemon=True).start()
    try:
        for raw in proc.stdout:
            line = vault.redact(bundles.ANSI.sub("", raw.rstrip("\n")), *secrets)
            lines.append(line)
            if on_line:
                on_line(line)
    finally:
        watcher_done.set()
    code = proc.wait()
    _last_use[env.connection_id] = time.monotonic()
    return code, lines


def bridge(env: Env, *args: str, timeout: float = 120) -> Any:
    r = subprocess.run([str(tool_python()), str(BRIDGE), *args], env=env.vars(), capture_output=True, text=True, timeout=timeout, cwd=env.base)
    for line in reversed((r.stdout or "").splitlines()):
        if line[:1] in "{[":
            out = json.loads(line)
            if isinstance(out, dict) and "error" in out:
                raise BackendError(out["error"])
            return out
    raise BackendError(f"SkyPilot bridge returned nothing: {(r.stderr or r.stdout).strip()[-300:]}")


def stop_idle_servers(idle_seconds: float = 600) -> None:
    """Stop SkyPilot API servers nobody has used for a while. Clusters keep autostopping on their own."""
    for connection_id, seen in list(_last_use.items()):
        if time.monotonic() - seen < idle_seconds:
            continue
        if any(c["state"] == "INIT" for c in _clusters_of(connection_id)):
            continue
        try:
            run(Env(connection_id), ["api", "stop"], timeout=60)
        except (OSError, BackendError):
            pass
        _last_use.pop(connection_id, None)


def _clusters_of(connection_id: str) -> list[dict[str, Any]]:
    pools = {p["id"] for p in store.pools_for_connection(connection_id)}
    return [c for c in store.list_clusters() if c["pool_id"] in pools]


# ---------------------------------------------------------------- resources and tasks

def connection(pool: dict[str, Any]) -> dict[str, Any]:
    if not pool["connection_id"]:
        raise BackendError("This pool has no cloud connection")
    try:
        return cloud_store.get_connection(pool["connection_id"])
    except Exception as e:  # noqa: BLE001 - NotFound from the store
        raise BackendError("The cloud connection this pool uses no longer exists") from e


def default_region(conn: dict[str, Any]) -> str | None:
    c = conn["config"]
    if conn["provider"] == "aws":
        return c.get("region") or "us-east-1"
    if conn["provider"] == "gcp":
        zone = c.get("zone") or ""
        return zone.rsplit("-", 1)[0] if zone.count("-") >= 2 else None
    if conn["provider"] == "azure":
        return c.get("location")
    return None


def resource_spec(pool: dict[str, Any], conn: dict[str, Any]) -> dict[str, Any]:
    c = cfg(pool)
    cloud = SKY_CLOUD[pool["kind"]]
    region = c["region"] or default_region(conn)
    spec: dict[str, Any] = {"infra": f"{cloud}/{region}" if region else cloud, "disk_size": int(c["disk_gb"]), "use_spot": bool(c["spot"])}
    if c["instance_type"]:
        spec["instance_type"] = c["instance_type"]
    else:
        if c["cpus"]:
            spec["cpus"] = str(c["cpus"])
        if c["memory"]:
            spec["memory"] = str(c["memory"])
    if c["accelerators"]:
        spec["accelerators"] = c["accelerators"]
    if c["image"]:
        spec["image_id"] = c["image"]
    return spec


def setup_script(pool: dict[str, Any]) -> str:
    c = cfg(pool)
    from app.serverless.local import _packages, _python_version

    return SETUP.format(python=_python_version(pool), packages=" ".join(f"'{p}'" for p in _packages(pool)), extra=c["setup"] or "")


def provision_task(pool: dict[str, Any], conn: dict[str, Any], name: str) -> dict[str, Any]:
    return {"name": name, "resources": resource_spec(pool, conn), "setup": setup_script(pool), "run": "echo 'Lakehouse worker ready'"}


def run_task_yaml(run_id: int, bundle: Path) -> dict[str, Any]:
    return {"name": f"lh-run-{run_id}", "workdir": str(bundle), "run": '"$HOME/lakehouse-venv/bin/python" lh_runner .'}


def task_yaml_for(pool: dict[str, Any], run_id: int | None = None, bundle: Path | None = None, cluster_name: str = "lh-preview") -> str:
    """The SkyPilot task YAML the pool would launch (provision task), or the run task when a bundle is given."""
    conn = connection(pool)
    doc = run_task_yaml(run_id or 0, bundle or Path("<bundle>")) if bundle is not None else provision_task(pool, conn, cluster_name)
    return yaml.safe_dump(doc, sort_keys=False)


def _autostop_args(pool: dict[str, Any]) -> list[str]:
    c = cfg(pool)
    args = ["-i", str(max(1, int(c["idle_minutes"])))]
    if c["idle_action"] == "down" or c["spot"]:
        args.append("--down")
    return args


def _tail(lines: list[str], n: int = 6) -> str:
    useful = [ln for ln in lines if ln.strip()]
    return " | ".join(useful[-n:])


# ---------------------------------------------------------------- backend

class SkyBackend(Backend):
    kind = "skypilot"

    def estimate(self, pool: dict[str, Any]) -> dict[str, Any]:
        conn = connection(pool)
        out = bridge(Env(pool["connection_id"]), "estimate", json.dumps(resource_spec(pool, conn)))
        label = out["instance_type"] + (f" with {', '.join(f'{k}:{v}' for k, v in out['accelerators'].items())}" if out.get("accelerators") else "")
        return {"hourly_cost": out["hourly_cost"], "instance": f"{out['cloud']} {out['region'] or ''} {label}".replace("  ", " ").strip(), "note": None,
                "vcpus": out.get("vcpus"), "memory_gb": out.get("memory_gb")}

    def check(self, pool: dict[str, Any]) -> dict[str, Any]:
        """`sky check` for the pool's cloud with this connection's credentials: {"enabled": bool, "reason": str|None}."""
        env = Env(pool["connection_id"])
        cloud = SKY_CLOUD[pool["kind"]]
        with credentials(pool["connection_id"], env.home):
            code, lines = run(env, ["check", cloud], timeout=240, secrets=self._secrets(pool))
        text = "\n".join(lines)
        m = re.search(rf"^\s*{re.escape(cloud)}[^:\n]*:\s*(enabled|disabled)", text, re.I | re.M)
        if m and m.group(1).lower() == "enabled":
            return {"enabled": True, "reason": None}
        reason = re.search(r"Reason[^\n]*\n?(.*?)(?:\n\S|\n\n|$)", text, re.S)
        return {"enabled": False, "reason": (reason.group(0).strip() if reason else text.strip())[-800:]}

    @staticmethod
    def _secrets(pool: dict[str, Any]) -> tuple[dict[str, Any], ...]:
        return (cloud_store.secret_values(pool["connection_id"]),) if pool["connection_id"] else ()

    def plan(self, pool: dict[str, Any], cluster_name: str = "lh-plan") -> dict[str, Any]:
        """`sky launch --dryrun`: the optimizer's plan for the provision task. Needs credentials that pass `sky check`."""
        conn = connection(pool)
        env = Env(pool["connection_id"])
        with tempfile.TemporaryDirectory(dir=env.base) as tmp:
            path = Path(tmp) / "task.yaml"
            path.write_text(yaml.safe_dump(provision_task(pool, conn, cluster_name), sort_keys=False))
            with credentials(pool["connection_id"], env.home):
                code, lines = run(env, ["launch", "--dryrun", "-c", cluster_name, str(path), "-y"], timeout=300, secrets=self._secrets(pool))
        return {"ok": code == 0 and any("Dryrun finished" in ln for ln in lines), "exit_code": code, "output": "\n".join(lines)[-6000:]}

    def provision(self, pool: dict[str, Any], cluster: dict[str, Any], on_line: LogFn, cancel: threading.Event) -> dict[str, Any]:
        conn = connection(pool)
        env = Env(pool["connection_id"])
        secrets = self._secrets(pool)
        name = cluster["name"]
        existing = cluster["state"] == "STOPPED"
        try:
            with credentials(pool["connection_id"], env.home):
                if existing:
                    on_line(f"Starting stopped cluster {name} (warm start, disk kept)")
                    code, lines = run(env, ["start", "-y", name, *_autostop_args(pool)], on_line, cancel, LAUNCH_TIMEOUT, secrets)
                else:
                    on_line(f"Launching cluster {name} on {resource_spec(pool, conn)['infra']}")
                    with tempfile.TemporaryDirectory(dir=env.base) as tmp:
                        path = Path(tmp) / "provision.yaml"
                        path.write_text(yaml.safe_dump(provision_task(pool, conn, f"lh-provision-{name}"), sort_keys=False))
                        code, lines = run(env, ["launch", "-y", "-c", name, *_autostop_args(pool), str(path)], on_line, cancel, LAUNCH_TIMEOUT, secrets)
                if cancel.is_set():
                    self._cleanup_failed(env, name, secrets, on_line)
                    raise Cancelled()
                if code != 0:
                    self._cleanup_failed(env, name, secrets, on_line)
                    raise BackendError(f"sky {'start' if existing else 'launch'} failed (exit {code}): {_tail(lines)}")
        except CredentialError as e:
            raise BackendError(str(e)) from e
        return {"meta_update": {"sky_cluster": name, "infra": resource_spec(pool, conn)["infra"], "connection_id": pool["connection_id"]}}

    @staticmethod
    def _cleanup_failed(env: Env, name: str, secrets: tuple[dict[str, Any], ...], on_line: LogFn) -> None:
        on_line(f"Removing the partially provisioned cluster {name} so nothing keeps billing")
        run(env, ["down", "-y", name], on_line, None, 600, secrets)

    def refresh(self, pool: dict[str, Any], cluster: dict[str, Any]) -> tuple[str, str | None]:
        env = Env(pool["connection_id"])
        try:
            with credentials(pool["connection_id"], env.home):
                rows = bridge(env, "status-refresh", cluster["name"], timeout=180)
        except (CredentialError, BackendError) as e:
            return cluster["state"], f"state not refreshed: {e}"
        if not rows:
            return "DOWN", "SkyPilot has no record of this cluster"
        status = rows[0]["status"]
        return ("UP" if status == "UP" else "STOPPED" if status == "STOPPED" else "INIT"), None

    def execute(self, pool: dict[str, Any], cluster: dict[str, Any], run_id: int, bundle: Any, on_line: LogFn, cancel: threading.Event) -> int:
        env = Env(pool["connection_id"])
        secrets = self._secrets(pool)
        name = cluster["name"]
        job: list[str] = []

        def relay(line: str) -> None:
            if (m := JOB_ID.search(line)) and not job:
                job.append(m.group(1))
                store.update_run(run_id, remote_id=m.group(1))
            on_line(RAY_PREFIX.sub("", line))

        with tempfile.TemporaryDirectory(dir=env.base) as tmp:
            path = Path(tmp) / "run.yaml"
            path.write_text(yaml.safe_dump(run_task_yaml(run_id, Path(bundle)), sort_keys=False))
            try:
                with credentials(pool["connection_id"], env.home):
                    stop_watch = threading.Event()

                    def canceller() -> None:
                        while not stop_watch.wait(0.5):
                            if cancel.is_set() and job:  # the job id appears once SkyPilot has queued the task
                                run(env, ["cancel", name, job[0], "-y"], None, None, 120, secrets)
                                return

                    threading.Thread(target=canceller, daemon=True).start()
                    try:
                        code, _ = run(env, ["exec", name, str(path)], relay, None, None, secrets)
                    finally:
                        stop_watch.set()
            except CredentialError as e:
                raise BackendError(str(e)) from e
        if cancel.is_set():
            return 130
        return code

    def stop(self, pool: dict[str, Any], cluster: dict[str, Any], on_line: LogFn) -> None:
        self._simple(pool, cluster, "stop", on_line)

    def down(self, pool: dict[str, Any], cluster: dict[str, Any], on_line: LogFn) -> None:
        self._simple(pool, cluster, "down", on_line)

    def _simple(self, pool: dict[str, Any], cluster: dict[str, Any], verb: str, on_line: LogFn) -> None:
        env = Env(pool["connection_id"])
        try:
            with credentials(pool["connection_id"], env.home):
                code, lines = run(env, [verb, "-y", cluster["name"]], on_line, None, 900, self._secrets(pool))
        except CredentialError as e:
            raise BackendError(str(e)) from e
        if code != 0:
            raise BackendError(f"sky {verb} failed (exit {code}): {_tail(lines)}")


BACKEND = SkyBackend()
