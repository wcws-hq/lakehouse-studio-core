# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Skills: versioned bundles of instructions, a tool allow-list and an optional Python tool module run in a restricted subprocess."""
import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from app.paths import DEFAULT_DATA_ROOT, control_dir, data_dir, data_root
from app.stores import agents as store

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
RUNNER = Path(__file__).with_name("skill_runner.py")
TIMEOUT = 15
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
_introspection: dict[str, tuple[list[dict[str, Any]], str | None]] = {}


class SkillError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _profile() -> str:
    """macOS sandbox profile: no network, no forking, no writes, and no reads under the home directory except the Python install and the runner script.
    Without the home rule a skill could read any file the API user can (source, warehouse files, other projects) through `io.open` or `os`."""
    home = os.path.realpath(Path.home())
    runtime_paths = {os.path.realpath(p) for p in (sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix, Path(sys.executable).parent.parent)}
    allowed = "\n".join(f'(allow file-read* (subpath "{p}"))' for p in sorted(runtime_paths)) + f'\n(allow file-read* (literal "{os.path.realpath(RUNNER)}"))'
    denied = [str(DEFAULT_DATA_ROOT), str(data_root()), str(control_dir()), f"{home}/.ssh", f"{home}/.aws", f"{home}/.config", f"{home}/.gnupg", f"{home}/Library/Keychains"]
    specific = "\n".join(f'(deny file-read* (subpath "{p}"))' for p in denied)
    return (f'(version 1)\n(allow default)\n(deny network*)\n(deny process-fork)\n(deny file-write*)\n(allow file-write* (literal "/dev/null"))\n'
            f'(deny file-read* (subpath "{home}"))\n(allow file-read-metadata (subpath "{home}"))\n{allowed}\n{specific}\n')


def _bwrap_argv(base: list[str]) -> list[str]:
    """Linux: bubblewrap with every namespace unshared (no network, own pid/ipc/uts), a read-only view of the filesystem, and the data
    directories, control plane and credential folders replaced by empty tmpfs mounts."""
    home = os.path.realpath(Path.home())
    hidden = [str(DEFAULT_DATA_ROOT), str(data_root()), str(control_dir()), f"{home}/.ssh", f"{home}/.aws", f"{home}/.config", f"{home}/.gnupg"]
    argv = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
            "--chdir", "/tmp"]
    for path in dict.fromkeys(os.path.realpath(p) for p in hidden):
        if os.path.isdir(path):
            argv += ["--tmpfs", path]
    return [*argv, *base]


def _argv() -> list[str]:
    """The command that runs skill code. It always sits inside an OS sandbox: sandbox-exec on macOS, bubblewrap on Linux. The in-process
    guards of skill_runner.py are not a boundary (`io.open` and `__subclasses__()` get around them), so without a sandbox skills do not run,
    unless an operator who accepts that sets LAKEHOUSE_ALLOW_UNSANDBOXED_SKILLS=1."""
    base = [sys.executable, "-I", "-S", str(RUNNER)]
    if sys.platform == "darwin" and os.path.exists(SANDBOX_EXEC):
        return [SANDBOX_EXEC, "-p", _profile(), *base]
    if sys.platform.startswith("linux") and shutil.which("bwrap"):
        return _bwrap_argv(base)
    if os.environ.get("LAKEHOUSE_ALLOW_UNSANDBOXED_SKILLS") == "1":
        return base
    raise SkillError("Skill code needs an operating system sandbox (sandbox-exec on macOS, bubblewrap on Linux) and none is available on this host. "
                     "Install bubblewrap, or set LAKEHOUSE_ALLOW_UNSANDBOXED_SKILLS=1 to run skills without isolation.", 503)


def _run(payload: dict[str, Any]) -> dict[str, Any]:
    with_tmp = data_dir("agents", "skill-tmp")
    env = {"PATH": "/usr/bin:/bin", "PYTHONIOENCODING": "utf-8", "TMPDIR": str(with_tmp)}
    try:
        argv = _argv()
    except SkillError as e:
        return {"ok": False, "error": str(e), "stdout": "", "launch_failed": True}
    try:
        p = subprocess.run(argv, input=json.dumps(payload), capture_output=True, text=True, timeout=TIMEOUT, env=env, cwd=str(with_tmp))
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"The skill ran longer than {TIMEOUT} seconds and was stopped", "stdout": ""}
    lines = [ln for ln in p.stdout.splitlines() if ln.startswith("{")]
    if not lines:
        if p.returncode < 0:
            return {"ok": False, "error": "The skill used more than 10 seconds of CPU time or memory and was stopped", "stdout": ""}
        tail = (p.stderr or p.stdout).strip().splitlines()[-3:]
        return {"ok": False, "error": "The skill process failed: " + " ".join(tail)[:400], "stdout": "", "launch_failed": True}
    return json.loads(lines[-1])


def introspect(code: str | None) -> tuple[list[dict[str, Any]], str | None]:
    """(tools, error) for a Python module; cached by content because it costs a subprocess."""
    if not code or not code.strip():
        return [], None
    key = hashlib.sha256(code.encode()).hexdigest()
    if key not in _introspection:
        res = _run({"mode": "introspect", "code": code})
        outcome = (res.get("tools", []), None if res.get("ok") else res.get("error"))
        if res.get("launch_failed"):  # the interpreter or sandbox could not start: say so now, but look again next time
            return outcome
        _introspection[key] = outcome
    return _introspection[key]


def call_tool(code: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    t0 = time.perf_counter()
    res = _run({"mode": "call", "code": code, "tool": tool, "args": args})
    return {"ok": bool(res.get("ok")), "result": res.get("result"), "error": res.get("error"), "stdout": res.get("stdout", ""),
            "duration_ms": round((time.perf_counter() - t0) * 1000)}


async def acall_tool(code: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    return await asyncio.to_thread(call_tool, code, tool, args)


def public(skill: dict[str, Any]) -> dict[str, Any]:
    tools, err = introspect(skill.get("python_code"))
    return {**skill, "tools": tools, "tools_error": err}


def _check_allowed(allowed: list[str]) -> list[str]:
    ok = re.compile(r"^(sql|mcp:[^:]+:[^:]+|vector:[A-Za-z0-9_]+|vyx:[A-Za-z0-9_-]+)$")
    bad = [a for a in allowed if not ok.match(a)]
    if bad:
        raise SkillError(f"Unknown tool reference(s): {', '.join(bad)}. Use sql, mcp:<server_id>:<tool>, vector:<index> or vyx:<space_id>")
    return list(dict.fromkeys(allowed))


def validate(body: dict[str, Any]) -> dict[str, Any]:
    desc = (body.get("description") or "").strip()
    if not desc:
        raise SkillError("A skill needs a description so agents know when to use it")
    return {"description": desc, "instructions": (body.get("instructions") or "").strip(), "allowed_tools": _check_allowed(body.get("allowed_tools") or []),
            "python_code": (body.get("python_code") or "").strip() or None}


def create(name: str, body: dict[str, Any], user: str) -> dict[str, Any]:
    if not NAME_RE.match(name):
        raise SkillError("Names use lowercase letters, digits, hyphens and underscores, and are 2 to 63 characters")
    try:
        return public(store.create_skill(name, validate(body), user))
    except store.Conflict as e:
        raise SkillError(str(e), 409) from e


def update(name: str, body: dict[str, Any], user: str) -> dict[str, Any]:
    try:
        return public(store.save_skill_version(name, validate(body), user))
    except store.NotFound as e:
        raise SkillError(f"Skill '{name}' not found", 404) from e


def get(name: str, version: int | None = None) -> dict[str, Any]:
    s = store.get_skill(name, version)
    if s is None:
        raise SkillError(f"Skill '{name}' not found", 404)
    return public(s)


def tool_name(skill: str, tool: str) -> str:
    return f"skill__{skill}__{tool}"


