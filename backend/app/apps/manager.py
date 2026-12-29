# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Process manager for hosted apps.

Every app is started through `app.sandbox.launch`, listening on 127.0.0.1 on a port from 8600-8699, with its output in backend/data/apps/<id>/app.log.

With the sandbox helper installed (Linux), an app runs in a systemd unit: its own directory is the only place it can write, it sees the system and a
private /tmp but not the server's data, it may bind only its own port, and the helper enforces memory, task and CPU limits. The helper stops a unit when
the API's connection to it closes, so a sandboxed app never outlives the API: after an API restart it is shown as stopped, with a line in its log, and
is started again by a person. The platform copies the unit's output into app.log (masking secret values on the way).

Without the helper (macOS, or `best_effort`) an app runs as `python runner.py <owner> -- <app command>` in its own session (own process group), as before,
with its output appended to app.log by the process itself.

Lifecycle guarantees:
- stop() signals the whole process group (or unit), escalating from SIGTERM to SIGKILL.
- The owner is the process that must outlive the apps. Normally that is the API process. Under `uvicorn --reload`
  the serving worker is replaced on every code change, so the owner is the long-lived reloader (the worker's
  multiprocessing parent). Apps run by the local runner survive worker restarts and the new worker adopts them in startup().
- When the owner dies, every runner notices within about half a second and tears its app down, even after SIGKILL (a sandbox unit is stopped by the
  helper when the API's connection closes).
- When the owner is this very process, an atexit hook stops the apps it owns on the way out.
- Several API instances may share one data directory: startup() only cleans up apps whose owner is dead and
  an exiting instance only stops apps it owns.
"""
import atexit
import multiprocessing
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from app import diagnostics, sandbox, secrets_manager, workers
from app.apps import git_source, templates
from app.apps import requirements as app_requirements
from app.apps import resources as app_resources
from app.auth import tokens as auth_tokens
from app.env import runtime as env_runtime
from app.governance import context as governance
from app.paths import data_dir, env_slug, port_range
from app.sandbox import packages, policy, workspace
from app.sandbox.packages import envs as pkg_envs
from app.stores import apps as store

DATA_DIR = data_dir("apps")
RUNNER = Path(__file__).resolve().parent / "runner.py"
PORT_RANGE = port_range("apps", 8600, 8700)
LOG_NAME = "app.log"
MAX_LOG_BYTES = 5 * 1024 * 1024  # a log larger than this is emptied when the app starts
LIVE_LOG_BYTES = 50 * 1024 * 1024  # a log larger than this is emptied while the app runs, so an app that logs without end cannot fill the disk
STOP_GRACE_SECONDS = 8.0
ACTIVE = ("starting", "running")
DEPLOY_WAIT_SECONDS = 45
STARTUP_TIMEOUT_SECONDS = 120  # an app that has not answered by then is stopped and shown as crashed
MAX_RUNNING_APPS = int(os.environ.get("LAKEHOUSE_APPS_MAX_RUNNING", "20"))  # running app processes per environment (the port range allows 100)


class AppError(Exception):
    status = 400


class NotFound(AppError):
    status = 404


class Conflict(AppError):
    status = 409


class SandboxUnavailable(AppError):
    status = 503


def app_dir(app_id: str) -> Path:
    return DATA_DIR / app_id


def proxy_prefix(app_id: str) -> str:
    return f"/api/apps/{app_id}/proxy"


def _owner_pid() -> int:
    parent = multiprocessing.parent_process()
    return parent.pid if parent is not None and parent.pid else os.getpid()


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _is_runner_of(pid: int, app_id: str) -> bool:
    """True when pid is a live runner for this app (guards against signalling a recycled pid)."""
    try:
        out = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return str(RUNNER) in out and f"/apps/{app_id}/" in out


def _port_free(port: int) -> bool:
    """True when nothing listens on the port. SO_REUSEADDR (as the apps' own servers set it) ignores sockets lingering in TIME_WAIT,
    so a restarted app keeps its port instead of walking up the range."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _whole_characters(data: bytes) -> bytes:
    """`data` without a UTF-8 character cut off at its end: those bytes belong to the next read of a log that is still being written."""
    for back in range(1, min(4, len(data)) + 1):
        lead = data[-back]
        if lead & 0xC0 == 0x80:
            continue  # a continuation byte: keep looking for the character it belongs to
        length = 1 if lead < 0x80 else 2 if lead >> 5 == 0b110 else 3 if lead >> 4 == 0b1110 else 4 if lead >> 3 == 0b11110 else 1
        return data if back >= length else data[:-back]
    return data


def _probe(app: dict[str, Any]) -> bool:
    """Readiness check: Streamlit's health endpoint must say ok; any other app is ready once it answers HTTP."""
    port = app["port"]
    if app["kind"] == "streamlit":
        url = f"http://127.0.0.1:{port}{proxy_prefix(app['id'])}/_stcore/health"
    else:
        url = f"http://127.0.0.1:{port}/"
    try:
        with urllib.request.urlopen(url, timeout=1.5) as r:
            return r.status == 200 if app["kind"] == "streamlit" else True
    except urllib.error.HTTPError:
        return app["kind"] != "streamlit"
    except (OSError, ValueError):
        return False


class AppManager:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._procs: dict[str, sandbox.Handle] = {}  # a run this process started: a local runner handle or a sandbox unit
        self._stopping: set[str] = set()
        self._redactors: dict[str, secrets_manager.Redactor] = {}  # app id -> the secret values its env was started with, masked in its log views
        self._deploying: set[str] = set()
        self._started = False
        self.owner_pid = _owner_pid()

    # ----- views -----

    def view(self, app: dict[str, Any]) -> dict[str, Any]:
        active = app["status"] in ACTIVE
        started = app["started_at"]
        deployments = store.list_deployments(app["id"])
        return {
            "id": app["id"], "name": app["name"], "template": app["template"], "kind": app["kind"],
            "description": app["description"], "created_by": app["created_by"], "starred": bool(app["starred"]),
            "status": app["status"], "port": app["port"] if active else None,
            "pid": app["pid"] if active else None, "exit_code": app["exit_code"],
            "created_at": app["created_at"], "updated_at": app["updated_at"], "started_at": started,
            "uptime_seconds": max(0, int(time.time() - started / 1000)) if active and started else None,
            "proxy_path": proxy_prefix(app["id"]) + "/",
            "direct_url": (f"http://127.0.0.1:{app['port']}" + (proxy_prefix(app["id"]) + "/" if app["kind"] == "streamlit" else "/"))
            if active and app["port"] else None,
            "directory": str(app_dir(app["id"])),
            "sandboxed": (handle.unit is not None) if active and (handle := self._procs.get(app["id"])) is not None else None,  # None: not running, or adopted from before a restart
            "git": {"url": git_source.redact_url(app["git_url"]), "provider": app["git_provider"], "ref": app["git_ref"], "ref_type": app["git_ref_type"],
                    "path": app["git_path"], "commit": app["git_commit"]} if app["git_url"] else None,
            "resources": store.get_resources(app["id"]),
            "last_deployment": deployments[0] if deployments else None,
        }

    def require(self, app_id: str) -> dict[str, Any]:
        app = store.get(app_id)
        if not app:
            raise NotFound(f"App {app_id} not found")
        return app

    # ----- creation and deletion -----

    def create(self, name: str, template_id: str | None, *, kind: str | None = None, description: str = "",
               git: dict[str, Any] | None = None, resources: list[dict[str, Any]] | None = None,
               created_by: str = "me") -> dict[str, Any]:
        """Create an app from a template, or a custom app (template_id None) of the given framework kind."""
        if template_id:
            tpl = templates.get(template_id)
            if not tpl:
                raise AppError(f"Unknown template '{template_id}'")
            kind, source_template, label = tpl["kind"], tpl["id"], tpl["id"]
        else:
            if kind not in templates.BLANK:
                raise AppError(f"Framework must be one of {', '.join(templates.BLANK)}")
            source_template, label = templates.BLANK[kind], "custom"
        try:
            stored_resources = app_resources.normalize(resources or [])
            if git and git.get("url"):
                git_source.validate(git["url"], git.get("ref"), git.get("ref_type"), git.get("path"))
            else:
                git = None
        except (app_resources.ResourceError, git_source.GitError) as e:
            raise AppError(str(e)) from None
        try:
            app = store.create(name, label, kind, description=description, created_by=created_by, git=git)  # type: ignore[arg-type]
        except store.AppNameTaken:
            raise Conflict(f"An app named '{name}' already exists") from None
        directory = app_dir(app["id"])
        try:
            if git:
                directory.mkdir(parents=True, exist_ok=False)
                commit = git_source.fetch(git["url"], git.get("ref"), git.get("ref_type"), git.get("path"), directory)
                if not (directory / "lakehouse.py").exists():
                    shutil.copy2(templates.SHARED_DIR / "lakehouse.py", directory / "lakehouse.py")
                store.update(app["id"], git_commit=commit)
            else:
                templates.materialize(source_template, directory)
            store.set_resources(app["id"], stored_resources)
        except git_source.GitError as e:
            shutil.rmtree(directory, ignore_errors=True)
            store.delete(app["id"])
            raise AppError(str(e)) from None
        except Exception:
            shutil.rmtree(directory, ignore_errors=True)
            store.delete(app["id"])
            raise
        return store.get(app["id"])  # type: ignore[return-value]

    def deploy(self, app_id: str, api_url: str, principal: dict[str, Any] | None = None) -> dict[str, Any]:
        """Publish the current source: pull the repository when the app has one, then (re)start the process and wait for it."""
        app = self.require(app_id)
        with self._lock:
            if app_id in self._deploying:
                raise Conflict("A deployment of this app is already in progress")
            self._deploying.add(app_id)
        try:
            return self._deploy(app, api_url, principal)
        finally:
            with self._lock:
                self._deploying.discard(app_id)

    def _deploy(self, app: dict[str, Any], api_url: str, principal: dict[str, Any] | None) -> dict[str, Any]:
        app_id = app["id"]
        dep = store.add_deployment(app_id, "git" if app["git_url"] else "workspace")
        commit = None
        try:
            if app["git_url"]:
                commit = git_source.fetch(app["git_url"], app["git_ref"], app["git_ref_type"], app["git_path"], app_dir(app_id))
                store.update(app_id, git_commit=commit)
            self.restart(app_id, api_url, principal)
            deadline = time.monotonic() + DEPLOY_WAIT_SECONDS
            while time.monotonic() < deadline:
                current = self.require(app_id)
                if current["status"] == "running":
                    break
                if current["status"] in ("crashed", "stopped"):
                    code = current["exit_code"]
                    raise AppError("The app exited" + ("" if code is None else f" with code {code}") + ", see the Logs tab")
                time.sleep(0.4)
            else:
                self._give_up(app_id, f"did not answer within {DEPLOY_WAIT_SECONDS} seconds of the deployment")
                raise AppError(f"The app did not answer within {DEPLOY_WAIT_SECONDS} seconds, see the Logs tab")
        except git_source.GitError as e:
            store.finish_deployment(dep["id"], "failed", commit, str(e))
            raise AppError(str(e)) from None
        except Exception as e:
            store.finish_deployment(dep["id"], "failed", commit, str(e))
            raise
        store.finish_deployment(dep["id"], "succeeded", commit)
        return self.require(app_id)

    def _give_up(self, app_id: str, why: str, started_at: int | None = None) -> None:
        """Stop an app that never became ready and show it as crashed, so it does not sit in `starting` for ever.
        `started_at` guards a caller working from an old snapshot: nothing happens when the app has been restarted since."""
        with self._lock:
            current = store.get(app_id)
            if not current or current["status"] != "starting" or (started_at is not None and current["started_at"] != started_at):
                return
            self.stop(app_id)
            self._log_line(app_id, f"--- stopped by Lakehouse Studio: the app {why} ---\n")
            store.update(app_id, status="crashed")

    def delete(self, app_id: str) -> None:
        self.require(app_id)
        self.stop(app_id)
        sandbox.remove_tree(app_dir(app_id))
        store.delete(app_id)

    # ----- process control -----

    def _install_requirements(self, app: dict[str, Any], principal: dict[str, Any] | None) -> "pkg_envs.Env | None":
        """Install the app's requirements.txt (see requirements.py) before its process starts. pip's output goes to the app log; a failure raises an AppError with pip's plain
        message, which fails the deployment."""
        app_id = app["id"]
        if not (app_dir(app_id) / app_requirements.FILE).exists() and not (app_dir(app_id) / app_requirements.FILE).is_symlink():
            pkg_envs.release(app_requirements.holder(app_id))
            return None
        try:
            return app_requirements.prepare(app_id, app_dir(app_id), principal or governance.current_principal(), lambda text: self._log_line(app_id, text))
        except (packages.PackageError, packages.RequirementError, sandbox.SandboxError) as e:
            self._log_line(app_id, f"--- {app_requirements.FILE}: {e} ---\n")
            raise AppError(f"{app_requirements.FILE} could not be installed: {e}") from None

    def start(self, app_id: str, api_url: str, principal: dict[str, Any] | None = None) -> dict[str, Any]:
        workers.require_primary("starting a hosted app")
        current = self.require(app_id)
        req_env = None
        if not (current["status"] in ACTIVE and self._alive(current)):
            req_env = self._install_requirements(current, principal)  # outside the lock: a first install can take minutes and must not block other apps
        with self._lock:
            app = self.require(app_id)
            if app["status"] in ACTIVE and self._alive(app):
                return app
            res = sandbox.resolve()
            if res.state == "refused":
                raise SandboxUnavailable(str(sandbox.refusal(res)))
            directory = app_dir(app_id)
            templates.upgrade_helper(directory)
            if not (directory / "app.py").is_file():
                raise AppError("app.py is missing from the app's source, add it in the Source tab")
            running = sum(1 for a in store.list_all() if a["id"] != app_id and a["status"] in ACTIVE)
            if running >= MAX_RUNNING_APPS:
                raise AppError(f"This environment already runs {running} apps, the limit is {MAX_RUNNING_APPS}. Stop an app first.")
            port = self._allocate_port(app_id, app["port"])
            log_path = directory / LOG_NAME
            try:  # a log that grew past the cap is emptied, through the descriptor so a planted symlink is never followed
                fd = workspace.open_regular(log_path, os.O_WRONLY | os.O_CREAT)
                with os.fdopen(fd, "r+b") as f:
                    if os.fstat(f.fileno()).st_size > MAX_LOG_BYTES:
                        os.ftruncate(f.fileno(), 0)
            except OSError:
                pass
            try:  # the app's own variables may hold {{secrets/...}}: resolved now, for whoever starts it, and never stored
                app_env = secrets_manager.resolve(store.get_env(app_id), principal or governance.current_principal(), f"app {app['name']}",
                                                  self._redactors.setdefault(app_id, secrets_manager.Redactor()))
            except secrets_manager.ResolutionError as e:
                raise AppError(str(e)) from None
            env = policy.app_env(sandboxed=res.sandboxed, home=directory, layers=[
                env_runtime.injected_variables(), app_env, app_resources.env_for(store.get_resources(app_id)),
                {
                    "PYTHONUNBUFFERED": "1",
                    "LAKEHOUSE_API_URL": api_url,
                    "LAKEHOUSE_APP_ID": app_id,
                    "LAKEHOUSE_APP_TOKEN": auth_tokens.app_token(app_id, env_slug()),
                    "LAKEHOUSE_APP_NAME": app["name"],
                    "LAKEHOUSE_APP_PORT": str(port),
                    "LAKEHOUSE_BASE_PATH": proxy_prefix(app_id),
                }, *([{"PYTHONPATH": str(req_env.site)}] if req_env else [])])
            cmd = self._command(app, port)
            if res.sandboxed:
                sandbox.prepare_workspace(directory)
            argv = cmd if res.sandboxed else [sys.executable, str(RUNNER), str(self.owner_pid), "--", *cmd]
            spec = policy.app_spec(workspace.run_layout("app", app_id), res, argv=argv, env=env, port=port, ro_extra=[req_env.site] if req_env else [])
            where = "in a sandbox, and it stops when the server restarts" if res.sandboxed else "unsandboxed"
            self._log_line(app_id, f"\n--- starting {app['name']} on 127.0.0.1:{port} at {time.strftime('%Y-%m-%d %H:%M:%S')} ({where}) ---\n")
            handle = sandbox.launch(spec, log_path=log_path, resolution=res)
            self._procs[app_id] = handle
            self._stopping.discard(app_id)
            if handle.stdout is not None:
                threading.Thread(target=self._pump_log, args=(app_id, handle), daemon=True, name=f"app-log-{app_id}").start()
            return store.update(app_id, status="starting", port=port, pid=handle.pid if sandbox.unsandboxed(handle) else None, owner_pid=self.owner_pid,
                                started_at=int(time.time() * 1000), exit_code=None)  # type: ignore[return-value]

    def stop(self, app_id: str) -> dict[str, Any]:
        workers.require_primary("stopping a hosted app")
        with self._lock:
            app = self.require(app_id)
            pid = app["pid"]
            if app["status"] in ACTIVE and (pid or app_id in self._procs):
                self._stopping.add(app_id)
                self._terminate_group(pid, app_id)
                self._finish(app_id)
                self._stopping.discard(app_id)
            pkg_envs.release(app_requirements.holder(app_id))  # the app no longer uses its package environment: the cache may evict it
            return store.update(app_id, status="stopped", pid=None, owner_pid=None, started_at=None,
                                exit_code=None)  # type: ignore[return-value]

    def restart(self, app_id: str, api_url: str, principal: dict[str, Any] | None = None) -> dict[str, Any]:
        self.stop(app_id)
        return self.start(app_id, api_url, principal)

    def _terminate_group(self, pid: int | None, app_id: str) -> None:
        handle = self._procs.get(app_id)
        if handle is not None and handle.unit is not None:  # a sandbox unit: the helper signals everything in it
            for act, wait in ((handle.terminate, STOP_GRACE_SECONDS), (handle.kill, 3.0)):
                act()
                deadline = time.monotonic() + wait
                while time.monotonic() < deadline:
                    if handle.poll() is not None:
                        return
                    time.sleep(0.1)
            return
        if pid is None or (handle is None and not _is_runner_of(pid, app_id)):
            return  # the pid is gone or was recycled by something else
        for sig, wait in ((signal.SIGTERM, STOP_GRACE_SECONDS), (signal.SIGKILL, 3.0)):
            try:
                os.killpg(pid, sig)
            except ProcessLookupError:
                pass
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline:
                if handle is not None:
                    if handle.poll() is not None:
                        return
                elif not _pid_alive(pid):
                    return
                time.sleep(0.1)

    def _command(self, app: dict[str, Any], port: int) -> list[str]:
        prefix = proxy_prefix(app["id"])
        if app["kind"] == "streamlit":
            return [sys.executable, "-m", "streamlit", "run", "app.py",
                    "--server.port", str(port), "--server.address", "127.0.0.1", "--server.headless", "true",
                    "--server.baseUrlPath", prefix.lstrip("/"), "--server.runOnSave", "true",
                    "--browser.gatherUsageStats", "false", "--client.toolbarMode", "minimal", "--theme.base", "dark"]
        if app["kind"] == "flask":
            return [sys.executable, "-m", "flask", "--app", "app", "run", "--host", "127.0.0.1", "--port", str(port), "--no-reload"]
        return [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(port),
                "--root-path", prefix, "--no-access-log"]

    def _allocate_port(self, app_id: str, preferred: int | None) -> int:
        taken = {a["port"] for a in store.list_all() if a["id"] != app_id and a["status"] in ACTIVE and a["port"]}
        candidates = ([preferred] if preferred in PORT_RANGE else []) + list(PORT_RANGE)
        for port in candidates:
            if port not in taken and _port_free(port):
                return port
        raise AppError(f"No free port in {PORT_RANGE.start}-{PORT_RANGE.stop - 1}, stop another app first")

    # ----- logs -----

    def logs(self, app_id: str, tail: int = 500, offset: int | None = None) -> dict[str, Any]:
        """The app's log. Values its env's secret references resolved to are masked here; the file itself is written by the app process and is not."""
        self.require(app_id)
        out = self._read_log(app_id, tail, offset)
        redactor = self._redactors.get(app_id)
        return {**out, "text": redactor.mask(out["text"])} if redactor else out

    def _read_log(self, app_id: str, tail: int, offset: int | None) -> dict[str, Any]:
        try:
            fd = workspace.open_regular(app_dir(app_id) / LOG_NAME, os.O_RDONLY)
        except OSError:
            return {"text": "", "offset": 0, "reset": False}
        with os.fdopen(fd, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            if offset is not None:
                reset = offset > size
                start = 0 if reset else offset
                f.seek(start)
                data = _whole_characters(f.read(1024 * 1024))
                return {"text": data.decode("utf-8", "replace"), "offset": start + len(data), "reset": reset}
            block, data = 64 * 1024, b""
            pos = size
            while pos > 0 and data.count(b"\n") <= tail:
                step = min(block, pos)
                pos -= step
                f.seek(pos)
                data = f.read(step) + data
        lines = data.decode("utf-8", "replace").splitlines(keepends=True)[-tail:]
        return {"text": "".join(lines), "offset": size, "reset": True}

    def _trim_log(self, app_id: str) -> None:
        """Empty the log of a running app once it passes LIVE_LOG_BYTES. The app (or, in a sandbox, the platform's copy of its output) keeps appending to
        the same file, and a reader that is past the new end gets `reset` from _read_log."""
        try:
            fd = workspace.open_regular(app_dir(app_id) / LOG_NAME, os.O_WRONLY | os.O_APPEND)
        except OSError:
            return
        with os.fdopen(fd, "ab") as f:
            try:
                if os.fstat(f.fileno()).st_size <= LIVE_LOG_BYTES:
                    return
                os.ftruncate(f.fileno(), 0)
                f.write(f"--- log emptied at {time.strftime('%Y-%m-%d %H:%M:%S')}: it passed {LIVE_LOG_BYTES // 2**20} MB ---\n".encode())
            except OSError:
                pass

    def _log_line(self, app_id: str, text: str) -> None:
        """Append a line the platform writes (starts, stops, sandbox notices). Never through a symlink the app planted in its own directory."""
        try:
            fd = workspace.open_regular(app_dir(app_id) / LOG_NAME, os.O_WRONLY | os.O_APPEND | os.O_CREAT)
        except OSError:
            return
        with os.fdopen(fd, "ab") as f:
            f.write(text.encode())

    def _pump_log(self, app_id: str, handle: sandbox.Handle) -> None:
        """Copy a sandboxed app's output into app.log. The unit cannot write the file itself, so what it prints is read here, line by line, and masked with
        the secret values its environment was started with before it reaches the disk. Always drains the pipe, so an app is never blocked on its own log."""
        redactor = self._redactors.get(app_id)
        try:
            fd = workspace.open_regular(app_dir(app_id) / LOG_NAME, os.O_WRONLY | os.O_APPEND | os.O_CREAT)
        except OSError:
            fd = -1
        log = os.fdopen(fd, "ab", buffering=0) if fd >= 0 else None
        try:
            while handle.stdout is not None:
                line = handle.stdout.readline(64 * 1024)
                if not line:
                    break
                if log is not None:
                    log.write(redactor.mask(line.decode("utf-8", "replace")).encode() if redactor else line)
        except (OSError, ValueError):  # the handle was closed under us: the app is gone
            pass
        finally:
            if log is not None:
                log.close()

    # ----- supervision -----

    def startup(self) -> None:
        """Reconcile stored state with the real processes, adopt survivors, then watch them.

        An app run by the local runner survives an API restart or reload (its runner outlives the worker) and is adopted here. An app in a sandbox
        unit does not: the helper stops a unit when the connection that started it closes, which is what makes a dead API take its apps with it.
        Such an app (recorded without a pid) is shown as stopped after a restart, with a line in its log, and has to be started again."""
        if not workers.is_primary():
            return
        with self._lock:
            if self._started:
                return
            self._started = True
            store.fail_interrupted_deployments()
            for app in store.list_all():
                if app["status"] not in ACTIVE:
                    continue
                pid = app["pid"]
                if pid and _is_runner_of(pid, app["id"]):
                    if _pid_alive(app["owner_pid"]):
                        continue  # a live server owns it (this one before a reload, or another API instance): adopt
                    self._terminate_group(pid, app["id"])  # its owner is gone and the runner has not noticed yet
                elif not pid:
                    owner = app["owner_pid"]
                    if owner and owner != self.owner_pid and _pid_alive(owner):
                        continue  # a sandboxed app that another API instance sharing this data directory still holds
                    self._log_line(app["id"], "--- stopped: the Lakehouse Studio server restarted, and an app in a sandbox does not outlive it. Start it again. ---\n")
                store.update(app["id"], status="stopped", pid=None, owner_pid=None, started_at=None, exit_code=None)
        atexit.register(self.shutdown)
        threading.Thread(target=self._monitor, name="apps-monitor", daemon=True).start()

    def shutdown(self) -> None:
        """atexit hook: stop all apps, but only when this process is their owner (not a --reload worker)."""
        if self.owner_pid != os.getpid():
            return
        for app in store.list_all():
            if app["status"] in ACTIVE and app["pid"] and app["owner_pid"] == os.getpid():
                try:
                    self.stop(app["id"])
                except Exception:
                    pass

    def _monitor(self) -> None:
        while True:
            try:
                self._tick()
            except Exception as e:  # keep supervising whatever happens to one app
                diagnostics.capture("background", e, source="scheduler:apps-monitor")
                print(f"apps monitor: {e}", file=sys.stderr)
            time.sleep(1.0)

    def _alive(self, app: dict[str, Any]) -> bool:
        """True while the app's process (or unit) runs. An app this process did not start is judged by its pid (an adopted runner); a sandboxed app has none,
        so one that is not in `_procs` is alive only when another API instance holds it."""
        handle = self._procs.get(app["id"])
        if handle is not None:
            return handle.poll() is None
        if app["pid"]:
            return _pid_alive(app["pid"])
        owner = app["owner_pid"]
        return bool(owner and owner != self.owner_pid and _pid_alive(owner))

    def _finish(self, app_id: str) -> None:
        """Forget the handle of an app that has ended and release it. A unit the sandbox ended (out of memory, time limit) says so in the app's log."""
        handle = self._procs.pop(app_id, None)
        if handle is None:
            return
        exit = handle.exit
        if handle.unit is not None and exit is not None and exit.result in ("oom-kill", "timeout", "resources", "start-failed") and exit.message:
            self._log_line(app_id, f"--- stopped by the sandbox: {exit.message} ---\n")
        handle.close()

    def _tick(self) -> None:
        for app in store.list_all():
            if app["status"] not in ACTIVE:
                continue
            app_id, pid, started = app["id"], app["pid"], app["started_at"]
            with self._lock:
                current = store.get(app_id)  # the snapshot may predate a stop or restart
                if app_id in self._stopping or not current or current["status"] not in ACTIVE or current["pid"] != pid or current["started_at"] != started:
                    continue
                if not self._alive(current):
                    handle = self._procs.get(app_id)
                    code = handle.poll() if handle is not None else None
                    self._finish(app_id)
                    store.update(app_id, status="stopped" if code == 0 else "crashed", pid=None, owner_pid=None,
                                 started_at=None, exit_code=code)
                    if code != 0:
                        diagnostics.capture("background", "App exited unexpectedly", source=f"sidecar:app:{current['name']}", group=f"sidecar:app:{current['name']}",
                                            context={"app_id": app_id, "exit_code": code})
                    continue
            self._trim_log(app_id)
            if app["status"] == "starting" and started and time.time() * 1000 - started > STARTUP_TIMEOUT_SECONDS * 1000 and app_id not in self._deploying:
                self._give_up(app_id, f"did not answer within {STARTUP_TIMEOUT_SECONDS} seconds of starting", started)
                continue
            if app["status"] == "starting" and _probe(app):
                with self._lock:
                    current = store.get(app_id)
                    if current and current["status"] == "starting" and current["started_at"] == started:
                        store.update(app_id, status="running")
                        diagnostics.succeeded(f"sidecar:app:{current['name']}", f"sidecar:app:{current['name']}")


manager = AppManager()
