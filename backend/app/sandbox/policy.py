# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What a run is allowed to have: the decision whether the sandbox applies, and the `Spec` for each kind of run.

Everything here is pure (settings in, values out) so it can be tested on a laptop. Three parts:

  * `decide` turns the admin's `execution_sandbox` setting plus what the host offers into a `Resolution`: run sandboxed, run unsandboxed with a
    warning, or refuse.
  * `kernel_spec` and `app_spec` build the `Spec` a runner receives: the environment is assembled from a small fixed base plus named layers (never
    a copy of the API's environment), paths are checked, and limits and network rules come from the settings, clamped to what the helper allows.
  * `validate_spec` is the last gate before any runner sees a spec; the helper validates again and trusts nothing.
"""
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from app import subprocess_env
from app.paths import data_root
from app.sandbox import store, workspace
from app.sandbox.spec import Limits, SandboxError, Spec

DOCS_ANCHOR = "docs/deploy.md#run-user-code-in-a-sandbox"
INSTALLER = "deploy/sandbox/install-sandbox.sh"
REQUIRED_CAPABILITIES = ("namespaces", "cgroup_limits", "ip_filter")  # without these a unit does not hide files, limit memory or filter the network
PLAIN_REFUSAL = "Code execution is turned off on this server until an administrator finishes the sandbox setup."

ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MAX_ENV_BYTES = 48 * 1024  # the helper's request line is capped at 64 KiB; the rest is argv, paths and limits
MAX_ARG_BYTES = 8 * 1024
FORBIDDEN_ENV = frozenset({"LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT", "LD_DEBUG", "LD_PROFILE", "LD_ORIGIN_PATH", "LD_BIND_NOW", "GCONV_PATH",
                           "NLSPATH", "LOCPATH", "HOSTALIASES", "RES_OPTIONS", "LOCALDOMAIN"})
FORBIDDEN_PREFIXES = ("LD_", "DYLD_")
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
_PASS_THROUGH = ("LANG", "LC_ALL", "LC_CTYPE", "TZ")  # locale and timezone only: harmless, and notebooks expect them
SANDBOX_PATH = "/usr/bin:/bin"
LOCAL_KERNEL_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"  # what kernels always had when they ran under the API's own user


@dataclass(frozen=True)
class Resolution:
    """What the setting and the host add up to right now."""
    setting: str  # auto | required | best_effort, as saved
    state: str  # sandboxed | best_effort | refused
    mechanism: str  # helper | none
    missing: tuple[str, ...] = ()  # plain phrases: what a sandbox would need and this host lacks
    capabilities: dict[str, bool] | None = None
    helper_version: str | None = None
    ceilings: dict[str, int] | None = None  # the helper's maxima for limits
    error: str | None = None  # why the helper did not answer
    warning: str | None = None  # best_effort: what the administrator should know
    refusal: str | None = None  # refused: what an administrator can do about it

    @property
    def sandboxed(self) -> bool:
        return self.state == "sandboxed"


def decide(setting: str, *, linux: bool, installed: bool, answering: bool, capabilities: dict[str, bool] | None = None, version: str | None = None,
           ceilings: dict[str, int] | None = None, error: str | None = None) -> Resolution:
    """The effective mode. `installed` means the helper's socket exists, `answering` that it replied to a ping. A helper that is installed but down or
    incomplete is never treated as absent under `auto`: silently running unconfined because a service crashed would defeat the point of installing it."""
    caps = capabilities or {}
    absent = tuple(c for c in REQUIRED_CAPABILITIES if not caps.get(c))
    if not linux:
        missing = ("a Linux host: this server runs macOS or another system with no sandbox mechanism",)
    elif not installed and not answering:
        missing = ("the sandbox helper, which is not installed on this server",)
    elif not answering:
        missing = ("the sandbox helper, which is installed but does not answer" + (f" ({error})" if error else ""),)
    elif absent:
        missing = tuple(f"the helper capability '{c}', which this host does not provide" for c in absent)
    else:
        missing = ()
    usable = linux and answering and not absent
    mechanism = "helper" if linux and (answering or installed) else "none"
    common: dict[str, Any] = {"setting": setting, "mechanism": mechanism, "capabilities": capabilities, "helper_version": version, "ceilings": ceilings, "error": error}
    howto = f"Run {INSTALLER} on the server (it is idempotent), then read {DOCS_ANCHOR}."
    if usable and setting != "best_effort":
        return Resolution(state="sandboxed", **common)
    if setting == "best_effort":
        why = "The administrator chose best_effort, so code runs without isolation even though the sandbox is available." if usable else \
            "The sandbox is not available here (" + "; ".join(missing) + ")."
        return Resolution(state="best_effort", missing=() if usable else missing, warning=f"{why} Notebook code and hosted apps can read everything the Lakehouse Studio service user can read. {howto}", **common)
    if setting == "required" or installed or answering:
        return Resolution(state="refused", missing=missing, refusal="Code execution is refused because the sandbox is "
                          + ("required" if setting == "required" else "installed but unusable")
                          + " and this server lacks " + "; ".join(missing) + f". {howto}", **common)
    lead = "No sandbox is set up on this server" if linux else "This server has no sandbox mechanism (it is not a Linux host)"
    return Resolution(state="best_effort", missing=missing, warning=f"{lead}, so notebook code and hosted apps run without isolation and can read "
                      f"everything the Lakehouse Studio service user can read. {howto}", **common)


# ---------------------------------------------------------------- environment

def validate_env(env: dict[str, str], *, sandboxed: bool) -> None:
    """SandboxError (naming the variable, never its value) for an invalid name, a value that is not text, a NUL byte, an oversized environment, or in a
    sandbox a variable that changes how the dynamic loader works."""
    total = 0
    for name, value in env.items():
        if not isinstance(name, str) or not ENV_NAME.match(name):
            raise SandboxError(f"The environment variable name '{str(name)[:40]}' is not valid: use letters, digits and underscores, not starting with a digit.")
        if not isinstance(value, str) or "\x00" in value:
            raise SandboxError(f"The environment variable {name} must hold text without NUL characters.")
        if sandboxed and (name in FORBIDDEN_ENV or name.startswith(FORBIDDEN_PREFIXES)):
            raise SandboxError(f"The environment variable {name} cannot be passed into the sandbox because it changes how programs load code. Remove it from the environment's variables.")
        total += len(name) + len(value) + 2
    if total > MAX_ENV_BYTES:
        raise SandboxError(f"The environment variables total {total // 1024} KB, which is over the {MAX_ENV_BYTES // 1024} KB the sandbox accepts. Remove some variables.")


def _locale() -> dict[str, str]:
    return {k: os.environ[k] for k in _PASS_THROUGH if k in os.environ}


def kernel_env(layout: workspace.RunLayout, *, sandboxed: bool, api_base: str, layers: Iterable[dict[str, str]] = (), python_path: Iterable[str] = ()) -> dict[str, str]:
    """A kernel's environment: locale, then the layers (the environment's own variables), then the fixed values, which win. Never a copy of os.environ."""
    env = _locale()
    for layer in layers:
        env.update(layer)
    env.update({
        "PATH": SANDBOX_PATH if sandboxed else LOCAL_KERNEL_PATH, "HOME": str(layout.home), "TMPDIR": "/tmp" if sandboxed else str(layout.tmp),
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1", "MPLBACKEND": "Agg", "MPLCONFIGDIR": str(layout.home / ".config" / "matplotlib"),
    })
    if sandboxed:
        env["LAKEHOUSE_API_SOCKET"] = str(layout.sock)  # the unit has no loopback network; the platform's bridge answers on this socket
    else:
        env["LAKEHOUSE_API_URL"] = api_base
    path = [p for p in python_path if p]
    if path:
        env["PYTHONPATH"] = os.pathsep.join(path)
    return env


def app_env(*, sandboxed: bool, home: Path, layers: Iterable[dict[str, str]]) -> dict[str, str]:
    """A hosted app's environment. Unsandboxed it is the allowlist `subprocess_env.scrubbed` always gave apps; sandboxed it is the small fixed base, so the
    API's PATH, VIRTUAL_ENV and proxy settings do not leak in. `layers` (the environment's variables, the app's own, resources, platform values) go on top."""
    if not sandboxed:
        return subprocess_env.scrubbed(*layers)
    env = {**_locale(), "PATH": SANDBOX_PATH, "HOME": str(home), "TMPDIR": "/tmp"}
    for layer in layers:
        env.update(layer)
    return env


# ---------------------------------------------------------------- limits, network, python

def limits_for(kind: str, *, ceilings: dict[str, int] | None = None, **cap: int | None) -> Limits:
    """The limits of `kind` from the settings, lowered to any `cap` the caller passes (for example a kernel's operator-set memory limit) and to the
    helper's ceilings. A cap only ever lowers a value."""
    values = dict(store.get()["limits"][kind])
    for name, value in cap.items():
        if value is not None and name in values:
            values[name] = min(values[name], value)
    for name, ceiling in (ceilings or {}).items():
        if name in values and isinstance(ceiling, int) and not isinstance(ceiling, bool) and ceiling > 0:
            values[name] = min(values[name], ceiling)
    return Limits(**values)


# What a unit sees without being given it. /usr/local is NOT here: a uv-managed Python on a provisioned server lives in /usr/local/lib/uv-python, and the helper only lets a
# program run from a folder that is among the paths the spec passes, so a bare "/usr" prefix made the platform's own interpreter fail to start (exit 203, found on a fresh VM).
SYSTEM_ROOTS = ("/usr/bin", "/usr/sbin", "/usr/lib", "/usr/libexec", "/usr/share", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/etc")  # these and everything below them
SYSTEM_EXACT = ("/usr", "/usr/local", "/usr/local/lib")  # exactly these folders only, never their children: a distribution Python has base prefix /usr (not bound as a whole), while /usr/local/lib/uv-python is a real Python home that must be bound


def is_system_path(path: str) -> bool:
    """True for what a unit already has without being given it: the system folders and everything below them, and the bare /usr, /usr/local and /usr/local/lib folders (matched
    exactly, never by prefix, so /usr/local/lib/uv-python is NOT system)."""
    return path in SYSTEM_EXACT or any(path == s or path.startswith(s + os.sep) for s in SYSTEM_ROOTS)

def symlink_dirs(path: str) -> list[str]:
    """The directories that hold a symbolic link on the way to `path` (a link in a directory component counts). A venv's `python` points at
    `.../python/cpython-3.13-linux-x86_64-gnu/bin/python3.13` where the middle name is itself a link to the versioned directory: a unit that is given
    only the real directory cannot follow the first link, so the directory holding the link has to be there too."""
    found: list[str] = []
    todo = [p for p in os.path.abspath(path).split(os.sep) if p]
    resolved = os.sep
    for _ in range(64):  # enough for any real chain; a loop in the links ends here instead of running forever
        if not todo:
            break
        part = todo.pop(0)
        if part == "..":
            resolved = os.path.dirname(resolved)
            continue
        candidate = os.path.join(resolved, part)
        if os.path.islink(candidate):
            if resolved not in found:
                found.append(resolved)
            target = os.readlink(candidate)
            todo = [p for p in target.split(os.sep) if p] + todo
            resolved = os.sep if os.path.isabs(target) else resolved
        else:
            resolved = candidate
    return found


def python_ro_paths() -> list[str]:
    """The interpreter's installation: the virtual environment, the base installation it points at, the real directory of the interpreter binary (a
    uv-managed Python lives outside both) and the directories that hold links on the way there (see `symlink_dirs`). Read-only inside a sandbox. System
    directories are left out: the unit has /usr and the rest already, and the helper only binds paths it was configured to allow."""
    found: list[str] = []
    for candidate in (sys.prefix, sys.base_prefix, os.path.dirname(os.path.realpath(sys.executable)), *symlink_dirs(sys.executable)):
        real = os.path.realpath(candidate)
        if not os.path.isdir(real) or is_system_path(real):
            continue
        if not any(real == f or real.startswith(f + os.sep) for f in found):
            found = [f for f in found if not f.startswith(real + os.sep)] + [real]
    return found


def _existing(paths: Iterable[str | Path], what: str) -> list[str]:
    out: list[str] = []
    for p in paths:
        text = str(p)
        if not os.path.isabs(text) or ".." in Path(text).parts:
            raise SandboxError(f"The sandbox {what} path must be absolute and free of '..'.")
        if not os.path.exists(text):
            raise SandboxError(f"The sandbox {what} path does not exist: {text}")
        if text not in out:
            out.append(text)
    return out


# ---------------------------------------------------------------- specs

def _network() -> tuple[str, list[str]]:
    settings = store.get()
    return settings["network_mode"], list(settings["blocked_cidrs"])


def kernel_spec(layout: workspace.RunLayout, res: Resolution, *, api_base: str, worker_limits: dict[str, int], layers: Iterable[dict[str, str]] = (),
                ro_extra: Iterable[str | Path] = (), python_path_extra: Iterable[str | Path] = (), limits: Limits | None = None, name: str | None = None) -> Spec:
    """The spec of a notebook kernel (also used for job Python and notebook tasks). The worker runs from the `bin/` copy in the run directory; `ro_extra`
    adds read-only paths (the workspace-file snapshot, pip target environments) and `python_path_extra` puts entries on PYTHONPATH (they are bound read-only too).
    `limits` defaults to the configured kernel limits; a caller that lowers one (an operator's memory cap) builds it with `limits_for`."""
    sandboxed = res.sandboxed
    worker = layout.bin / "worker.py"
    path_extra = [str(p) for p in python_path_extra]
    ro = _existing([layout.bin, *python_ro_paths(), *[str(p) for p in ro_extra], *path_extra], "read-only")
    network, blocked = _network()
    env = kernel_env(layout, sandboxed=sandboxed, api_base=api_base, layers=layers, python_path=path_extra)
    spec = Spec(
        kind="kernel", name=name or layout.run_id, argv=[sys.executable, "-u", str(worker), json.dumps(worker_limits)], cwd=str(layout.scratch), env=env,
        rw=layout.rw, ro=ro, network=network, limits=limits or limits_for("kernel", ceilings=res.ceilings), block_cidrs=blocked, stdin=True, stderr="discard")  # type: ignore[arg-type]
    validate_spec(spec, sandboxed=sandboxed)
    return spec


def app_spec(layout: workspace.RunLayout, res: Resolution, *, argv: list[str], env: dict[str, str], port: int, name: str | None = None,
             ro_extra: Iterable[str | Path] = ()) -> Spec:
    """The spec of a hosted app: its own directory is the only writable place, `port` the only port it may bind. The caller built `env` with `app_env`. `ro_extra` adds
    read-only paths (the package environment of the app's requirements.txt, which the caller also puts on PYTHONPATH)."""
    sandboxed = res.sandboxed
    network, blocked = _network()
    spec = Spec(
        kind="app", name=name or layout.run_id, argv=argv, cwd=str(layout.scratch), env=env, rw=[str(layout.root)], ro=_existing([*python_ro_paths(), *[str(p) for p in ro_extra]], "read-only"),
        network=network, limits=limits_for("app", ceilings=res.ceilings), listen_port=port, block_cidrs=blocked, stdin=False, stderr="merge")  # type: ignore[arg-type]
    validate_spec(spec, sandboxed=sandboxed)
    return spec


def validate_spec(spec: Spec, *, sandboxed: bool) -> None:
    """Refuse a spec no runner should see. The checks every runner shares are cheap; the path checks (inside the data directory, no symlink on the way)
    matter when a unit will bind these directories."""
    if not _NAME.match(spec.name or ""):
        raise SandboxError("The sandbox run name is not valid.")
    if spec.kind not in ("kernel", "app", "pip"):
        raise SandboxError(f"Unknown run kind '{spec.kind}'.")
    if spec.network not in ("egress", "none"):
        raise SandboxError("The network mode must be egress or none.")
    if not spec.argv or not all(isinstance(a, str) for a in spec.argv) or not os.path.isabs(spec.argv[0]):
        raise SandboxError("The program to run must be given as an absolute path.")
    if sum(len(a) for a in spec.argv) > MAX_ARG_BYTES or any("\x00" in a for a in spec.argv):
        raise SandboxError("The command line is too long or holds a NUL character.")
    if spec.listen_port is not None and (spec.kind != "app" or not 1024 <= spec.listen_port <= 65535):
        raise SandboxError("Only an app may listen, and only on a port from 1024 to 65535.")
    validate_env(spec.env, sandboxed=sandboxed)
    for label, paths in (("read-write", spec.rw), ("read-only", spec.ro)):
        for p in paths:
            if not os.path.isabs(p) or ".." in Path(p).parts:
                raise SandboxError(f"A sandbox {label} path must be absolute and free of '..'.")
    if not os.path.isabs(spec.cwd) or ".." in Path(spec.cwd).parts or not any(spec.cwd == p or spec.cwd.startswith(p.rstrip(os.sep) + os.sep) for p in (*spec.rw, *spec.ro)):
        raise SandboxError("The working directory must be inside one of the run's directories.")
    if sandboxed:
        for p in spec.rw:
            workspace.reject_symlinks(data_root(), workspace.ensure_under(data_root(), p))
    if spec.limits.memory_mb < 1 or spec.limits.tasks < 1 or spec.limits.open_files < 1:
        raise SandboxError("The limits must be positive.")
