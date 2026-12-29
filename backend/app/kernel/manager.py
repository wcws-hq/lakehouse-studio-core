# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Per-notebook Python kernel processes (see worker.py). State persists until restart, idle timeout or exit.

A kernel is started through `app.sandbox.launch`: inside a systemd sandbox unit when the host has the helper installed, else as a child process of the
API (`best_effort`, today's behaviour; the sandbox module logs that). See README.md for what each mode protects against.

Hardening:
  * scrubbed environment: only locale and the environment's own variables reach the kernel, never API keys or tokens (app/sandbox/policy.py)
  * a run directory per kernel (worker copy, API socket) and a scratch directory per person that survives kernel restarts; the scratch is the kernel's
    working directory and HOME, and a kernel that grows it past the configured limit is stopped
  * resource limits applied by the worker at startup (open files, processes, file size, core dumps, and address space where the OS honors it) plus a
    per-cell CPU-time limit; in a sandbox the unit adds memory, task and CPU limits of its own
  * hard wall-clock timeout per cell: the whole process group (or unit) is killed
  * resident-memory watchdog over the kernel's process group for kernels that are not in a unit (macOS does not enforce RLIMIT_AS)
  * output caps in the worker, plus a cap on the size of one protocol message here
"""
import atexit
import json
import logging
import os
import queue
import secrets
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator

from app import diagnostics, sandbox, workers
from app.env import runtime as env_runtime
from app.sandbox import policy, workspace
from app.sandbox.bridge import Bridge
from app.sandbox.packages import envs as pkg_envs

log = logging.getLogger("lakehouse.kernel")

# The worker and what it loads, relative to this directory. They are copied flat into the run directory's `bin/`, which the sandbox binds read-only.
WORKER_FILES = ["worker.py", "fsapi.py", "../secrets_manager/redaction.py"]
IDLE_SECONDS = 30 * 60
START_TIMEOUT = 60
OWNER_FILE = ".owner"  # the API process that started the kernel, so a later start can tell a leftover run directory from a live one


def _env_number(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


# Limits. Environment overrides exist for operators; tests patch the module attributes directly. The administrator's settings
# (Settings > Sandbox) can lower the memory limit further; the lower of the two applies.
RUN_TIMEOUT = _env_number("LAKEHOUSE_KERNEL_CELL_TIMEOUT", 600)  # wall-clock seconds per cell
CPU_SECONDS = int(_env_number("LAKEHOUSE_KERNEL_CELL_CPU", 1200))  # CPU seconds per cell (all threads)
CPU_LIFETIME_SECONDS = int(_env_number("LAKEHOUSE_KERNEL_CPU_LIFETIME", 4 * 3600))  # hard cap per kernel process
MEMORY_MB = int(_env_number("LAKEHOUSE_KERNEL_MEMORY_MB", 4096))  # resident memory of the kernel process group
OPEN_FILES = 1024
EXTRA_PROCESSES = 200  # processes the kernel may add on top of what the user is running already (kernels that are not in a unit)
MAX_FILE_BYTES = 512 * 1024 * 1024
MAX_MESSAGE_BYTES = 16 * 1024 * 1024
WATCH_INTERVAL = 0.25
SCRATCH_INTERVAL = 5.0  # seconds between looks at a kernel's scratch size
SCRATCH_BUDGET = 0.5  # seconds one look may take; a very large tree is finished on the next pass
MAX_KERNELS_PER_OWNER = int(_env_number("LAKEHOUSE_KERNEL_MAX_PER_USER", 5))  # live kernels one user may hold; the least recently used idle one makes room
MAX_KERNELS_TOTAL = int(_env_number("LAKEHOUSE_KERNEL_MAX_TOTAL", 64))  # live kernels in this environment (notebooks and job runs together)
_MIB = 1024 * 1024


def _worker_paths() -> list[Path]:
    here = Path(__file__).resolve().parent
    return [(here / f).resolve() for f in WORKER_FILES]


class _Kernel:
    def __init__(self, notebook_id: str, api_base: str, owner: str = "", run_as: str = "", folders: list[str] | None = None) -> None:
        self.lock = threading.Lock()
        self.notebook_id = notebook_id
        self.owner = owner
        self.run_as = run_as  # the person a job run acts as: whose scratch directory the kernel uses when `owner` is empty
        self.folders = folders  # workspace folders to import from; None: the notebook's own folder and its Git folder
        self.snapshots: list[tuple[str, Path]] = []  # (folder id, snapshot directory), in sys.path order
        self.reqset: Any = None  # packages installed with %pip or job libraries (an app.sandbox.packages ReqSet), kept across Python restarts
        self.env: pkg_envs.Env | None = None  # the cached environment for `reqset`; its site directory is on the kernel's PYTHONPATH, read-only
        self.holder = f"kernel-{secrets.token_hex(4)}"  # what keeps `env` from eviction while this kernel exists
        self.cancel = threading.Event()  # set by interrupt() while a %pip cell installs
        self.pip_busy = False
        self.api_base = api_base
        self.started = False  # set by start(); a kernel that is still starting is neither alive nor reapable
        self.handle: sandbox.Handle | None = None
        self.layout: workspace.RunLayout | None = None
        self.bridge: Bridge | None = None
        self.memory_mb = MEMORY_MB
        self.scratch_mb = 0
        self.started_at = int(time.time() * 1000)
        self.last_used = time.monotonic()
        self.executions = 0
        self.busy = False
        self.kill_reason: str | None = None
        self.deliberate = False  # stopped by a restart or the kernel cap: nothing to report
        self.lines: queue.Queue[str | None] = queue.Queue()
        self._stdin_lock = threading.Lock()
        self._release_lock = threading.Lock()
        self._released = False
        self._scratch_checked = time.monotonic()

    @property
    def sandboxed(self) -> bool:
        """True when the kernel runs in a sandbox unit rather than as a child of the API."""
        return self.handle is not None and not sandbox.unsandboxed(self.handle)

    @property
    def principal(self) -> str:
        """The person whose permissions decide which workspace files the kernel sees: the one who owns it, else the one a job run acts as."""
        return self.owner or self.run_as

    def start(self) -> None:
        """Spawn the worker and wait for it to be ready. Called with `lock` held and without the registry lock, so a
        slow start never blocks status or variable requests of other notebooks. Raises SandboxRefused when the administrator requires a sandbox the
        host cannot provide."""
        workers.require_primary("a notebook kernel")
        res = sandbox.resolve()
        if res.state == "refused":
            raise sandbox.refusal(res)
        _sweep_stale()
        safe_id = "".join(ch for ch in self.notebook_id if ch.isalnum())[:24].lower() or "nb"
        layout = self.layout = workspace.run_layout("kernel", f"{safe_id}-{secrets.token_hex(3)}", self.owner or self.run_as or None)
        try:
            workspace.materialize(layout, _worker_paths())
            (layout.root / OWNER_FILE).write_text(str(os.getpid()))
            if res.sandboxed:
                sandbox.prepare_workspace(layout.root)
                sandbox.prepare_workspace(layout.scratch)
                self.bridge = Bridge(layout.sock, self.api_base).start()
            limits = policy.limits_for("kernel", ceilings=res.ceilings, memory_mb=MEMORY_MB)
            self.memory_mb, self.scratch_mb = limits.memory_mb, limits.scratch_mb
            imports = self._build_snapshots(layout, res.sandboxed)
            spec = policy.kernel_spec(layout, res, api_base=self.api_base, worker_limits=_limits(res, limits), layers=[env_runtime.injected_variables()], limits=limits,
                                      ro_extra=imports, python_path_extra=[*imports, *([self.env.site] if self.env else [])])
            self.handle = sandbox.launch(spec, resolution=res)
        except BaseException:
            self._release()
            raise
        self.started = True
        threading.Thread(target=self._pump, daemon=True).start()
        try:
            first = self._next(START_TIMEOUT)
        except TimeoutError:
            first = None
        if first is None or not json.loads(first).get("ready"):
            reason = self._death_reason() if first is None else ""
            self.kill()
            raise RuntimeError("Python kernel failed to start" + (f": {reason}" if reason and not reason.startswith("the Python kernel exited") else ""))

    def _pump(self) -> None:
        assert self.handle is not None and self.handle.stdout is not None
        while True:
            try:
                raw = self.handle.stdout.readline(MAX_MESSAGE_BYTES + 1)
            except (OSError, ValueError):  # the pipe was closed under us by kill()
                break
            if not raw:
                break
            if len(raw) > MAX_MESSAGE_BYTES and not raw.endswith(b"\n"):
                self.kill_reason = f"cell output exceeded {MAX_MESSAGE_BYTES // (1024 * 1024)} MB and the kernel was stopped"
                self.kill()
                break
            self.lines.put(raw.decode("utf-8", "replace"))
        self.lines.put(None)

    def _next(self, timeout: float) -> str | None:
        try:
            return self.lines.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError from None

    def alive(self) -> bool:
        return self.handle is not None and self.handle.poll() is None

    def _send(self, message: dict[str, Any]) -> None:
        assert self.handle is not None and self.handle.stdin is not None
        data = (json.dumps(message) + "\n").encode()
        with self._stdin_lock:
            self.handle.stdin.write(data)
            self.handle.stdin.flush()

    def interrupt(self) -> None:
        """Ask the worker to raise KeyboardInterrupt in the running cell. A message rather than SIGINT, because nothing can signal into a sandbox unit."""
        self._send({"op": "interrupt"})

    def _sync_workspace(self) -> None:
        """Bring each workspace-file snapshot up to date with what the run-as person may read now (the same call as at start: unchanged files are not
        rewritten). The snapshot is read-only inside the sandbox, so this happens here, between cells. A folder deleted meanwhile keeps its last copy."""
        from app.workspace_files import snapshot

        for folder, dest in self.snapshots:
            try:
                info = snapshot.build(self.principal, folder, dest)
                if info.truncated:
                    log.warning("the workspace files of kernel %s are over the snapshot limits; the largest part was left out", self.notebook_id)
                if info.changed and self.sandboxed:
                    sandbox.prepare_workspace(dest)
            except LookupError:
                continue
            except Exception as e:  # noqa: BLE001 - a store hiccup must not fail the cell; the previous copy stays
                diagnostics.capture("background", e, source="kernel", group=f"kernel:{self.notebook_id}", context={"notebook_id": self.notebook_id, "stage": "workspace-sync"})

    def _build_snapshots(self, layout: workspace.RunLayout, sandboxed: bool) -> list[Path]:
        """Snapshot each folder the person may read into `ws/<n>/` and return the directories, in `sys.path` order. Called before the unit starts."""
        from app.workspace_files import snapshot

        if not self.principal:
            return []
        folders = self.folders if self.folders is not None else snapshot.python_path_folders(self.principal, self.notebook_id)
        for n, folder in enumerate(dict.fromkeys(folders)):
            dest = layout.ws / str(n)
            try:
                snapshot.build(self.principal, folder, dest)
            except LookupError:
                continue  # the folder is gone: nothing to import from it
            self.snapshots.append((folder, dest))
        if sandboxed and self.snapshots:
            sandbox.prepare_workspace(layout.ws)
        return [dest for _folder, dest in self.snapshots]

    def _drop_env(self) -> None:
        """Stop holding the package environment so the cache may evict it. Safe to repeat."""
        pkg_envs.release(self.holder)

    def successor(self) -> "_Kernel":
        """A new, unstarted kernel for the same notebook and person (a Python restart): no process state, the packages are set by the caller."""
        return _Kernel(self.notebook_id, self.api_base, self.owner, self.run_as, self.folders)

    def _release(self) -> None:
        """Close the run's descriptors, stop its API bridge and delete its run directory (the person's scratch stays). Safe to repeat."""
        self._drop_env()
        with self._release_lock:
            if self._released:
                return
            self._released = True
        if self.handle is not None:
            self.handle.close()
        if self.bridge is not None:
            self.bridge.close()
        if self.layout is not None:
            sandbox.remove_tree(self.layout.root)
            sandbox.remove_tree(self.layout.ws)

    def kill(self) -> None:
        """Kill the kernel and everything it started (its process group, or its whole unit), then drop its run directory. A second call does nothing, so a
        recycled process id is never signalled."""
        self._drop_env()
        if self.handle is None or self._released:
            return
        self.handle.kill()
        try:
            self.handle.wait(10)
        except subprocess.TimeoutExpired:
            pass
        self._release()

    def check_scratch(self, now: float) -> None:
        """Stop the kernel when its run directory and the person's scratch together pass the configured size. The scratch is then emptied: the
        kernel that filled it is gone, and keeping a full scratch would stop every later kernel of that person at once."""
        if self.layout is None or self._released or not self.scratch_mb or now - self._scratch_checked < SCRATCH_INTERVAL:
            return
        self._scratch_checked = now
        limit = self.scratch_mb * _MIB
        size, _complete = workspace.tree_size([self.layout.root, self.layout.scratch], limit, SCRATCH_BUDGET)
        if size > limit:
            self.kill_reason = f"kernel used more than {self.scratch_mb} MB of scratch disk and was stopped; its scratch files were deleted"
            self.kill()
            sandbox.remove_tree(self.layout.scratch)

    def _report(self, reason: str) -> None:
        """Record a kernel that ended on its own or was stopped by a limit; `reason` is one of this module's generic sentences, never cell content."""
        if not self.deliberate:
            diagnostics.capture("background", reason, source="kernel", group=f"kernel:{self.notebook_id}",
                                context={"notebook_id": self.notebook_id, "executions": self.executions})

    def _death_reason(self) -> str:
        if self.kill_reason:
            return self.kill_reason
        assert self.handle is not None
        try:
            self.handle.wait(2)  # the pipe closes a moment before the exit status is known
        except subprocess.TimeoutExpired:
            pass
        exit = self.handle.exit
        if exit is not None:
            if exit.result == "oom-kill" or exit.signal == "KILL":
                return "the kernel was killed by the operating system (probably out of memory)"
            if exit.signal == "XCPU":
                return f"cell used more than {CPU_SECONDS}s of CPU time and the kernel was stopped"
            if exit.result == "timeout":
                return "the kernel reached the sandbox's time limit and was stopped"
            if exit.result in ("start-failed", "resources") and exit.message:
                return exit.message.rstrip(".")
        return "the Python kernel exited unexpectedly"

    def run(self, request: dict[str, Any], timeout: float) -> Iterator[dict[str, Any]]:
        """Send one request and yield the worker's events until its `done` event. Always ends with a `done` event, a
        synthetic failed one when the cell times out or the kernel dies."""
        self.busy = True
        deadline = time.monotonic() + timeout
        try:
            if request.get("op") != "vars":
                self._sync_workspace()  # files saved since the last cell are visible to this one
            self._send({**request, "cpu_seconds": CPU_SECONDS})
            while True:
                try:
                    line = self._next(max(0.0, deadline - time.monotonic()))
                except TimeoutError:
                    self.kill_reason = f"cell exceeded the {timeout:g}s time limit"
                    self._report(self.kill_reason)
                    self.kill()
                    yield _failure("TimeoutError", f"{self.kill_reason}; the kernel was killed and state was lost")
                    return
                if line is None:
                    reason = self._death_reason()
                    self._report(reason)
                    self.kill()
                    yield _failure("MemoryError" if "memory" in reason else "KernelDied", f"{reason}; state was lost")
                    return
                event = json.loads(line)
                yield event
                if event.get("event") == "done":
                    if request.get("op") != "vars":
                        self.executions += 1
                    return
        except (BrokenPipeError, OSError, ValueError):
            reason = self._death_reason()
            self._report(reason)
            self.kill()
            yield _failure("KernelDied", f"{reason}; state was lost")
        finally:
            self.busy = False
            self.last_used = time.monotonic()


def _limits(res: sandbox.Resolution, limits: sandbox.Limits) -> dict[str, int]:
    """What the worker applies to itself with setrlimit: a second layer under the unit's own limits. The administrator's limits and the operator's
    constants meet here, and the lower value wins."""
    return {"open_files": min(OPEN_FILES, limits.open_files), "processes": limits.tasks if res.sandboxed else _user_process_count() + EXTRA_PROCESSES,
            "file_bytes": min(MAX_FILE_BYTES, limits.file_mb * _MIB), "address_space": limits.memory_mb * 4 * _MIB, "cpu_hard": CPU_LIFETIME_SECONDS}


def _user_process_count() -> int:
    # RLIMIT_NPROC counts every process of the user, so the cap has to sit above what is running already.
    try:
        out = subprocess.run(["ps", "-u", str(os.getuid()), "-o", "pid="], capture_output=True, text=True, timeout=5).stdout
        return len(out.split())
    except (OSError, subprocess.SubprocessError):
        return 2048


_swept = False


def _sweep_stale() -> None:
    """Delete run directories left by an API process that died without stopping its kernels. Runs once per process, before the first kernel starts. A
    directory is left alone while the process that made it is alive, or (no owner file yet) while it is young enough to be still being set up."""
    global _swept
    if _swept:
        return
    _swept = True
    try:
        entries = list((workspace.sandbox_root() / "kernels").iterdir())
    except OSError:
        return
    for entry in entries:
        try:
            owner = int((entry / OWNER_FILE).read_text().strip())
        except (OSError, ValueError):
            owner = None
        try:
            if owner is not None:
                os.kill(owner, 0)
                continue
            if time.time() - entry.lstat().st_mtime < 120:
                continue
        except PermissionError:
            continue  # the process exists, it belongs to someone else
        except OSError:
            pass
        sandbox.remove_tree(entry)

def _failure(ename: str, evalue: str) -> dict[str, Any]:
    return {"event": "done", "result": None, "duration_ms": 0, "widget_defs": [], "widgets_removed": [],
            "error": {"ename": ename, "evalue": evalue, "traceback": f"{ename}: {evalue}"}}


_kernels: dict[tuple[str, str], _Kernel] = {}  # (notebook id, owner id): one kernel per notebook and user, so cell code never shares memory with another user's
_guard = threading.Lock()
_watchdog_started = False


def _reap_locked() -> None:
    now = time.monotonic()
    for key, k in list(_kernels.items()):
        if k.started and (not k.alive() or (not k.busy and now - k.last_used > IDLE_SECONDS)):
            k.kill()
            del _kernels[key]


def _make_room_locked(owner: str) -> None:
    """Enforce the kernel caps before a new kernel is registered (registry lock held). A user at the per-user cap loses their
    least recently used idle kernel; when every kernel of theirs is busy, or the environment is full, the cell is refused."""
    mine = [(k.last_used, key) for key, k in _kernels.items() if owner and k.owner == owner]
    if len(mine) >= MAX_KERNELS_PER_OWNER:
        idle = [(used, key) for used, key in mine if not _kernels[key].busy and _kernels[key].started]
        if not idle:
            raise RuntimeError(f"You already have {len(mine)} running kernels and all are busy; wait for one to finish or restart a kernel")
        victim = _kernels.pop(min(idle)[1])
        victim.kill_reason = "the kernel was stopped to stay within your kernel limit"
        victim.deliberate = True
        victim.kill()
    if len(_kernels) >= MAX_KERNELS_TOTAL:
        raise RuntimeError(f"This environment is running its maximum of {MAX_KERNELS_TOTAL} kernels; try again shortly")


def _rss_by_group() -> dict[int, int]:
    """Resident KiB summed per process group, from one `ps` call."""
    try:
        out = subprocess.run(["ps", "-axo", "pgid=,rss="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    totals: dict[int, int] = {}
    for row in out.splitlines():
        parts = row.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            totals[int(parts[0])] = totals.get(int(parts[0]), 0) + int(parts[1])
    return totals


def _watch() -> None:
    """Two limits the kernel cannot enforce on itself: resident memory for kernels that are not in a sandbox unit (the unit's cgroup does it for the
    others), and the size of every kernel's scratch."""
    while True:
        time.sleep(WATCH_INTERVAL)
        try:
            running = [k for k in list(_kernels.values()) if k.alive()]  # no _guard: it is held while kernels start
            if not running:
                continue
            local = [k for k in running if not k.sandboxed]
            totals = _rss_by_group() if local else {}
            for k in local:
                if totals.get(k.handle.pid, 0) > k.memory_mb * 1024:
                    k.kill_reason = f"kernel used more than {k.memory_mb} MB of memory and was stopped"
                    k.kill()
            now = time.monotonic()
            for k in running:
                k.check_scratch(now)
        except Exception as e:  # noqa: BLE001 - the watchdog must outlive any single failure
            diagnostics.capture("background", e, source="scheduler:kernel-memory-watchdog")


def _ensure_watchdog() -> None:
    global _watchdog_started
    if not _watchdog_started:
        _watchdog_started = True
        threading.Thread(target=_watch, daemon=True, name="kernel-memory-watchdog").start()


def _info(k: _Kernel | None) -> dict[str, Any]:
    if k is None or not k.alive():
        return {"running": False, "busy": False, "started_at": None, "executions": 0}
    return {"running": True, "busy": k.busy, "started_at": k.started_at, "executions": k.executions, "sandboxed": k.sandboxed}


def _acquire(notebook_id: str, api_base: str, owner: str = "", run_as: str = "", folders: list[str] | None = None, start: bool = True) -> _Kernel:
    """The notebook's live kernel for `owner` with its `lock` held. Starts one when there is none, and moves on to a fresh one when
    the kernel was restarted or died while this cell waited for its turn. The registry lock is never held across a start."""
    key = (notebook_id, owner)
    while True:
        with _guard:
            _reap_locked()
            k = _kernels.get(key)
            if k is None:
                _make_room_locked(owner)
                k = _kernels[key] = _Kernel(notebook_id, api_base, owner, run_as, folders)
        k.lock.acquire()
        if _kernels.get(key) is not k or (k.started and not k.alive()):
            k.lock.release()
            with _guard:
                if _kernels.get(key) is k:
                    del _kernels[key]
            k.kill()
            continue
        if start and not k.started:
            try:
                k.start()
            except BaseException as e:
                if not isinstance(e, sandbox.SandboxRefused):  # a refusal is the administrator's setting at work, not a failure to investigate
                    diagnostics.capture("background", e, source="kernel", group=f"kernel:{notebook_id}", context={"notebook_id": notebook_id, "stage": "start"})
                with _guard:
                    if _kernels.get(key) is k:
                        del _kernels[key]
                k.lock.release()
                raise
            _ensure_watchdog()
        return k


def _swap(old: _Kernel, key: tuple[str, str], new: _Kernel) -> None:
    """Put `new` (an unstarted kernel for the same notebook and person) in the registry in place of `old` and end `old`. The caller holds `old.lock`; a cell that was
    waiting for it finds `old` is no longer registered and moves on to `new`."""
    with _guard:
        _kernels[key] = new
    old.kill_reason = "Python was restarted"
    old.deliberate = True
    old.kill()


def attach_libraries(notebook_id: str, reqset: Any, api_base: str, *, principal: dict[str, Any], source: str, emit: Callable[[str, str], None], owner: str = "",
                     run_as: str = "", folders: list[str] | None = None, cancel: Callable[[], bool] = lambda: False) -> None:
    """Install `reqset` (a job task's libraries) for the kernel `notebook_id` before it starts, so the first cell already has them. Raises
    app.sandbox.packages.PackageError with a plain sentence when the install fails; a failed install leaves the kernel without libraries and unstarted."""
    from app.sandbox import packages

    k = _acquire(notebook_id, api_base, owner, run_as, folders, start=False)
    try:
        if k.started:
            raise packages.PackageError("Libraries can only be installed before the notebook's Python has started.")
        k.reqset = reqset
        k.env = packages.ensure_env(reqset, principal=principal, source=source, emit=emit, cancel=cancel, holder=k.holder)
    finally:
        k.lock.release()


def execute_stream(notebook_id: str, request: dict[str, Any], api_base: str, timeout: float | None = None,
                   owner: str = "", run_as: str = "", folders: list[str] | None = None) -> Iterator[dict[str, Any]]:
    """Run one cell and yield its events. The cell is driven by its own thread, so a client that stops reading does not
    leave the kernel with an unread reply: the cell still runs to its end and the kernel stays usable.
    `request` is {"op": "python"|"sql", "code", "credential", "widgets"}; the credential is handed to the cell's sql()
    helper so it acts as the calling user. `owner` is the caller's principal id: every user gets their own kernel for a notebook,
    so one user's cell never runs in memory another user's credential was handed to. `run_as` is the principal id a job run acts as (it
    picks the scratch directory when there is no `owner`). `folders` are the workspace folders whose files the kernel imports from (see _Kernel._build_snapshots); None
    means the notebook's own folder and its Git folder, for the person who owns the kernel. The last event is `done` and carries the kernel's status."""
    events: queue.Queue[dict[str, Any] | None] = queue.Queue()

    def drive() -> None:
        try:
            pip = request.get("op") == "pip"  # a %pip cell is run by the platform (pipcell.py), not by the worker, and does not need a running kernel
            k = _acquire(notebook_id, api_base, owner, run_as, folders, start=not pip)
            events.put({"event": "started"})  # the cell has the kernel now; until then the client shows it as queued
            key = (notebook_id, owner)
            try:
                if pip:
                    from app.kernel import pipcell  # local: it imports the workspace and auth modules, which import this one

                    done = pipcell.run(k, request, lambda stream, text: events.put({"event": stream, "text": text}), lambda nk: _swap(k, key, nk))
                    events.put({**done, "kernel": _info(_kernels.get(key))})
                    return
                held: dict[str, Any] | None = None
                for event in k.run(request, RUN_TIMEOUT if timeout is None else timeout):
                    if event.get("event") == "done":
                        held = event  # sent after the run has ended, so the kernel status it carries is current
                    else:
                        events.put(event)
                if held is not None:
                    if held.pop("restart", None):  # dbutils.library.restartPython(): a fresh process with the same libraries takes over
                        nk = k.successor()
                        nk.reqset, nk.env = k.reqset, k.env
                        if k.env is not None:
                            pkg_envs.hold(k.env.key, nk.holder)
                        _swap(k, key, nk)
                        held["restarted"] = True
                    events.put({**held, "kernel": _info(_kernels.get(key))})
            finally:
                k.lock.release()
        except Exception as e:  # noqa: BLE001 - a failed kernel start must reach the client as a cell error
            events.put({**_failure(type(e).__name__, str(e)), "kernel": _info(None)})
        finally:
            events.put(None)

    threading.Thread(target=drive, daemon=True, name=f"cell-{notebook_id}").start()
    while (event := events.get()) is not None:
        yield event


def execute(notebook_id: str, request: dict[str, Any], api_base: str, timeout: float | None = None, owner: str = "", run_as: str = "",
            folders: list[str] | None = None) -> dict[str, Any]:
    """Run one cell to the end and return {"stdout", "stderr", "displays", "result", "error", "duration_ms", ...}. `run_as` is the person a job run acts as:
    their scratch directory is the kernel's working directory. `folders`: see execute_stream."""
    out: dict[str, Any] = {"stdout": "", "stderr": "", "displays": []}
    for event in execute_stream(notebook_id, request, api_base, timeout, owner, run_as, folders):
        kind = event.get("event")
        if kind in ("stdout", "stderr"):
            out[kind] += event["text"]
        elif kind == "display":
            out["displays"].append(event["item"])
        elif kind == "done":
            out.update(event)
    return out


def variables(notebook_id: str, owner: str = "") -> dict[str, Any]:
    """Names in the notebook kernel's namespace. Never starts a kernel and never waits for a running cell."""
    with _guard:
        k = _kernels.get((notebook_id, owner))
    if k is None or not k.alive():
        return {"running": False, "busy": False, "variables": []}
    if k.busy or not k.lock.acquire(blocking=False):
        return {"running": True, "busy": True, "variables": []}
    try:
        done = next((e for e in k.run({"op": "vars", "code": "", "credential": None}, 10) if e.get("event") == "done"), {})
    finally:
        k.lock.release()
    return {"running": True, "busy": False, "variables": done.get("variables", [])}


def status(notebook_id: str, owner: str = "") -> dict[str, Any]:
    with _guard:
        _reap_locked()
        return _info(_kernels.get((notebook_id, owner)))


def interrupt(notebook_id: str, owner: str = "") -> bool:
    k = _kernels.get((notebook_id, owner))
    if k is not None and k.pip_busy:  # a %pip cell is installing: stop the install
        k.cancel.set()
        return True
    if k is None or not k.alive() or not k.busy:
        return False
    try:
        k.interrupt()
    except (OSError, ValueError):  # the kernel ended while the request was sent
        return False
    return True


def shutdown(notebook_id: str, owner: str | None = None) -> None:
    """Stops the kernel of `owner`, or every kernel of the notebook when `owner` is None (the notebook was deleted or moved)."""
    with _guard:
        doomed = [_kernels.pop(key) for key in list(_kernels) if key[0] == notebook_id and (owner is None or key[1] == owner)]
    for k in doomed:
        k.kill_reason = "the kernel was restarted"
        k.deliberate = True
        k.kill()


@atexit.register
def _shutdown_all() -> None:
    for k in list(_kernels.values()):
        k.kill()
