# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Starts, watches and stops the environment instances (one uvicorn process per environment). Lives in the proxy process.

An instance is the unchanged FastAPI app started with the variables that make `app.paths` resolve per environment. It listens on
127.0.0.1 only, on its own internal port, in its own process group so a stop takes the whole tree (uvicorn, reloader, the managed
subprocesses it parented in turn clean up through their own owner-pid watchers). Logs go to `<default data root>/logs/<slug>.log`.
`run_schedulers` environments are always on: started at boot and restarted when they die. The others start on their first request
and stop after `idle_stop_minutes` without traffic.

With `LAKEHOUSE_WORKERS=N` (N > 1, app/workers.py) an environment is its primary process plus N-1 front processes on ports of their own. The fronts are started once the primary
answers (it does the start-up work they must not do), die with it, and are restarted by the supervisor when they die; `route()` sends them the requests of app/env/routing.py and
nothing else, and the primary any request when no front is up.
"""
import asyncio
import contextlib
import logging
import os
import signal
import socket
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from app import workers
from app.diagnostics import db as diagnostics_db
from app.diagnostics import failures
from app.env import clone, routing, signing
from app.paths import BACKEND_ROOT, DEFAULT_DATA_ROOT, control_dir
from app.stores import account as account_store
from app.stores import environments as control
from app.subprocess_env import scrubbed

log = logging.getLogger("uvicorn.error")

START_TIMEOUT = 240.0
STOP_GRACE = 15.0
CHECK_EVERY = 3.0
MAX_LOG_BYTES = 20 * 1024 * 1024
RESTART_BACKOFF = (2.0, 5.0, 15.0, 30.0, 60.0)
MAX_FAST_FAILURES = 5
# Where the JDK and credential files are, not credentials themselves; the instance runs Spark and the Unity Catalog server.
INHERITED_LOCATIONS = ("JAVA_HOME", "AWS_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE",
                       "GOOGLE_APPLICATION_CREDENTIALS", "AZURE_CONFIG_DIR")


@dataclass
class Worker:
    """One front process of an environment (the primary is the Instance's own `proc`)."""
    index: int
    port: int = 0
    proc: asyncio.subprocess.Process | None = None
    status: str = "stopped"  # stopped | starting | running | error
    spawned_at: float = 0.0
    failures: int = 0
    next_attempt: float = 0.0
    inflight: int = 0


@dataclass
class Instance:
    slug: str
    proc: asyncio.subprocess.Process | None = None
    status: str = "stopped"  # stopped | starting | running | error
    started_at: int | None = None
    spawned_at: float = 0.0
    last_error: str | None = None
    last_used: float = field(default_factory=time.monotonic)
    inflight: int = 0
    primary_inflight: int = 0  # of `inflight`, the requests the primary itself is serving (the rest are on fronts)
    wanted: bool = False  # the supervisor keeps it running (restarts it when it dies)
    failures: int = 0
    next_attempt: float = 0.0
    fronts: dict[int, Worker] = field(default_factory=dict)


class Manager:
    def __init__(self, *, proxy_port: int, instance_base_port: int, reload: bool) -> None:
        self.proxy_port = proxy_port
        self.instance_base_port = instance_base_port
        self.reload = reload
        self._instances: dict[str, Instance] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(5.0))
        self._task: asyncio.Task[None] | None = None
        self._closing = False
        self.workers = 1 if reload else workers.configured()  # processes per environment: the primary and workers - 1 fronts (a reloading development instance is always one)

    # ------------------------------------------------------------ bookkeeping

    def _inst(self, slug: str) -> Instance:
        return self._instances.setdefault(slug, Instance(slug))

    def _lock(self, slug: str) -> asyncio.Lock:
        return self._locks.setdefault(slug, asyncio.Lock())

    def url(self, slug: str) -> str:
        return f"http://127.0.0.1:{control.get_env(slug)['instance_port']}"

    def internal_api_url(self, slug: str) -> str:
        return f"http://127.0.0.1:{self.proxy_port}/__env/{slug}"

    def status(self, slug: str) -> dict[str, Any]:
        i = self._inst(slug)
        pid = i.proc.pid if i.proc and i.proc.returncode is None else None
        return {"status": i.status, "pid": pid, "started_at": i.started_at, "last_error": i.last_error,
                "workers": {"configured": self.workers, "running": (1 if i.status == "running" else 0) + sum(1 for w in i.fronts.values() if w.status == "running")}}

    def touch(self, slug: str) -> None:
        self._inst(slug).last_used = time.monotonic()

    @contextlib.contextmanager
    def inflight(self, slug: str, worker: Worker | None = None):
        """Counts a request in flight on the environment and on the process serving it (`worker` None is the primary): the idle stop looks at the first, `route` at the others."""
        i = self._inst(slug)
        i.inflight += 1
        if worker is None:
            i.primary_inflight += 1
        else:
            worker.inflight += 1
        i.last_used = time.monotonic()
        try:
            yield
        finally:
            i.inflight -= 1
            if worker is None:
                i.primary_inflight -= 1
            else:
                worker.inflight -= 1
            i.last_used = time.monotonic()

    def route(self, slug: str, method: str, path: str) -> tuple[int, str, Worker | None]:
        """(port, name, front) of the process that serves this request: a request of app/env/routing.py goes to whichever of the primary and the running fronts has the fewest
        requests in flight, anything else to the primary. `front` is None for the primary."""
        i = self._inst(slug)
        primary = control.get_env(slug)["instance_port"]
        if not i.fronts or not routing.front_safe(method, path):
            return primary, "primary", None
        best: Worker | None = None
        load = i.primary_inflight
        for w in i.fronts.values():
            if w.status == "running" and w.inflight < load:
                best, load = w, w.inflight
        return (primary, "primary", None) if best is None else (best.port, f"front-{best.index}", best)

    def front_failed(self, slug: str, worker: Worker) -> None:
        """A front did not accept a connection: stop sending it requests; the supervisor finds the dead process and starts a new one."""
        worker.status = "stopped"

    def claim(self, slug: str, *, principal: str | None, via: str | None = None, service: bool = False, host: str | None = None,
              scheme: str = "http", client: str | None = None, token: str | None = None, edge: bool = False) -> str:
        """`edge` marks a claim made for a request that came in from outside through the proxy, whose `client` is the caller's real address (the instance judges it again
        against the IP access lists); calls the control plane makes by itself (`call`) are not edge requests and carry no caller address."""
        return signing.sign({"env": slug, "principal": principal, "via": via, "service": service, "token": token, "edge": edge,
                             "host": host or f"127.0.0.1:{self.proxy_port}", "scheme": scheme, "client": client or "127.0.0.1"})

    # ------------------------------------------------------------ lifecycle

    def _command(self, env: dict[str, Any], port: int | None = None) -> list[str]:
        # Open Server-Sent Events streams never end by themselves: without a deadline a reload or stop waits for them forever and the instance stops answering.
        cmd = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port or env["instance_port"]), "--no-server-header",
               "--timeout-graceful-shutdown", "3"]
        if self.reload:
            cmd += ["--reload", "--reload-dir", "app"]
        return cmd

    def _environ(self, env: dict[str, Any], role: str = "primary") -> dict[str, str]:
        """The instance's environment: the allowlist every child process gets (app.subprocess_env), this app's own settings (LAKEHOUSE_*) and
        the few variables that only say where tools and credential files live. Never the proxy's whole environment, which can hold the shell's
        cloud keys, provider keys and tokens for Git hosts."""
        control_path = control_dir()
        inherited = {k: v for k, v in os.environ.items() if k.startswith(("LAKEHOUSE_", "OTEL_EXPORTER_OTLP_")) or k in INHERITED_LOCATIONS}  # OTLP settings are this app's own (app/ops/tracing.py)
        return scrubbed(inherited, {
            "LAKEHOUSE_ENV": env["slug"], "LAKEHOUSE_DATA_ROOT": env["data_root"], "LAKEHOUSE_DUCKDB_FILE": env["duckdb_file"],
            "LAKEHOUSE_DBT_DIR": env["dbt_dir"], "LAKEHOUSE_PORT_OFFSET": str(env["port_offset"]),
            "LAKEHOUSE_CONTROL_DIR": str(control_path), "LAKEHOUSE_AUTH_DIR": str(control_path),
            "LAKEHOUSE_IDENTITY_DB": str(control_path / "identity.sqlite"), "LAKEHOUSE_PROXY_PID": str(os.getpid()),
            "LAKEHOUSE_API_URL": self.internal_api_url(env["slug"]), "LAKEHOUSE_WORKER_ROLE": role, "PYTHONUNBUFFERED": "1"})

    def _pid_file(self, slug: str, index: int = 0) -> Path:
        folder = control_dir() / "instances"
        folder.mkdir(parents=True, exist_ok=True)
        return folder / (f"{slug}.pid" if index == 0 else f"{slug}-w{index}.pid")

    async def start(self, slug: str) -> None:
        env = control.get_env(slug)
        async with self._lock(slug):
            i = self._inst(slug)
            if i.proc is not None and i.proc.returncode is None:
                i.wanted = True
                return
            Path(env["data_root"]).mkdir(parents=True, exist_ok=True)
            clone.provision_dbt(Path(env["dbt_dir"]))  # `dev` points at $LAKEHOUSE_HOME/dbt_project, which nothing else creates
            logs = DEFAULT_DATA_ROOT / "logs"
            logs.mkdir(parents=True, exist_ok=True)
            logs.chmod(0o700)
            log_path = logs / f"{slug}.log"
            if log_path.exists() and log_path.stat().st_size > MAX_LOG_BYTES:
                log_path.write_bytes(b"")
            with open(log_path, "ab") as out:
                out.write(f"\n--- starting environment {slug} on 127.0.0.1:{env['instance_port']} at {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n".encode())
                out.flush()
                i.proc = await asyncio.create_subprocess_exec(*self._command(env), cwd=str(BACKEND_ROOT), env=self._environ(env), stdin=asyncio.subprocess.DEVNULL,
                                                              stdout=out, stderr=asyncio.subprocess.STDOUT, start_new_session=True)
            self._pid_file(slug).write_text(str(i.proc.pid))
            i.status, i.started_at, i.last_error, i.wanted = "starting", None, None, True
            i.spawned_at = time.monotonic()
            i.last_used = time.monotonic()

    async def stop(self, slug: str) -> None:
        async with self._lock(slug):
            i = self._inst(slug)
            i.wanted = False
            await self._stop_fronts(slug, i)
            await self._kill(i)
            i.status, i.started_at = "stopped", None
            self._pid_file(slug).unlink(missing_ok=True)

    async def restart(self, slug: str) -> None:
        await self.stop(slug)
        i = self._inst(slug)
        i.failures = 0
        await self.start(slug)

    async def _kill(self, i: Instance) -> None:
        await self._kill_proc(i.proc)
        i.proc = None

    @staticmethod
    async def _kill_proc(proc: asyncio.subprocess.Process | None) -> None:
        if proc is None or proc.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(proc.wait(), STOP_GRACE)
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()

    # ------------------------------------------------------------ front processes (LAKEHOUSE_WORKERS > 1)

    async def _stop_fronts(self, slug: str, i: Instance) -> None:
        fronts, i.fronts = list(i.fronts.values()), {}
        await asyncio.gather(*(self._kill_proc(w.proc) for w in fronts))
        for w in fronts:
            self._pid_file(slug, w.index).unlink(missing_ok=True)

    @staticmethod
    def _free_port() -> int:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    async def _start_front(self, env: dict[str, Any], i: Instance, w: Worker) -> None:
        slug = env["slug"]
        async with self._lock(slug):
            if i.status != "running" or self._closing:  # the environment was stopped while this waited for the lock
                return
            w.port = self._free_port()
            logs = DEFAULT_DATA_ROOT / "logs"
            log_path = logs / f"{slug}-w{w.index}.log"
            if log_path.exists() and log_path.stat().st_size > MAX_LOG_BYTES:
                log_path.write_bytes(b"")
            with open(log_path, "ab") as out:
                out.write(f"\n--- starting front {w.index} of environment {slug} on 127.0.0.1:{w.port} at {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n".encode())
                out.flush()
                w.proc = await asyncio.create_subprocess_exec(*self._command(env, w.port), cwd=str(BACKEND_ROOT), env=self._environ(env, "front"), stdin=asyncio.subprocess.DEVNULL,
                                                              stdout=out, stderr=asyncio.subprocess.STDOUT, start_new_session=True)
            self._pid_file(slug, w.index).write_text(str(w.proc.pid))
            w.status, w.spawned_at = "starting", time.monotonic()

    async def _tend_fronts(self, env: dict[str, Any], i: Instance, now: float) -> None:
        """Called while the primary answers: starts the fronts that are missing, promotes the ones that answer, restarts the ones that died. A front that keeps failing is left
        out (`error`): the primary serves everything it would have, which is slower and never wrong."""
        slug = env["slug"]
        for index in range(1, self.workers):
            w = i.fronts.setdefault(index, Worker(index))
            if w.proc is not None and w.proc.returncode is not None:
                failures.capture_to(diagnostics_db.path_at(Path(env["data_root"])), "background", f"A front process of the environment exited with code {w.proc.returncode}", source="instance", environment=slug)
                w.proc, w.status = None, "stopped"
                w.failures += 1
            if w.proc is None:
                if w.failures >= MAX_FAST_FAILURES:
                    w.status = "error"
                elif now >= w.next_attempt:
                    w.next_attempt = now + RESTART_BACKOFF[min(w.failures, len(RESTART_BACKOFF) - 1)]
                    await self._start_front(env, i, w)
            elif w.status == "starting":
                if await self._healthy(slug, w.port):
                    w.status, w.failures = "running", 0
                elif now - w.spawned_at > START_TIMEOUT:
                    log.warning("front %s of environment %s did not answer within %d seconds; restarting it", w.index, slug, int(START_TIMEOUT))
                    await self._kill_proc(w.proc)
                    w.proc, w.status = None, "stopped"
                    w.failures += 1

    async def ensure(self, slug: str, timeout: float) -> bool:
        """True when the environment answers requests; starts it first when it is stopped. A suspended workspace is never started."""
        if account_store.is_suspended(slug):
            return False
        i = self._inst(slug)
        if i.status == "running" and i.proc is not None and i.proc.returncode is None:
            return True
        if i.status in ("stopped", "error"):
            i.failures = 0
            await self.start(slug)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if i.status == "running":
                return True
            if i.status in ("stopped", "error"):
                return False
            await asyncio.sleep(0.25)
        return i.status == "running"

    # ------------------------------------------------------------ supervision

    async def boot(self) -> None:
        """Called once when the proxy starts: clean up instances a previous proxy left behind, then start the always-on environments."""
        for path in (control_dir() / "instances").glob("*.pid") if (control_dir() / "instances").is_dir() else []:
            await self._kill_stale(path)
        for env in control.list_envs():
            if env["run_schedulers"] and not account_store.is_suspended(env["slug"]):
                await self.start(env["slug"])
        self._task = asyncio.create_task(self._supervise(), name="environment-supervisor")

    async def _kill_stale(self, path: Path) -> None:
        try:
            pid = int(path.read_text().strip())
        except ValueError:
            path.unlink(missing_ok=True)
            return
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            return
        log.warning("stopping environment process %s left behind by an earlier proxy", pid)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pid, signal.SIGTERM)
        for _ in range(int(STOP_GRACE * 4)):
            await asyncio.sleep(0.25)
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
        else:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(pid, signal.SIGKILL)
        path.unlink(missing_ok=True)

    async def _healthy(self, slug: str, port: int | None = None) -> bool:
        try:
            r = await self._http.get(f"{self.url(slug) if port is None else f'http://127.0.0.1:{port}'}/api/health", headers={signing.HEADER: self.claim(slug, principal=None)})
        except (httpx.HTTPError, control.StoreError):
            return False
        except Exception as e:  # noqa: BLE001 - an unexpected error in the probe means "not healthy yet": it must not abandon the check, or an instance would stay `starting` forever
            log.warning("health probe of environment %s failed unexpectedly (%s: %s); counted as not healthy", slug, type(e).__name__, e)
            return False
        return r.status_code == 200

    async def _supervise(self) -> None:
        while not self._closing:
            try:
                envs = control.list_envs()
            except Exception:  # noqa: BLE001 - the supervisor must survive a bad environment row or a transient error
                log.exception("environment supervisor")
                envs = []
            for env in envs:
                try:
                    await self._check(env)
                except Exception:  # noqa: BLE001 - one environment's failure must not skip the others
                    log.exception("environment supervisor (environment %s)", env.get("slug"))
            await asyncio.sleep(CHECK_EVERY)

    async def _check(self, env: dict[str, Any]) -> None:
        slug = env["slug"]
        i = self._inst(slug)
        now = time.monotonic()
        exited = i.proc is not None and i.proc.returncode is not None
        if exited:
            failures.capture_to(diagnostics_db.path_at(Path(env["data_root"])), "background", f"The environment instance exited with code {i.proc.returncode}", source="instance",
                                environment=slug)  # into that environment's own diagnostics: this process is the control plane
            i.last_error = f"the process exited with code {i.proc.returncode}; see data/logs/{slug}.log"  # type: ignore[union-attr]
            i.proc, i.status, i.started_at = None, "stopped", None
            i.failures += 1
            await self._stop_fronts(slug, i)  # they are started again with the next primary, which does the start-up work they must not do
        if i.proc is None:
            if i.wanted and env["run_schedulers"]:
                if i.failures >= MAX_FAST_FAILURES:
                    i.status, i.wanted = "error", False
                elif now >= i.next_attempt:
                    i.next_attempt = now + RESTART_BACKOFF[min(i.failures, len(RESTART_BACKOFF) - 1)]
                    await self.start(slug)
            elif exited:
                i.wanted = False
            return
        if i.status == "starting":
            if await self._healthy(slug):
                i.status, i.started_at, i.failures = "running", control.now_ms(), 0
            elif now - i.spawned_at > START_TIMEOUT:
                i.last_error = f"did not answer within {int(START_TIMEOUT)} seconds; see data/logs/{slug}.log"
                failures.capture_to(diagnostics_db.path_at(Path(env["data_root"])), "background", f"The environment instance did not answer within {int(START_TIMEOUT)} seconds",
                                    source="instance", environment=slug)
                await self.stop(slug)
                i.status = "error"
            return
        if i.status == "running":
            idle_for = now - i.last_used
            if not env["run_schedulers"] and i.inflight == 0 and idle_for > env["idle_stop_minutes"] * 60:
                log.info("stopping idle environment %s", slug)
                await self.stop(slug)
            elif self.workers > 1:
                await self._tend_fronts(env, i, now)

    async def shutdown(self) -> None:
        self._closing = True
        if self._task:
            self._task.cancel()
        await asyncio.gather(*(self.stop(slug) for slug in list(self._instances)), return_exceptions=True)
        await self._http.aclose()

    # ------------------------------------------------------------ calls from the control plane

    async def call(self, slug: str, method: str, path: str, *, principal: str | None, body: Any = None, timeout: float = 120.0,
                   via: str = "session", token: str | None = None) -> httpx.Response:
        """A request the control plane makes to an instance on behalf of `principal`, signed like any proxied request. `token` is the API token the caller used, if any."""
        if not await self.ensure(slug, 120.0):
            raise RuntimeError(f"environment {slug} is not running")
        headers = {signing.HEADER: self.claim(slug, principal=principal, via=via if principal else None, token=token), "content-type": "application/json"}
        async with httpx.AsyncClient(timeout=timeout) as client:
            return await client.request(method, f"{self.url(slug)}{path}", json=body, headers=headers)
