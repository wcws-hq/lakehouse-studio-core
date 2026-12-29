# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`%pip` cells. The platform runs them, not the notebook's own Python: the kernel has no network and cannot write anywhere that is on its import path.

`%pip install a b==1` or `-r requirements.txt` adds to the packages this notebook and person already installed (the set lives on the kernel object, see manager.py),
builds or reuses the cached environment for the whole set (app/sandbox/packages), then replaces the kernel with a fresh one that has the environment's `site/` directory on its
PYTHONPATH, read-only. As in Databricks Python restarts, so variables and imports are gone, and the cell's `done` event says so with `restarted: true`.
`%pip uninstall a` takes `a` out of the set and does the same. `%pip list`, `freeze` and `show` read the environment and change nothing. Anything pip prints reaches the
cell as ordinary stdout and stderr events. Every failure ends the cell with a `PipError` whose text is a plain sentence.
"""
import time
from typing import Any, Callable

from app import sandbox
from app.kernel import magics
from app.sandbox import packages
from app.sandbox.packages import policy as pkg_policy
from app.sandbox.packages import requirements as pkg_req
from app.sandbox.packages import sources as pkg_sources

Emit = Callable[[str, str], None]


def _done(started: float, error: dict[str, str] | None = None, restarted: bool = False) -> dict[str, Any]:
    done: dict[str, Any] = {"event": "done", "result": None, "error": error, "duration_ms": int((time.monotonic() - started) * 1000), "widget_defs": [], "widgets_removed": []}
    if restarted:
        done["restarted"] = True
    return done


def _failed(started: float, message: str) -> dict[str, Any]:
    return _done(started, {"ename": "PipError", "evalue": message, "traceback": f"PipError: {message}"})


def run(k: Any, request: dict[str, Any], emit: Emit, swap: Callable[[Any], None]) -> dict[str, Any]:
    """Run the %pip cell in `request` for the kernel `k` (its lock is held by the caller) and return the `done` event. `swap(new_kernel)` makes `new_kernel` the
    notebook's kernel and ends `k`. The request carries `principal` ({id, username}) and `folder_id` (where a relative workspace path starts)."""
    started = time.monotonic()
    k.pip_busy = True
    k.cancel.clear()
    try:
        return _run(k, request, emit, swap, started)
    except pkg_req.RequirementError as e:
        packages.audit_refusal(request.get("principal"), f"notebook {k.notebook_id}", str(e))
        return _failed(started, str(e))
    except (packages.PackageError, magics.MagicError, sandbox.SandboxError) as e:
        return _failed(started, str(e))
    finally:
        k.pip_busy = False


def _run(k: Any, request: dict[str, Any], emit: Emit, swap: Callable[[Any], None], started: float) -> dict[str, Any]:
    line = magics.pip_line(request.get("code", ""))
    if line is None:
        raise magics.MagicError("This cell is not a %pip command.")
    command = pkg_req.parse_command(line)
    policy = pkg_policy.get()
    if not policy["enabled"]:
        raise packages.PackageError("Package installs are turned off by your administrator.")
    principal = request.get("principal") or {"id": k.principal, "username": ""}
    source = f"notebook {k.notebook_id}"

    if command.action in pkg_req.READ_COMMANDS:
        code = packages.query(command, k.env, emit=emit, cancel=k.cancel.is_set, policy=policy)
        return _done(started) if code == 0 else _failed(started, f"pip {command.action} failed (exit status {code}).")

    if command.action == "install":
        ctx = pkg_sources.context(policy, principal, request.get("folder_id") or "")
        wanted = pkg_req.merge(k.reqset, pkg_req.parse_install(list(command.args), ctx))
    else:
        current = k.reqset if k.reqset is not None else pkg_req.ReqSet()
        wanted, missing = pkg_req.without(current, list(command.args))
        for name in missing:
            emit("stderr", f"WARNING: Skipping {name} as it was not installed with %pip in this notebook.\n")
        removed = [n for n in current.names() if n not in wanted.names()]
        if not removed:
            return _done(started)
        for name in removed:
            emit("stdout", f"Successfully uninstalled {name}\n")

    successor = k.successor()
    successor.reqset = wanted if wanted else None
    if wanted:
        successor.env = packages.ensure_env(wanted, principal=principal, source=source, emit=emit, cancel=k.cancel.is_set, holder=successor.holder, policy=policy)
    emit("stdout", "Python interpreter will be restarted.\n")
    swap(successor)
    return _done(started, restarted=True)
