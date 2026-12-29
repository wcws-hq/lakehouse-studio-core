# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Run user code (notebook kernels, job Python and notebook tasks, hosted apps, pip) inside a sandbox when the host can provide one.

Callers build a `Spec` (`policy.kernel_spec`, `policy.app_spec`) and call `launch`. `resolve()` says what the admin's `execution_sandbox` setting and the host
add up to (see `policy.decide`); `launch` then hands the spec to the privileged helper's client (`systemd_runner`, Linux with the helper installed) or to
the local runner (no isolation: today's behaviour, with a warning logged once and diagnostics recorded), or refuses with `SandboxRefused`.

    from app import sandbox
    res = sandbox.resolve()                          # raises nothing; res.state is sandboxed | best_effort | refused
    handle = sandbox.launch(spec, resolution=res)    # SandboxRefused when refused, SandboxError when the run cannot start
    sandbox.unsandboxed(handle)                      # True for a run that was not confined (mark it in logs and audit)

Whether the helper is there is probed with a cached ping (10 s), so a helper that goes down is noticed within seconds and an installed-but-down helper
is never mistaken for an absent one.
"""
import importlib
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

from app import diagnostics
from app.sandbox import local_runner, policy, store, workspace
from app.sandbox.policy import Resolution
from app.sandbox.spec import Exit, Handle, Limits, SandboxError, SandboxRefused, Spec

__all__ = ["Exit", "Handle", "Limits", "Resolution", "SandboxError", "SandboxRefused", "Spec", "blocked_cidrs", "effective_mode", "execution_setting", "install", "launch",
           "limits", "network_mode", "prepare_workspace", "remove_tree", "reset", "resolve", "status", "unsandboxed"]

log = logging.getLogger("lakehouse.sandbox")

PING_TTL = 10.0  # seconds a ping result is reused
_UNSET: Any = object()

_lock = threading.Lock()
_ping: tuple[float, dict[str, Any]] | None = None
_warned = False
# Test hooks (see install): replace the helper client, the local runner, or what the host looks like.
_helper_override: Any = _UNSET
_local_override: Any = _UNSET
_linux_override: bool | None = None


def install(*, helper: Any = _UNSET, local: Any = _UNSET, linux: bool | None = None) -> None:
    """For tests: use `helper` (an object with ping/run/remove, or None for 'not installed') and `local` instead of the real runners, and pretend the
    host is (or is not) Linux. Clears the cached ping and the warned flag."""
    global _helper_override, _local_override, _linux_override
    _helper_override, _local_override, _linux_override = helper, local, linux
    reset()


def reset() -> None:
    global _ping, _warned
    with _lock:
        _ping, _warned = None, False


def _is_linux() -> bool:
    return sys.platform.startswith("linux") if _linux_override is None else _linux_override


def _helper() -> Any:
    if _helper_override is not _UNSET:
        return _helper_override
    try:
        return importlib.import_module("app.sandbox.systemd_runner")
    except ImportError:
        return None


def _local() -> Any:
    return local_runner if _local_override is _UNSET else _local_override


def _installed(helper: Any) -> bool:
    if helper is None:
        return False
    return True if _helper_override is not _UNSET else os.path.exists(helper.socket_path())  # the systemd socket exists even while the helper service is idle


def _probe(helper: Any, refresh: bool) -> dict[str, Any]:
    """{"answering", "reply", "error"}: one ping, reused for PING_TTL seconds."""
    global _ping
    with _lock:
        if not refresh and _ping is not None and time.monotonic() - _ping[0] < PING_TTL:
            return _ping[1]
    try:
        reply = helper.ping()
        if not isinstance(reply, dict) or reply.get("ok") is not True:
            raise SandboxError("the helper's answer was not understood")
        result: dict[str, Any] = {"answering": True, "reply": reply, "error": None}
    except Exception as e:  # noqa: BLE001 - whatever went wrong, the helper is not usable: only its reason differs
        result = {"answering": False, "reply": None, "error": (str(e) if isinstance(e, SandboxError) else f"{type(e).__name__}: {e}")[:200]}
    with _lock:
        _ping = (time.monotonic(), result)
    return result


def resolve(refresh: bool = False) -> Resolution:
    """What the saved setting and the host add up to right now. `refresh` ignores the cached ping."""
    setting = store.get()["execution_sandbox"]
    if not _is_linux():
        return policy.decide(setting, linux=False, installed=False, answering=False)
    helper = _helper()
    if helper is None or not _installed(helper):
        return policy.decide(setting, linux=True, installed=False, answering=False)
    probe = _probe(helper, refresh)
    reply = probe["reply"] or {}
    caps = {k: bool(v) for k, v in (reply.get("capabilities") or {}).items()} if probe["answering"] else None
    ceilings = {k: v for k, v in (reply.get("max") or {}).items() if isinstance(v, int) and not isinstance(v, bool)} or None
    return policy.decide(setting, linux=True, installed=True, answering=probe["answering"], capabilities=caps, version=reply.get("helper"), ceilings=ceilings, error=probe["error"])


def effective_mode() -> str:
    """`sandboxed`, `best_effort` or `refused`."""
    return resolve().state


def refusal(res: Resolution) -> SandboxRefused:
    """The error for a refused start. `str()` is the plain sentence for the person who ran the code; `.admin` says what to do about it."""
    err = SandboxRefused(policy.PLAIN_REFUSAL)
    err.admin = res.refusal or policy.PLAIN_REFUSAL  # type: ignore[attr-defined]
    return err


def launch(spec: Spec, *, log_path: str | Path | None = None, resolution: Resolution | None = None) -> Handle:
    """Start `spec`. `resolution` is the one the caller built its spec for (a spec is shaped by it: environment, API access); without it the current one is used.
    `log_path` asks a runner that can (the local one) to write the run's output straight into that file, which lets an app outlive the API process that
    started it; with the helper the output arrives on `handle.stdout` and the caller copies it."""
    res = resolution or resolve()
    if res.state == "refused":
        raise refusal(res)
    policy.validate_spec(spec, sandboxed=res.sandboxed)
    if res.sandboxed:
        helper = _helper()
        if helper is None:
            raise SandboxError("The sandbox helper is not available. Try again in a moment.")
        return helper.run(spec)
    _note_unsandboxed(res)
    return _local().run(spec, log_path=log_path)


def _note_unsandboxed(res: Resolution) -> None:
    """Log the warning and record a diagnostic the first time this process starts something unconfined; every later run is only marked."""
    global _warned
    with _lock:
        first, _warned = not _warned, True
    if first and res.warning:
        log.warning("%s", res.warning)
        diagnostics.capture("background", res.warning, source="sandbox", group="sandbox:unsandboxed", level="warning")


def unsandboxed(handle: Handle) -> bool:
    """True for a run that was not confined (it has no unit). Callers put this in the run's log line and audit detail."""
    return handle.unit is None


def prepare_workspace(directory: str | Path) -> None:
    """Make `directory` (created when missing) usable by the sandbox group, without following symlinks. Call before every sandboxed start; safe to repeat."""
    workspace.prepare(directory)


def remove_tree(directory: str | Path) -> None:
    """Delete a run's directory tree, with the helper's help when the sandbox left files this process may not delete. Safe to repeat."""
    workspace.remove_tree(directory, fallback=_helper_remove)


def _helper_remove(path: str) -> None:
    helper = _helper() if _is_linux() else None
    if helper is None:
        return
    try:
        helper.remove(path)
    except Exception as e:  # noqa: BLE001 - cleanup is best effort; the directory is retried the next time a run uses it
        log.warning("the sandbox helper could not remove %s: %s", path, str(e)[:200])


# ---------------------------------------------------------------- settings

def execution_setting() -> str:
    return store.get()["execution_sandbox"]


def network_mode() -> str:
    return store.get()["network_mode"]


def blocked_cidrs() -> list[str]:
    return list(store.get()["blocked_cidrs"])


def limits(kind: str) -> Limits:
    """The configured limits of `kind` (kernel, app or pip), before the helper's ceilings are applied."""
    return policy.limits_for(kind)


def status(admin: bool = False) -> dict[str, Any]:
    """What the Settings page and the notebook banner show. Anyone signed in gets the state in a sentence without paths or host details; an administrator
    (`admin.manage`) also gets the setting, the helper's capabilities and version, what is missing and how to fix it."""
    res = resolve()
    settings, problem = store.load()
    out: dict[str, Any] = {
        "state": res.state, "sandboxed": res.sandboxed,
        "message": policy.PLAIN_REFUSAL if res.state == "refused" else ("Code on this server runs without isolation." if res.state == "best_effort" else None),
    }
    if not admin:
        return out
    warnings = [w for w in (res.warning, problem) if w]
    out.update({
        "setting": res.setting, "mechanism": res.mechanism, "capabilities": res.capabilities, "helper_version": res.helper_version, "missing": list(res.missing),
        "helper_error": res.error, "refusal": res.refusal, "warnings": warnings, "network_mode": settings["network_mode"], "blocked_cidrs": settings["blocked_cidrs"],
        "limits": settings["limits"], "required_capabilities": list(policy.REQUIRED_CAPABILITIES), "loopback_filter": bool((res.capabilities or {}).get("loopback_filter")), "docs": policy.DOCS_ANCHOR, "installer": policy.INSTALLER,
    })
    return out
