#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the platform side of the code sandbox. Exits non-zero when any check fails. Runs on a laptop: a fake runner stands in for the helper.

    cd backend && uv run python scripts/check_sandbox.py

Against a throwaway LAKEHOUSE_HOME (nothing outside it is touched), with no process started by the sandbox itself:

  policy      the spec of every kind (kernel, app, pip) under both network modes: limits, network rule, listen port, directories; the configured limits are
              lowered by an operator's cap and by the helper's ceilings, never raised
  env         nothing from the API's environment reaches a run (secret-looking variables, AWS and GitHub names, the signing key variable), the fixed values win over
              the environment's own variables, names, values and size are validated, and the dynamic-loader variables are refused inside a sandbox only
  paths       `..` is resolved before the test, a path outside the root or the root itself is refused, a symlink on the way is refused, a spec whose working
              directory or directories are not inside the run is refused
  mode        execution_sandbox auto / required / best_effort against a helper that is absent, down, partial or complete, on Linux and macOS; the ping is cached and
              refreshed; launch uses the helper, the local runner or refuses accordingly
  refusal     the plain sentence for a person, the actionable text (installer, docs anchor, what is missing) for an administrator and nobody else
  warning     best_effort logs one WARNING and records one diagnostic per process start, and every run reports that it was not confined
  bridge      the API socket forwards only POST to the kernel paths (404 and 405 otherwise), caps the body, drops cookies and Authorization, closes each connection, limits
              concurrency and time, and removes its socket
  workspace   prepare never follows a symlink or touches a hard link, repeating it changes nothing, a locked tree is removed (through the helper when needed), a link in
              place of a directory is unlinked, layouts refuse bad names
  store       a missing, damaged or partly invalid settings file falls back to safe defaults and says so once, a bad change is refused and writes nothing, saving the same values
              writes nothing, and a failed write leaves the old file
  kernel      a kernel started through the fake helper gets its API socket, scratch and read-only worker copy, is told apart when the OS ends it, is stopped when its scratch
              grows past the limit, and a refusal reaches the cell as a plain error
  apps        an app log replaced by a symlink is never read, written or truncated through; a sandboxed app's output is copied into the log with secrets masked;
              an app recorded without a pid is shown as stopped, with a line in its log, after a restart
  serving     a model serving endpoint starts as a sandbox unit of its own (its directory, its port, only the guard on its path, none of the platform's directories or environment), starting
              and stopping twice are idempotent, without a sandbox it is wrapped by the apps' supervisor and says it is unsandboxed, under required it refuses with the plain sentence
  imports     a kernel's spec binds a read-only snapshot of the run-as person's workspace folder and puts it on PYTHONPATH, a person with no access gets an empty or no
              snapshot, the next cell sees a file saved meanwhile, a second build is a no-op, a job kernel imports as the run-as person, a Python task's folder is validated
  api         GET /api/sandbox/status for a Viewer and an administrator, settings for administrators only, a bad value is a 400, a change is audited, the same change again is not
"""
import atexit
import contextlib
import grp
import http.client
import http.server
import io
import json
import logging
import os
import shutil
import socket
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

HOME = os.path.realpath(tempfile.mkdtemp(prefix="lh-sbx-", dir="/tmp"))  # short, because a unix socket path is limited to about 100 bytes; /tmp is a link on macOS
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR", "LAKEHOUSE_SANDBOX_SOCKET"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["LAKEHOUSE_SANDBOX_GROUP"] = grp.getgrgid(os.getgid()).gr_name  # a group this user can chgrp to, so the group handling is exercised
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app import sandbox  # noqa: E402
from app.apps import manager as apps_manager  # noqa: E402
from app.kernel import manager as kernel_manager  # noqa: E402
from app.main import app  # noqa: E402
from app.paths import data_root  # noqa: E402
from app.sandbox import bridge, policy, store, workspace  # noqa: E402
from app.sandbox.fake_runner import FakeRunner, Script  # noqa: E402
from app.sandbox.spec import Exit, SandboxError, SandboxRefused, Spec  # noqa: E402
from app.secrets_manager import Redactor  # noqa: E402
from app.stores import apps as apps_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def raises(exc, fn, *args, **kw) -> Exception | None:
    try:
        fn(*args, **kw)
    except exc as e:
        return e
    return None


def configure(mode: str = "auto", network: str = "egress") -> None:
    store.update({"execution_sandbox": mode, "network_mode": network})
    sandbox.reset()


def helper(**kw) -> FakeRunner:
    h = FakeRunner.helper(**kw)
    return h


def mounted(linux: bool, h: FakeRunner | None, local: FakeRunner | None = None) -> FakeRunner:
    local = local or FakeRunner.local()
    sandbox.install(helper=h, local=local, linux=linux)
    return local


# ---------------------------------------------------------------- policy

def section_policy() -> None:
    print("policy")
    res = sandbox.Resolution(setting="auto", state="sandboxed", mechanism="helper")
    for network in ("egress", "none"):
        configure("auto", network)
        store.update({"blocked_cidrs": ["10.0.0.0/8"]})
        layout = workspace.run_layout("kernel", "nb1-abc123", "alice")
        workspace.materialize(layout, kernel_manager._worker_paths())
        spec = policy.kernel_spec(layout, res, api_base="http://127.0.0.1:8000", worker_limits={"open_files": 10}, layers=[{"MY_VAR": "1"}])
        check(f"kernel/{network}: network and blocked ranges come from the settings", spec.network == network and spec.block_cidrs == ["10.0.0.0/8"], str(spec.network))
        check(f"kernel/{network}: stdin piped, stderr discarded, no listen port", spec.stdin and spec.stderr == "discard" and spec.listen_port is None)
        check(f"kernel/{network}: writable only in its run directory and the person's scratch", sorted(spec.rw) == sorted([str(layout.root), str(layout.scratch)]) and spec.cwd == str(layout.scratch), str(spec.rw))
        check(f"kernel/{network}: worker copy and interpreter are read-only, program is the interpreter", str(layout.bin) in spec.ro and sys.prefix in [os.path.realpath(p) for p in spec.ro] + [sys.prefix]
              and spec.argv[0] == sys.executable and spec.argv[2] == str(layout.bin / "worker.py"), str(spec.ro))
        check(f"kernel/{network}: API reached through the socket, not a URL", spec.env.get("LAKEHOUSE_API_SOCKET") == str(layout.sock) and "LAKEHOUSE_API_URL" not in spec.env)
        app_layout = workspace.run_layout("app", "ab12cd34")
        app_layout.root.mkdir(parents=True, exist_ok=True)
        aspec = policy.app_spec(app_layout, res, argv=[sys.executable, "-m", "x"], env={"A": "b"}, port=8601)
        check(f"app/{network}: listens on its port only, own directory only, no stdin, merged output", aspec.listen_port == 8601 and aspec.rw == [str(app_layout.root)]
              and not aspec.stdin and aspec.stderr == "merge" and aspec.network == network and aspec.cwd == str(app_layout.root), str(aspec.rw))
        pip = Spec(kind="pip", name="pip-1", argv=[sys.executable, "-m", "pip"], cwd=str(layout.scratch), env={}, rw=[str(layout.scratch)], network=network,  # type: ignore[arg-type]
                   limits=policy.limits_for("pip"))
        check(f"pip/{network}: a pip spec validates and carries its own default limits", raises(SandboxError, policy.validate_spec, pip, sandboxed=True) is None and pip.limits.scratch_mb == 4096)
    kernel_limits, app_limits = policy.limits_for("kernel"), policy.limits_for("app")
    check("limits differ per kind", kernel_limits.memory_mb == 4096 and app_limits.memory_mb == 2048 and policy.limits_for("pip").tasks == 256)
    check("an operator cap only lowers a limit", policy.limits_for("kernel", memory_mb=1024).memory_mb == 1024 and policy.limits_for("kernel", memory_mb=99999).memory_mb == 4096)
    check("the helper's ceilings lower a limit and never raise it", policy.limits_for("kernel", ceilings={"memory_mb": 512, "tasks": 99999}).memory_mb == 512
          and policy.limits_for("kernel", ceilings={"tasks": 99999}).tasks == 256)
    check("a ceiling that is not a plain positive number is ignored", policy.limits_for("kernel", ceilings={"memory_mb": "lots", "tasks": True, "cpu_percent": -5}) == policy.limits_for("kernel"))
    layout = workspace.run_layout("kernel", "nb2-def456", "alice")
    workspace.materialize(layout, kernel_manager._worker_paths())
    extra = Path(HOME) / "sandbox" / "pkgenvs" / "abc"
    extra.mkdir(parents=True, exist_ok=True)
    spec = policy.kernel_spec(layout, res, api_base="http://127.0.0.1:8000", worker_limits={}, ro_extra=[extra], python_path_extra=[extra])
    check("a snapshot or package environment is read-only and on PYTHONPATH", str(extra) in spec.ro and spec.env["PYTHONPATH"] == str(extra))
    check("a read-only path that does not exist is refused", raises(SandboxError, policy.kernel_spec, layout, res, api_base="x", worker_limits={}, ro_extra=[Path(HOME) / "nope"]) is not None)
    check("a relative or '..' read-only path is refused", raises(SandboxError, policy.kernel_spec, layout, res, api_base="x", worker_limits={}, ro_extra=["rel/path"]) is not None
          and raises(SandboxError, policy.kernel_spec, layout, res, api_base="x", worker_limits={}, ro_extra=[str(extra) + "/../abc"]) is not None)
    local = sandbox.Resolution(setting="best_effort", state="best_effort", mechanism="none")
    lspec = policy.kernel_spec(layout, local, api_base="http://127.0.0.1:8000", worker_limits={})
    check("unsandboxed kernel: API URL and the old PATH, TMPDIR inside the run directory", lspec.env["LAKEHOUSE_API_URL"] == "http://127.0.0.1:8000" and "LAKEHOUSE_API_SOCKET" not in lspec.env
          and lspec.env["PATH"] == "/usr/bin:/bin:/usr/sbin:/sbin" and lspec.env["TMPDIR"] == str(layout.tmp))
    check("sandboxed kernel: private /tmp and the short PATH", spec.env["TMPDIR"] == "/tmp" and spec.env["PATH"] == "/usr/bin:/bin")
    # A venv whose python is a link into a uv-managed install through a versioned alias directory (also a link): the unit needs the directory holding the alias.
    uv = Path(HOME) / "uvroot" / "python"
    (uv / "cpython-3.13.1-linux" / "bin").mkdir(parents=True, exist_ok=True)
    (uv / "cpython-3.13.1-linux" / "bin" / "python3.13").write_text("")
    (uv / "cpython-3.13-linux").symlink_to(uv / "cpython-3.13.1-linux")
    venv = Path(HOME) / "uvroot" / "venv"
    (venv / "bin").mkdir(parents=True, exist_ok=True)
    (venv / "bin" / "python").symlink_to(uv / "cpython-3.13-linux" / "bin" / "python3.13")
    check("symlink_dirs: the directory holding the alias is found, and the link in the venv", policy.symlink_dirs(str(venv / "bin" / "python")) == [str(venv / "bin"), str(uv)], str(policy.symlink_dirs(str(venv / "bin" / "python"))))
    check("symlink_dirs: a path without links has none", policy.symlink_dirs(str(uv / "cpython-3.13.1-linux" / "bin")) == [])
    (Path(HOME) / "loop").symlink_to(Path(HOME) / "loop")
    check("symlink_dirs: a link loop ends instead of running forever", isinstance(policy.symlink_dirs(str(Path(HOME) / "loop" / "x")), list))
    with mock.patch.object(sys, "executable", str(venv / "bin" / "python")), mock.patch.object(sys, "prefix", str(venv)), mock.patch.object(sys, "base_prefix", str(uv / "cpython-3.13.1-linux")):
        found = policy.python_ro_paths()
    check("python_ro_paths: the venv and the whole uv python folder (alias included), once each", sorted(found) == sorted([os.path.realpath(venv), os.path.realpath(uv)]), str(found))
    with mock.patch.object(sys, "executable", str(venv / "bin" / "python")), mock.patch.object(sys, "prefix", str(venv)), mock.patch.object(sys, "base_prefix", "/usr"):
        found = policy.python_ro_paths()
    check("python_ro_paths: a system Python under /usr is not listed (the unit has it already)", all(not p.startswith("/usr") for p in found) and os.path.realpath(venv) in found, str(found))
    check("is_system_path: /usr/bin, /usr/lib/python3 and the bare /usr, /usr/local, /usr/local/lib are system", all(policy.is_system_path(p) for p in ("/usr", "/usr/local", "/usr/local/lib", "/usr/bin", "/usr/lib/python3.12", "/lib/x86_64-linux-gnu", "/etc/ssl")))
    check("is_system_path: a uv Python home under /usr/local/lib is NOT system (the interpreter failed to start with exit 203 on a fresh server when it was)",
          not any(policy.is_system_path(p) for p in ("/usr/local/lib/uv-python", "/usr/local/lib/uv-python/cpython-3.13.16-linux-x86_64-gnu", "/usr/local/share/python", "/srv/lakehouse/data")))

# ---------------------------------------------------------------- env

def section_env() -> None:
    print("env")
    secrets = {"AWS_SECRET_ACCESS_KEY": "aws-secret-zz91", "GITHUB_TOKEN": "ghp_leaktest9", "OPENAI_API_KEY": "sk-leaktest9", "LAKEHOUSE_SIGNING_KEY": "signing-leaktest9",
               "LAKEHOUSE_SECRET_KEY": "sk2-leaktest9", "DATABASE_URL": "postgres://u:leaktest9@h/db", "HTTPS_PROXY": "http://user:leaktest9@proxy:3128"}
    with mock.patch.dict(os.environ, {**secrets, "LANG": "en_US.UTF-8", "TZ": "UTC"}):
        sbx = sandbox.Resolution(setting="auto", state="sandboxed", mechanism="helper")
        loc = sandbox.Resolution(setting="best_effort", state="best_effort", mechanism="none")
        layout = workspace.run_layout("kernel", "env1-aaa111", "alice")
        workspace.materialize(layout, kernel_manager._worker_paths())
        alayout = workspace.run_layout("app", "ab12cd35")
        alayout.root.mkdir(parents=True, exist_ok=True)
        specs = {
            "kernel sandboxed": policy.kernel_spec(layout, sbx, api_base="http://x:1", worker_limits={}).env,
            "kernel local": policy.kernel_spec(layout, loc, api_base="http://x:1", worker_limits={}).env,
            "app sandboxed": policy.app_env(sandboxed=True, home=alayout.root, layers=[{"X": "1"}]),
            "app local": policy.app_env(sandboxed=False, home=alayout.root, layers=[{"X": "1"}]),
        }
        for label, env in specs.items():
            leaked = [k for k, v in env.items() if (any(s in v for s in secrets.values()) or k in secrets) and not (label == "app local" and k == "HTTPS_PROXY")]  # apps always got the proxy variables
            check(f"{label}: nothing secret from the API's environment is passed on", not leaked, str(leaked))
        check("kernel keeps locale and timezone", specs["kernel sandboxed"].get("LANG") == "en_US.UTF-8" and specs["kernel sandboxed"].get("TZ") == "UTC")
        check("sandboxed app does not inherit the API's proxy variables, PATH or VIRTUAL_ENV", "HTTPS_PROXY" not in specs["app sandboxed"] and specs["app sandboxed"]["PATH"] == "/usr/bin:/bin"
              and "VIRTUAL_ENV" not in specs["app sandboxed"])
    env = policy.kernel_env(workspace.run_layout("kernel", "env2-bbb222", "alice"), sandboxed=True, api_base="http://x", layers=[{"PATH": "/evil", "HOME": "/root", "TMPDIR": "/x"}])
    check("the environment's own variables cannot replace PATH, HOME or TMPDIR", env["PATH"] == "/usr/bin:/bin" and env["HOME"] != "/root" and env["TMPDIR"] == "/tmp")
    ok = lambda env, sandboxed=True: raises(SandboxError, policy.validate_env, env, sandboxed=sandboxed)  # noqa: E731
    check("a valid environment passes", ok({"A_1": "x", "_b": "y"}) is None)
    for bad in ("1ABC", "A-B", "", "A B", "ÄB"):
        check(f"name {bad!r} is refused", ok({bad: "x"}) is not None)
    check("a non-text value is refused", ok({"A": 1}) is not None)  # type: ignore[dict-item]
    check("a NUL byte in a value is refused, naming the variable and not the value", "TOKEN" in str(ok({"TOKEN": "a\x00b"})) and "a\x00b" not in str(ok({"TOKEN": "a\x00b"})))
    big = {f"V{i}": "x" * 1000 for i in range(60)}
    check("an environment over the size cap is refused", ok(big) is not None and "Remove some" in str(ok(big)))
    for name in ("LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT", "GCONV_PATH", "DYLD_INSERT_LIBRARIES", "LD_SOMETHING_NEW"):
        check(f"{name} is refused in a sandbox", ok({name: "/x"}) is not None)
    check("the same names are left alone when nothing is sandboxed", ok({"LD_PRELOAD": "/x"}, sandboxed=False) is None)
    check("the refusal never contains the value", "/evil/secret" not in str(ok({"LD_PRELOAD": "/evil/secret"})))


# ---------------------------------------------------------------- paths

def section_paths() -> None:
    print("paths")
    root = Path(HOME) / "pathroot"
    (root / "a" / "b").mkdir(parents=True, exist_ok=True)
    outside = Path(HOME) / "outside"
    outside.mkdir(exist_ok=True)
    (root / "link").symlink_to(outside)
    (root / "a" / "dirlink").symlink_to(root / "a" / "b")
    check("a path inside the root is accepted", workspace.ensure_under(root, root / "a" / "b") == root / "a" / "b")
    check("'..' is resolved before the test: an escape is refused", raises(SandboxError, workspace.ensure_under, root, root / "a" / ".." / ".." / "outside") is not None)
    check("'..' that stays inside is accepted as the normalised path", workspace.ensure_under(root, root / "a" / "x" / ".." / "b") == root / "a" / "b")
    check("a sibling that shares the root's prefix is outside", raises(SandboxError, workspace.ensure_under, root, str(root) + "-evil/x") is not None)
    check("the root itself is refused", raises(SandboxError, workspace.ensure_under, root, root) is not None)
    check("an absolute path elsewhere is refused", raises(SandboxError, workspace.ensure_under, root, "/etc/passwd") is not None)
    check("a symlink component is refused", raises(SandboxError, workspace.reject_symlinks, root, root / "link" / "x") is not None)
    check("a symlink to a directory inside the root is refused too", raises(SandboxError, workspace.reject_symlinks, root, root / "a" / "dirlink" / "c") is not None)
    check("a plain path and a path that does not exist yet pass", raises(SandboxError, workspace.reject_symlinks, root, root / "a" / "b") is None
          and raises(SandboxError, workspace.reject_symlinks, root, root / "a" / "new" / "deeper") is None)
    base = dict(kind="kernel", name="k1", argv=[sys.executable], env={})
    run = Path(HOME) / "sandbox" / "kernels" / "paths1"
    run.mkdir(parents=True, exist_ok=True)
    good = Spec(cwd=str(run), rw=[str(run)], **base)
    check("a spec whose working directory is in its run is accepted", raises(SandboxError, policy.validate_spec, good, sandboxed=True) is None)
    for label, spec in (
        ("cwd outside every directory", Spec(cwd="/tmp", rw=[str(run)], **base)),
        ("cwd that only shares a prefix", Spec(cwd=str(run) + "-x", rw=[str(run)], **base)),
        ("cwd with ..", Spec(cwd=str(run) + "/../x", rw=[str(run)], **base)),
        ("relative cwd", Spec(cwd="x", rw=[str(run)], **base)),
        ("relative rw", Spec(cwd=str(run), rw=["x"], **base)),
        ("rw with ..", Spec(cwd=str(run), rw=[str(run), str(run) + "/../.."], **base)),
        ("relative program", Spec(kind="kernel", name="k1", argv=["python"], env={}, cwd=str(run), rw=[str(run)])),
        ("bad name", Spec(kind="kernel", name="Bad Name", argv=[sys.executable], env={}, cwd=str(run), rw=[str(run)])),
        ("listen port on a kernel", Spec(cwd=str(run), rw=[str(run)], listen_port=8700, **base)),
        ("port below 1024 on an app", Spec(kind="app", name="a1", argv=[sys.executable], env={}, cwd=str(run), rw=[str(run)], listen_port=80)),
        ("unknown network", Spec(cwd=str(run), rw=[str(run)], network="wide", **base)),  # type: ignore[arg-type]
    ):
        check(f"validate_spec refuses: {label}", raises(SandboxError, policy.validate_spec, spec, sandboxed=True) is not None)
    planted = Path(HOME) / "sandbox" / "kernels" / "planted"
    planted.symlink_to(outside)
    check("a writable directory that is a symlink under the data root is refused", raises(SandboxError, policy.validate_spec, Spec(cwd=str(planted), rw=[str(planted)], **base), sandboxed=True) is not None)
    check("the same spec is only checked for symlinks when a unit will bind it", raises(SandboxError, policy.validate_spec, Spec(cwd=str(planted), rw=[str(planted)], **base), sandboxed=False) is None)
    check("a writable directory outside the data root is refused in a sandbox", raises(SandboxError, policy.validate_spec, Spec(cwd="/tmp", rw=["/tmp"], **base), sandboxed=True) is not None)
    check("run names and person ids that could escape a directory are refused", all(raises(SandboxError, workspace.run_layout, "kernel", n, "alice") is not None for n in ("../x", "a/b", "", "A", "x" * 41))
          and all(raises(SandboxError, workspace.run_layout, "kernel", "ok-1", p) is not None for p in ("..", "../x", "a/b", ".hidden", "x" * 81)))
    check("a missing person falls back to a fixed scratch name", workspace.run_layout("kernel", "ok-1", None).scratch.parts[-2] == "anonymous")


# ---------------------------------------------------------------- mode

def section_mode() -> None:
    print("mode")
    full = {"namespaces": True, "cgroup_limits": True, "ip_filter": True, "socket_bind_filter": True, "loopback_filter": False, "dynamic_user": True}
    partial = {**full, "cgroup_limits": False}
    cases = [
        # setting, linux, helper, expected state, expected mechanism
        ("auto", False, helper(), "best_effort", "none"),
        ("auto", True, None, "best_effort", "none"),
        ("auto", True, helper(), "sandboxed", "helper"),
        ("auto", True, helper(capabilities=partial), "refused", "helper"),
        ("auto", True, helper(capabilities={}), "refused", "helper"),
        ("required", False, helper(), "refused", "none"),
        ("required", True, None, "refused", "none"),
        ("required", True, helper(), "sandboxed", "helper"),
        ("required", True, helper(capabilities=partial), "refused", "helper"),
        ("best_effort", False, None, "best_effort", "none"),
        ("best_effort", True, None, "best_effort", "none"),
        ("best_effort", True, helper(), "best_effort", "helper"),
        ("best_effort", True, helper(capabilities=partial), "best_effort", "helper"),
    ]
    for setting, linux, h, state, mechanism in cases:
        configure(setting)
        mounted(linux, h)
        res = sandbox.resolve()
        label = f"{setting} on {'linux' if linux else 'macOS'} with " + ("no helper" if h is None else "a complete helper" if h.capabilities.get("cgroup_limits") and h.capabilities else "a partial helper")
        check(f"{label}: {state}", res.state == state and res.mechanism == mechanism and sandbox.effective_mode() == state, f"{res.state}/{res.mechanism}")
    down = helper()
    down.down = "the helper socket refused the connection"
    for setting, state in (("auto", "refused"), ("required", "refused"), ("best_effort", "best_effort")):
        configure(setting)
        mounted(True, down)
        check(f"{setting}: an installed helper that does not answer is {state}, never taken for absent", sandbox.resolve().state == state)
    configure("auto")
    mounted(True, down)
    check("the reason the helper did not answer is kept for the administrator", "refused the connection" in (sandbox.resolve().refusal or ""))
    configure("auto")
    h = helper()
    mounted(True, h)
    sandbox.resolve(), sandbox.resolve(), sandbox.resolve()
    check("the ping is cached", h.pings == 1, str(h.pings))
    sandbox.resolve(refresh=True)
    check("refresh pings again", h.pings == 2)
    h.down = "gone"
    check("a cached answer is kept until it expires", sandbox.resolve().state == "sandboxed")
    with mock.patch.object(sandbox, "PING_TTL", 0.0):
        check("after the cache expires a helper that went down is noticed", sandbox.resolve().state == "refused")
    h.down = None
    check("and one that came back is noticed on refresh", sandbox.resolve(refresh=True).state == "sandboxed")
    check("capabilities are exposed on the resolution", sandbox.resolve().capabilities == full and sandbox.resolve().helper_version == "fake-1")
    # launch follows the resolution
    spec = Spec(kind="kernel", name="k1", argv=[sys.executable], env={}, cwd=str(Path(HOME) / "sandbox" / "kernels" / "paths1"), rw=[str(Path(HOME) / "sandbox" / "kernels" / "paths1")])
    for setting, linux, h2, want in (("auto", True, helper(), "helper"), ("best_effort", True, helper(), "local"), ("auto", False, None, "local")):
        configure(setting)
        loc = mounted(linux, h2)
        handle = sandbox.launch(spec)
        used_helper = h2 is not None and len(h2.launched) == 1
        check(f"launch under {setting} on {'linux' if linux else 'macOS'} goes to the {want} runner", (want == "helper") == used_helper and (want == "local") == (len(loc.launched) == 1)
              and sandbox.unsandboxed(handle) == (want == "local"))
    configure("required")
    mounted(False, None)
    check("launch refuses under required without a mechanism, and starts nothing", isinstance(raises(SandboxRefused, sandbox.launch, spec), SandboxRefused))
    configure("auto")
    h3 = helper()
    loc = mounted(True, h3)
    stale = sandbox.resolve()
    h3.down = "gone"
    sandbox.reset()
    check("a resolution made while the helper was up is not trusted when it fails at start", raises(SandboxError, sandbox.launch, spec, resolution=stale) is not None and not loc.launched)


# ---------------------------------------------------------------- refusal

def section_refusal() -> None:
    print("refusal")
    configure("required")
    mounted(False, None)
    spec = Spec(kind="kernel", name="k1", argv=[sys.executable], env={}, cwd="/x", rw=["/x"])
    err = raises(SandboxRefused, sandbox.launch, spec)
    check("a person gets the plain sentence", err is not None and str(err) == "Code execution is turned off on this server until an administrator finishes the sandbox setup.", str(err))
    admin_text = getattr(err, "admin", "")
    check("it never mentions paths or tools", err is not None and "install" not in str(err) and "/" not in str(err))
    check("an administrator is told what is missing, what to run and where to read", "no sandbox mechanism" in admin_text and "deploy/sandbox/install-sandbox.sh" in admin_text
          and "docs/deploy.md#run-user-code-in-a-sandbox" in admin_text, admin_text)
    configure("required")
    mounted(True, None)
    check("a Linux host without the helper says the helper is missing", "helper, which is not installed" in (sandbox.resolve().refusal or ""))
    partial = helper(capabilities={"namespaces": True, "cgroup_limits": False, "ip_filter": False})
    mounted(True, partial)
    text = sandbox.resolve().refusal or ""
    check("missing capabilities are named", "cgroup_limits" in text and "ip_filter" in text and "namespaces" not in text, text)
    person, admin = sandbox.status(admin=False), sandbox.status(admin=True)
    check("status for a person has the state and the plain sentence only", set(person) == {"state", "sandboxed", "message"} and person["state"] == "refused"
          and person["message"] == str(err), str(person))
    check("status for an administrator adds capabilities, version, what is missing and the fix", admin["capabilities"] == partial.capabilities and admin["helper_version"] == "fake-1"
          and admin["missing"] and "install-sandbox.sh" in admin["refusal"] and admin["docs"].endswith("#run-user-code-in-a-sandbox"), str(admin)[:300])
    check("status for an administrator names the capabilities that 'required' demands", admin["required_capabilities"] == ["namespaces", "cgroup_limits", "ip_filter"], str(admin.get("required_capabilities")))
    configure("auto")
    mounted(True, helper())
    check("status says sandboxed with no message", sandbox.status() == {"state": "sandboxed", "sandboxed": True, "message": None})


# ---------------------------------------------------------------- warning

def section_warning() -> None:
    print("warning")
    configure("best_effort")
    local = mounted(True, None)
    records: list[logging.LogRecord] = []

    class Grab(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    log = logging.getLogger("lakehouse.sandbox")
    handler = Grab(level=logging.DEBUG)
    log.addHandler(handler)
    captured: list[tuple] = []
    spec = Spec(kind="kernel", name="k1", argv=[sys.executable], env={}, cwd=str(Path(HOME) / "sandbox" / "kernels" / "paths1"), rw=[str(Path(HOME) / "sandbox" / "kernels" / "paths1")])
    try:
        with mock.patch.object(sandbox.diagnostics, "capture", lambda *a, **k: captured.append((a, k))):
            handles = [sandbox.launch(spec) for _ in range(3)]
            warned = [r for r in records if r.levelno == logging.WARNING]
            check("best_effort logs one WARNING however many runs start", len(warned) == 1, str(len(warned)))
            check("the warning says what is unprotected and how to fix it", "can read everything" in warned[0].getMessage() and "install-sandbox.sh" in warned[0].getMessage())
            check("one diagnostic is recorded per process start", len(captured) == 1 and captured[0][1].get("source") == "sandbox" and captured[0][1].get("level") == "warning", str(captured))
            check("every run reports that it was not confined", all(sandbox.unsandboxed(h) for h in handles) and len(local.launched) == 3)
            sandbox.reset()
            sandbox.launch(spec)
            check("a new process start warns again", len([r for r in records if r.levelno == logging.WARNING]) == 2 and len(captured) == 2)
            configure("auto")
            mounted(True, helper())
            sandbox.launch(spec)
            check("a sandboxed run neither warns nor records", len([r for r in records if r.levelno == logging.WARNING]) == 2 and len(captured) == 2)
            mounted(True, helper()).launched.clear()
            sandbox.install(helper=None, local=FakeRunner.local(), linux=False)
            configure("auto")
            sandbox.launch(spec)
            check("auto on macOS falls back with the same warning, naming the missing mechanism", "no sandbox mechanism" in [r for r in records if r.levelno == logging.WARNING][-1].getMessage())
    finally:
        log.removeHandler(handler)


# ---------------------------------------------------------------- bridge

class Upstream(http.server.BaseHTTPRequestHandler):
    seen: list[tuple[str, str, dict[str, str], bytes]] = []

    def log_message(self, *args) -> None:
        pass

    def _handle(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        Upstream.seen.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        if self.path == "/slow":
            time.sleep(1.2)
        payload = json.dumps({"ok": True, "echo": len(body)}).encode()
        self.send_response(200 if self.path != "/boom" else 500)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_POST = do_GET = do_PUT = _handle


def talk(path: str, raw: bytes, timeout: float = 5.0) -> tuple[int, dict[str, str], bytes]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(path)
        s.sendall(raw)
        data = b""
        while True:
            try:
                chunk = s.recv(65536)
            except (socket.timeout, ConnectionResetError):
                break
            if not chunk:
                break
            data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    status = int(lines[0].split(" ")[1]) if lines and lines[0] else 0
    return status, {k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:])}, body


def post(path: str, target: str, body: bytes = b"{}", extra: str = "") -> tuple[int, dict[str, str], bytes]:
    return talk(path, f"POST {target} HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n{extra}\r\n".encode() + body)


def section_bridge() -> None:
    print("bridge")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    api = f"http://127.0.0.1:{server.server_address[1]}"
    sock = os.path.join(HOME, "b.sock")
    br = bridge.Bridge(sock, api, allowed=lambda: {"/api/sql/execute", "/slow", "/boom"}).start()
    try:
        check("the socket is group read and write only", stat.S_IMODE(os.stat(sock).st_mode) == 0o660 and stat.S_ISSOCK(os.stat(sock).st_mode))
        status, headers, body = post(sock, "/api/sql/execute", b'{"statement": "select 1"}', "X-Lakehouse-Kernel: cred123\r\nCookie: session=steal\r\nAuthorization: Bearer root\r\nX-Evil: 1\r\n")
        sent = Upstream.seen[-1]
        check("an allowed POST is forwarded and answered", status == 200 and json.loads(body)["echo"] == 25, f"{status} {body[:80]}")
        check("only the content type and the kernel credential go upstream", sent[2].get("x-lakehouse-kernel") == "cred123" and sent[2].get("content-type") == "application/json"
              and not {"cookie", "authorization", "x-evil"} & set(sent[2]), str(sent[2]))
        check("the answer closes the connection", headers.get("connection") == "close")
        check("an upstream error status is passed through", post(sock, "/boom")[0] == 500)
        n = len(Upstream.seen)
        for method in ("GET", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"):
            st, hd, _ = talk(sock, f"{method} /api/sql/execute HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n".encode())
            check(f"{method} on a kernel path is 405 with Allow: POST", st == 405 and hd.get("allow") == "POST" and hd.get("connection") == "close", str(st))
        for target in ("/api/secrets/reveal", "/api/settings/tokens", "/", "/api/sql/execute/", "/api/sql/execute?x=1", "/api/sql/../secrets/use", "//api/sql/execute", "http://evil/api/sql/execute"):
            st, hd, _ = post(sock, target)
            check(f"POST {target} is 404", st == 404 and hd.get("connection") == "close", str(st))
        check("a GET on an unknown path is 404, not 405", talk(sock, b"GET /nope HTTP/1.1\r\nHost: x\r\n\r\n")[0] == 404)
        check("none of those reached the API", len(Upstream.seen) == n)
        too_big = bridge.MAX_BODY + 1
        st, _, _ = talk(sock, f"POST /api/sql/execute HTTP/1.1\r\nHost: x\r\nContent-Length: {too_big}\r\n\r\n".encode())
        check("a body over 16 MiB is 413 before it is read", st == 413)
        full = os.urandom(1024 * 1024)
        check("a 1 MiB body is forwarded whole", post(sock, "/api/sql/execute", full)[0] == 200 and Upstream.seen[-1][3] == full)
        check("a missing Content-Length is 411", talk(sock, b"POST /api/sql/execute HTTP/1.1\r\nHost: x\r\n\r\n")[0] == 411)
        check("a bad Content-Length is 400", talk(sock, b"POST /api/sql/execute HTTP/1.1\r\nHost: x\r\nContent-Length: -1\r\n\r\n")[0] == 400
              and talk(sock, b"POST /api/sql/execute HTTP/1.1\r\nHost: x\r\nContent-Length: 1e3\r\n\r\n")[0] == 400)
        check("a duplicate Content-Length is 400 (request smuggling)", talk(sock, b"POST /api/sql/execute HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\nContent-Length: 40\r\n\r\n{}")[0] == 400)
        check("a chunked body is refused", talk(sock, b"POST /api/sql/execute HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n")[0] == 501)
        check("Expect: 100-continue is refused", talk(sock, b"POST /api/sql/execute HTTP/1.1\r\nHost: x\r\nExpect: 100-continue\r\nContent-Length: 2\r\n\r\n{}")[0] == 501)
        check("a body shorter than announced is 400", talk(sock, b"POST /api/sql/execute HTTP/1.1\r\nHost: x\r\nContent-Length: 50\r\n\r\n{}", timeout=0.6)[0] in (0, 400, 408))
        check("a header flood is refused", talk(sock, b"POST /api/sql/execute HTTP/1.1\r\n" + b"X: 1\r\n" * 100 + b"\r\n")[0] == 431)
        check("an oversized request line is refused", talk(sock, b"POST /" + b"a" * 9000 + b" HTTP/1.1\r\n\r\n")[0] == 414)
        check("something that is not HTTP is 400", talk(sock, b"hello\r\n\r\n")[0] == 400)
        check("an over-long kernel credential is refused", post(sock, "/api/sql/execute", b"{}", "X-Lakehouse-Kernel: " + "a" * 5000 + "\r\n")[0] == 400)
        old = bridge._Handler.timeout
        bridge._Handler.timeout = 0.4
        try:
            check("a client that sends half a request is cut off with 408", talk(sock, b"POST /api/sql/execute HTTP/1.1\r\nHost: x\r\nContent-Length: 10\r\n\r\n12", timeout=3)[0] in (400, 408))
        finally:
            bridge._Handler.timeout = old
        default = bridge.kernel_paths()
        from app.auth import middleware
        check("the default allowlist is the middleware's kernel paths", default == frozenset(middleware.KERNEL_POSTS) and "/api/sql/execute" in default and "/api/secrets/use" in default)
        check("starting a started bridge changes nothing", br.start() is br)
    finally:
        br.close()
        br.close()
    check("close removes the socket, twice is fine", not os.path.exists(sock))
    # concurrency and time
    br2 = bridge.Bridge(sock, api, allowed=lambda: {"/slow", "/api/sql/execute"}, max_connections=1, upstream_timeout=0.5).start()
    try:
        slow: list[int] = []
        t = threading.Thread(target=lambda: slow.append(post(sock, "/slow")[0]))
        t.start()
        time.sleep(0.2)
        st, hd, _ = post(sock, "/api/sql/execute")
        check("a second request while the slot is busy is 503 with Retry-After", st == 503 and "retry-after" in hd, str(st))
        t.join(5)
        check("an upstream that is too slow is 504", slow == [504], str(slow))
    finally:
        br2.close()
    br3 = bridge.Bridge(sock, "http://127.0.0.1:1", allowed=lambda: {"/api/sql/execute"}).start()
    try:
        check("an unreachable API is 502", post(sock, "/api/sql/execute")[0] == 502)
    finally:
        br3.close()
    server.shutdown()
    # setup failures
    open(sock, "w").close()
    err = raises(SandboxError, bridge.Bridge(sock, api).start)
    check("something that is not a socket in the way is refused and left alone", err is not None and os.path.isfile(sock))
    os.unlink(sock)
    stale = socket.socket(socket.AF_UNIX)
    stale.bind(sock)
    stale.close()
    br4 = bridge.Bridge(sock, api).start()
    check("a leftover socket from a dead kernel is replaced", stat.S_ISSOCK(os.stat(sock).st_mode))
    br4.close()
    check("a socket path that is too long is refused with advice", "shorter path" in str(raises(SandboxError, bridge.Bridge(os.path.join(HOME, "x" * 120, "a.sock"), api).start)))
    check("an API address that is not http(s) is refused", raises(SandboxError, bridge.Bridge, sock, "ftp://x") is not None and raises(SandboxError, bridge.Bridge, sock, "nonsense") is not None)


# ---------------------------------------------------------------- workspace

def modes(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def section_workspace() -> None:
    print("workspace")
    run = data_root() / "sandbox" / "kernels" / "ws-1"
    victim_dir = Path(HOME) / "victim"
    victim_dir.mkdir(exist_ok=True)
    victim = victim_dir / "secret.key"
    victim.write_text("key")
    victim.chmod(0o600)
    victim_dir.chmod(0o700)
    run.mkdir(parents=True, exist_ok=True)
    (run / "sub" / "deep").mkdir(parents=True)
    (run / "file.txt").write_text("x")
    (run / "file.txt").chmod(0o644)
    (run / "tool.sh").write_text("#!/bin/sh\n")
    (run / "tool.sh").chmod(0o755)
    (run / "sub" / "deep" / "data.bin").write_text("y")
    (run / "sub" / "deep" / "data.bin").chmod(0o600)
    (run / "setuid").write_text("z")
    (run / "setuid").chmod(0o4755)
    (run / "evil-file-link").symlink_to(victim)
    (run / "sub" / "evil-dir-link").symlink_to(victim_dir)
    os.link(victim, run / "hard-link")
    os.mkfifo(run / "fifo")
    before = {"victim": modes(victim), "victim_dir": modes(victim_dir), "hard": modes(run / "hard-link")}
    sandbox.prepare_workspace(run)
    check("prepare does not touch what a symlink points to", modes(victim) == before["victim"] and modes(victim_dir) == before["victim_dir"], f"{modes(victim):o} {modes(victim_dir):o}")
    check("prepare leaves a hard-linked file alone", modes(run / "hard-link") == before["hard"] and modes(victim) == 0o600)
    check("the symlinks themselves are still there", os.path.islink(run / "evil-file-link") and os.path.islink(run / "sub" / "evil-dir-link"))
    check("directories become group rwx with setgid, at every depth, and the run directory too", all(modes(p) == 0o2770 for p in (run, run / "sub", run / "sub" / "deep")), f"{modes(run):o} {modes(run / 'sub' / 'deep'):o}")
    check("files become group read and write with no access for others", modes(run / "file.txt") == 0o660 and modes(run / "sub" / "deep" / "data.bin") == 0o660, f"{modes(run / 'file.txt'):o}")
    check("an executable stays executable for its group and loses setuid", modes(run / "tool.sh") == 0o770 and modes(run / "setuid") == 0o770, f"{modes(run / 'tool.sh'):o} {modes(run / 'setuid'):o}")
    check("the group is the sandbox group everywhere", all(os.lstat(p).st_gid == os.getgid() for p in (run, run / "sub", run / "file.txt")))
    snapshot = {p: (modes(p), os.lstat(p).st_gid) for p in (run, run / "sub", run / "file.txt", run / "tool.sh")}
    sandbox.prepare_workspace(run)
    check("preparing twice changes nothing", snapshot == {p: (modes(p), os.lstat(p).st_gid) for p in snapshot})
    check("a missing directory is created", (lambda p: (sandbox.prepare_workspace(p), p.is_dir() and modes(p) == 0o2770)[1])(data_root() / "sandbox" / "kernels" / "ws-new"))
    link = data_root() / "sandbox" / "kernels" / "ws-link"
    link.symlink_to(victim_dir)
    check("a symlink as the workspace itself is refused and untouched", raises(SandboxError, sandbox.prepare_workspace, link) is not None and modes(victim_dir) == 0o700)
    link2 = data_root() / "sandbox" / "kernels" / "viaparent"
    link2.symlink_to(victim_dir)
    check("a symlink in the middle of the path is refused", raises(SandboxError, sandbox.prepare_workspace, link2 / "child") is not None and modes(victim_dir) == 0o700 and not (victim_dir / "child").exists())
    check("a path outside the data directory is refused", raises(SandboxError, sandbox.prepare_workspace, "/tmp/lh-not-ours") is not None and raises(SandboxError, sandbox.prepare_workspace, data_root()) is not None)
    # materialize
    layout = workspace.run_layout("kernel", "mat-1", "alice")
    paths = kernel_manager._worker_paths()
    workspace.materialize(layout, paths)
    first = {p.name: p.stat().st_mtime_ns for p in layout.bin.iterdir()}
    workspace.materialize(layout, paths)
    check("materialize puts a flat copy of the worker files in bin and can be repeated", set(first) == {"worker.py", "fsapi.py", "redaction.py"}
          and (layout.bin / "worker.py").read_bytes() == paths[0].read_bytes() and not list(layout.bin.glob("*.part")))
    # removal
    tree = data_root() / "sandbox" / "kernels" / "rm-1"
    (tree / "locked" / "inner").mkdir(parents=True)
    (tree / "locked" / "inner" / "f").write_text("x")
    (tree / "locked").chmod(0o000)
    (tree / "ptr").symlink_to(victim_dir)
    sandbox.remove_tree(tree)
    check("a tree with a locked directory and a link to elsewhere is removed, and the target survives", not tree.exists() and victim.exists() and victim_dir.exists())
    sandbox.remove_tree(tree)
    check("removing a tree that is gone is fine", True)
    stand_in = data_root() / "sandbox" / "kernels" / "rm-2"
    stand_in.symlink_to(victim_dir)
    sandbox.remove_tree(stand_in)
    check("a link where a directory was is unlinked, never followed", not os.path.lexists(stand_in) and victim.exists())
    check("a path outside the data directory is refused by remove_tree", raises(SandboxError, sandbox.remove_tree, "/tmp") is not None and raises(SandboxError, sandbox.remove_tree, str(data_root())) is not None)
    stubborn = data_root() / "sandbox" / "kernels" / "rm-3"
    stubborn.mkdir()
    calls: list[str] = []
    with mock.patch.object(workspace.shutil, "rmtree", lambda *a, **k: None):
        workspace.remove_tree(stubborn, fallback=calls.append)
    check("what this process cannot delete is handed to the fallback once", calls == [str(stubborn)], str(calls))
    h = FakeRunner.helper()
    sandbox.install(helper=h, local=FakeRunner.local(), linux=True)
    with mock.patch.object(workspace.shutil, "rmtree", lambda *a, **k: None):
        sandbox.remove_tree(stubborn)
    check("sandbox.remove_tree asks the helper", h.removed == [str(stubborn)], str(h.removed))
    h.remove = lambda path: (_ for _ in ()).throw(SandboxError("helper said no"))  # type: ignore[method-assign]
    with mock.patch.object(workspace.shutil, "rmtree", lambda *a, **k: None):
        sandbox.remove_tree(stubborn)
    check("a helper that cannot remove it does not raise out of cleanup", True)
    shutil.rmtree(stubborn, ignore_errors=True)
    # size
    sized = data_root() / "sandbox" / "kernels" / "size-1"
    sized.mkdir()
    (sized / "big").write_bytes(b"\x01" * (3 * 1024 * 1024))
    (sized / "sub").mkdir()
    (sized / "sub" / "ptr").symlink_to(victim_dir)
    os.link(sized / "big", sized / "big2")
    total, complete = workspace.tree_size([sized], 100 * 1024 * 1024)
    check("tree size counts real blocks once, and does not follow links", 3 * 1024 * 1024 <= total < 4 * 1024 * 1024 and complete, str(total))
    total, complete = workspace.tree_size([sized], 1024)
    check("tree size stops once it passes the limit", total > 1024 and complete)
    total, complete = workspace.tree_size([sized], 10**12, budget_seconds=-1)
    check("tree size reports an unfinished count when its time is up", not complete)


# ---------------------------------------------------------------- store

def section_store() -> None:
    print("store")
    path = store.path()
    path.unlink(missing_ok=True)
    d = store.defaults()
    check("no file means the defaults, without a problem", store.load() == (d, None) and d["execution_sandbox"] == "auto" and d["network_mode"] == "egress" and d["blocked_cidrs"] == [])
    check("defaults hold limits for every kind", set(d["limits"]) == {"kernel", "app", "pip"} and set(d["limits"]["kernel"]) == set(store.LIMIT_FIELDS))
    path.write_text("{not json")
    records: list[str] = []

    class Grab(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record.getMessage())

    handler = Grab()
    logging.getLogger("lakehouse.sandbox").addHandler(handler)
    try:
        settings, problem = store.load()
        check("a corrupt file gives the defaults and says so", settings == d and problem and "not valid JSON" in problem, str(problem))
        store.load(), store.load()
        check("the problem is logged once, not on every read", len(records) == 1, str(len(records)))
    finally:
        logging.getLogger("lakehouse.sandbox").removeHandler(handler)
    path.write_text("[1, 2]")
    check("a JSON array is a damaged file", store.load()[0] == d and "JSON object" in (store.load()[1] or ""))
    path.write_text(json.dumps({"execution_sandbox": "yolo", "network_mode": "none", "blocked_cidrs": ["10.0.0.0/8", "nope"], "limits": {"kernel": {"memory_mb": 99, "tasks": 300}, "gpu": {"x": 1}}, "extra": 1}))
    settings, problem = store.load()
    check("an invalid mode falls back to auto, the valid values around it are kept", settings["execution_sandbox"] == "auto" and settings["network_mode"] == "none")
    check("one bad range drops the list, one bad limit keeps the others", settings["blocked_cidrs"] == [] and settings["limits"]["kernel"]["tasks"] == 300 and settings["limits"]["kernel"]["memory_mb"] == 4096)
    check("every wrong part is described", problem and all(w in problem for w in ("execution_sandbox", "blocked_cidrs", "memory_mb", "gpu")), str(problem))
    path.write_text("{}")
    path.chmod(0o000)
    try:
        settings, problem = store.load()
        check("an unreadable file gives the defaults and a problem", settings == d and problem and "cannot be read" in problem, str(problem))
    finally:
        path.chmod(0o600)
    path.unlink()
    # updates
    new, diff = store.update({"execution_sandbox": "required"})
    check("an update returns the new settings and what changed", new["execution_sandbox"] == "required" and diff == {"execution_sandbox": {"before": "auto", "after": "required"}}, str(diff))
    check("the file is private and complete", modes(path) == 0o600 and json.loads(path.read_text())["network_mode"] == "egress" and not list(path.parent.glob("*.tmp")))
    before_bytes, before_mtime = path.read_bytes(), path.stat().st_mtime_ns
    time.sleep(0.01)
    _, diff = store.update({"execution_sandbox": "required", "network_mode": "egress", "limits": {"kernel": {"memory_mb": 4096}}})
    check("saving the same values changes and writes nothing", diff == {} and path.read_bytes() == before_bytes and path.stat().st_mtime_ns == before_mtime)
    new, diff = store.update({"limits": {"kernel": {"memory_mb": 2048}}, "blocked_cidrs": ["10.1.2.3/8", "10.0.0.0/8", "fd00::/8"]})
    check("limits merge per field and ranges are normalised and de-duplicated", new["limits"]["kernel"] == {**d["limits"]["kernel"], "memory_mb": 2048} and new["blocked_cidrs"] == ["10.0.0.0/8", "fd00::/8"], str(new["blocked_cidrs"]))
    good = path.read_bytes()
    bad_changes = [
        ({"execution_sandbox": "sometimes"}, "execution_sandbox"), ({"network_mode": "all"}, "network_mode"), ({"blocked_cidrs": "10.0.0.0/8"}, "list"),
        ({"blocked_cidrs": [5]}, "text"), ({"blocked_cidrs": ["not a range"]}, "not a network range"), ({"blocked_cidrs": ["0.0.0.0/0"]}, "every address"),
        ({"blocked_cidrs": [f"10.0.{i}.0/24" for i in range(33)]}, "at most 32"), ({"limits": {"kernel": {"memory_mb": True}}}, "whole number"),
        ({"limits": {"kernel": {"memory_mb": 1}}}, "between"), ({"limits": {"kernel": {"memory_mb": 10**9}}}, "between"), ({"limits": {"kernel": {"memory_mb": "4096"}}}, "whole number"),
        ({"limits": {"gpu": {"memory_mb": 4096}}}, "limits must be an object"), ({"limits": {"kernel": {"cores": 4}}}, "limits must be an object"), ({"limits": {"kernel": 5}}, "limits must be an object"),
        ({"limits": 3}, "limits must be an object"), ({"surprise": 1}, "unknown setting"),
    ]
    for change, word in bad_changes:
        err = raises(store.SettingsError, store.update, change)
        check(f"refused: {json.dumps(change)[:60]}", err is not None and word in str(err) and path.read_bytes() == good, str(err))
    check("a partly valid change writes nothing at all", raises(store.SettingsError, store.update, {"network_mode": "none", "execution_sandbox": "sometimes"}) is not None and path.read_bytes() == good)
    with mock.patch.object(store.os, "replace", side_effect=OSError("disk full")):
        check("a failed write is an error, not a silent loss", raises(OSError, store.update, {"network_mode": "none"}) is not None)
    check("the old file is intact and no temporary file is left", path.read_bytes() == good and not list(path.parent.glob("*.tmp")))
    path.write_text("garbage")
    new, diff = store.update({"execution_sandbox": "auto"})
    check("a save replaces a damaged file even when nothing differs from the defaults", json.loads(path.read_text())["execution_sandbox"] == "auto" and store.load()[1] is None)
    errors: list[str] = []

    def hammer(i: int) -> None:
        try:
            for j in range(15):
                store.update({"limits": {"kernel": {"tasks": 100 + i * 20 + j}}})
                assert store.load()[1] is None
        except Exception as e:  # noqa: BLE001
            errors.append(repr(e))

    threads = [threading.Thread(target=hammer, args=(i,)) for i in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    check("concurrent saves and reads never see a half-written file", not errors and store.load()[1] is None, str(errors[:2]))
    store.update({"execution_sandbox": "auto", "network_mode": "egress", "blocked_cidrs": [], "limits": {"kernel": store.defaults()["limits"]["kernel"]}})


# ---------------------------------------------------------------- kernel

def section_kernel() -> None:
    print("kernel")
    run = lambda nb, owner="pA", code="1": kernel_manager.execute(nb, {"op": "python", "code": code, "credential": None, "widgets": []}, "http://127.0.0.1:9", owner=owner)  # noqa: E731
    configure("auto")
    h = helper(script=Script(stdout=b'{"ready": true}\n', exit=Exit(None, "KILL", "oom-kill", "Out of memory.")))
    mounted(True, h)
    scratch = data_root() / "sandbox" / "users" / "pA" / "scratch"
    seen: dict[str, object] = {}
    real = h.run

    def spy(spec, log_path=None):
        seen["socket"] = os.path.exists(spec.env.get("LAKEHOUSE_API_SOCKET", "")) if spec.env.get("LAKEHOUSE_API_SOCKET") else None
        seen["bin"] = sorted(p.name for p in Path(spec.argv[2]).parent.iterdir())
        seen["mode"] = modes(Path(spec.cwd))
        (Path(spec.cwd) / "keep.txt").write_text("mine")
        return real(spec, log_path)

    h.run = spy  # type: ignore[method-assign]
    result = run("nbA")
    spec = h.launched[0]
    check("a kernel is launched through the helper with its API socket listening", seen["socket"] is True and spec.kind == "kernel", str(seen))
    check("the worker, fsapi and redaction are in bin", seen["bin"] == ["fsapi.py", "redaction.py", "worker.py"], str(seen["bin"]))
    check("the run directory and scratch were opened to the sandbox group before the start", seen["mode"] & 0o770 == 0o770)
    check("the scratch is the person's, in the data directory, and is the working directory", spec.cwd == str(scratch) and str(scratch) in spec.rw)
    err = result.get("error") or {}
    check("an out-of-memory unit gives the existing wording and a MemoryError", err.get("ename") == "MemoryError" and "killed by the operating system (probably out of memory)" in err.get("evalue", ""), str(err))
    check("the scratch survives the kernel, the run directory does not", (scratch / "keep.txt").read_text() == "mine" and not list((data_root() / "sandbox" / "kernels").glob("nbA-*")))
    check("the bridge socket is gone with the kernel", not os.path.exists(spec.env["LAKEHOUSE_API_SOCKET"]))
    check("the memory limit follows the settings and the helper starts nothing unconfined", spec.limits.memory_mb == 4096 and not sandbox.unsandboxed(h.handles[0]))
    kernel_manager.shutdown("nbA")
    # other exit reasons
    for exit_, word in ((Exit(None, "XCPU", "signal"), "of CPU time"), (Exit(None, None, "timeout"), "time limit"), (Exit(1, None, "start-failed", "The unit could not start."), "The unit could not start"),
                        (Exit(3, None, "exit-code"), "exited unexpectedly")):
        h2 = helper(script=Script(stdout=b'{"ready": true}\n', exit=exit_))
        mounted(True, h2)
        evalue = (run("nbB", "pB").get("error") or {}).get("evalue", "")
        check(f"{exit_.result}/{exit_.signal}: {word}", word in evalue, evalue)
        kernel_manager.shutdown("nbB")
    # a kernel that never says ready
    h3 = helper(script=Script(stdout=b"", exit=Exit(1, None, "start-failed", "The unit could not start.")))
    mounted(True, h3)
    evalue = (run("nbC", "pC").get("error") or {}).get("evalue", "")
    check("a kernel that dies before it is ready reports why", "failed to start" in evalue and "The unit could not start" in evalue, evalue)
    check("and leaves no run directory behind", not list((data_root() / "sandbox" / "kernels").glob("nbc-*")))
    # refusal
    configure("required")
    mounted(False, None)
    with mock.patch.object(sandbox.diagnostics, "capture", lambda *a, **k: (_ for _ in ()).throw(AssertionError("a refusal is not a failure to record"))), \
            mock.patch.object(kernel_manager.diagnostics, "capture", lambda *a, **k: (_ for _ in ()).throw(AssertionError("a refusal is not a failure to record"))):
        result = run("nbD", "pD")
    err = result.get("error") or {}
    check("a refusal reaches the cell as a plain error and is not recorded as a failure", err.get("ename") == "SandboxRefused" and "turned off on this server" in err.get("evalue", ""), str(err))
    check("nothing was started or created for it", not list((data_root() / "sandbox" / "kernels").glob("nbd-*")))
    # local fallback marks the kernel
    configure("best_effort")
    local = mounted(True, None, FakeRunner.local())
    run("nbE", "pE")
    check("an unsandboxed kernel gets the API URL, no socket, and the local runner", bool(local.launched) and local.launched[0].env.get("LAKEHOUSE_API_URL") == "http://127.0.0.1:9"
          and "LAKEHOUSE_API_SOCKET" not in local.launched[0].env and sandbox.unsandboxed(local.handles[0]))
    kernel_manager.shutdown("nbE")
    # scratch watchdog
    configure("auto")
    h4 = helper(script=Script(stdout=b'{"ready": true}\n', exit=None))
    mounted(True, h4)
    store.update({"limits": {"kernel": {"scratch_mb": 16}}})
    k = kernel_manager._Kernel("nbF", "http://127.0.0.1:9", "pF")
    k.lock.acquire()
    k.start()
    check("the kernel carries the configured scratch limit", k.scratch_mb == 16 and k.sandboxed)
    big = Path(k.layout.scratch) / "big.bin"
    big.write_bytes(b"\x01" * (20 * 1024 * 1024))
    k.check_scratch(time.monotonic() + 100)
    check("a kernel whose scratch passes the limit is stopped with that reason", k.kill_reason and "scratch" in k.kill_reason and h4.handles[0].killed, str(k.kill_reason))
    check("its scratch files are deleted so the next kernel can start", not big.exists() and not k.layout.root.exists())
    k.kill()
    check("killing again does nothing", True)
    store.update({"limits": {"kernel": {"scratch_mb": 2048}}})
    k.lock.release()
    # unsafe worker environment passes through policy
    store.update({"execution_sandbox": "auto"})
    configure("auto")


# ---------------------------------------------------------------- apps

def section_apps() -> None:
    print("apps")
    mgr = apps_manager.AppManager()
    app_id = "ab12cd36"
    directory = apps_manager.app_dir(app_id)
    directory.mkdir(parents=True, exist_ok=True)
    victim = Path(HOME) / "victim" / "app-victim.txt"
    victim.parent.mkdir(exist_ok=True)
    victim.write_text("platform file\n" * 10)
    log = directory / apps_manager.LOG_NAME
    log.symlink_to(victim)
    check("a log replaced by a symlink is not read", mgr._read_log(app_id, 50, None) == {"text": "", "offset": 0, "reset": False} and mgr._read_log(app_id, 50, 0)["text"] == "")
    mgr._log_line(app_id, "--- injected ---\n")
    with mock.patch.object(apps_manager, "LIVE_LOG_BYTES", 5):
        mgr._trim_log(app_id)
    check("it is not written or truncated through either", victim.read_text() == "platform file\n" * 10)
    log.unlink()
    mgr._log_line(app_id, "first\n")
    mgr._log_line(app_id, "second\n")
    check("the platform's own log lines append to a real file, which reads back", mgr._read_log(app_id, 50, None)["text"] == "first\nsecond\n" and modes(log) == 0o600)
    log.unlink()
    os.mkfifo(log)
    check("a log that is not a regular file is refused too", mgr._read_log(app_id, 50, None)["text"] == "")
    log.unlink()
    mgr._redactors[app_id] = Redactor(["hunter2-value"])
    handle = FakeRunner.helper().run(Spec(kind="app", name="a1", argv=[sys.executable], env={}, cwd=str(directory), rw=[str(directory)], stdin=False))
    handle.stdout = io.BytesIO(b"booting\nconnecting with hunter2-value now\n" + b"x" * 70000 + b"\nlast line without newline")
    mgr._pump_log(app_id, handle)
    text = log.read_text()
    check("a sandboxed app's output is copied into the log with secrets masked", "booting\n" in text and "hunter2-value" not in text and "[REDACTED]" in text and text.endswith("last line without newline"), text[:120])
    check("a very long line is kept whole in pieces", text.count("x") == 70000)
    log.unlink()
    handle.stdout = io.BytesIO(b"after the file vanished\n")
    log.symlink_to(victim)
    mgr._pump_log(app_id, handle)
    check("the pump drains the pipe and writes nothing through a planted link", victim.read_text() == "platform file\n" * 10 and handle.stdout.read() == b"")
    log.unlink()
    # restart: a sandboxed app has no pid and does not survive
    created = apps_store.create("sbxapp", "custom", "streamlit", created_by="check")
    directory2 = apps_manager.app_dir(created["id"])
    directory2.mkdir(parents=True, exist_ok=True)
    apps_store.update(created["id"], status="running", pid=None, owner_pid=None, port=8650, started_at=int(time.time() * 1000))
    mgr2 = apps_manager.AppManager()
    mgr2.startup()
    after = apps_store.get(created["id"])
    text = (directory2 / apps_manager.LOG_NAME).read_text()
    check("after a restart a sandboxed app is stopped, with a line saying why", after["status"] == "stopped" and after["pid"] is None and "restarted" in text and "Start it again" in text, f"{after['status']} {text[:80]}")
    apps_store.update(created["id"], status="running", pid=None, owner_pid=os.getppid(), port=8650, started_at=int(time.time() * 1000))
    mgr3 = apps_manager.AppManager()
    mgr3.owner_pid = 1  # this manager is another API instance
    mgr3._started = False
    mgr3.startup()
    for manager in (mgr2, mgr3):
        atexit.unregister(manager.shutdown)
    check("an app another live API instance holds is left alone", apps_store.get(created["id"])["status"] == "running")
    apps_store.update(created["id"], status="stopped", owner_pid=None, started_at=None)
    # start refuses cleanly under required
    configure("required")
    mounted(False, None)
    err = raises(apps_manager.AppError, mgr.start, created["id"], "http://127.0.0.1:9")
    check("starting an app under required without a mechanism is a 503 with the plain sentence", isinstance(err, apps_manager.SandboxUnavailable) and err.status == 503 and "turned off on this server" in str(err), str(err))
    check("and records nothing as running", apps_store.get(created["id"])["status"] == "stopped")
    # start through the fake helper
    configure("auto")
    h = helper(script=Script(stdout=b"hello from the app\n", exit=None))
    mounted(True, h)
    (directory2 / "app.py").write_text("print('x')\n")
    started = mgr.start(created["id"], "http://127.0.0.1:9")
    spec = h.launched[0]
    check("an app starts through the helper: own directory writable, its port, no runner wrapper", spec.kind == "app" and spec.rw == [str(directory2)] and spec.listen_port == started["port"]
          and spec.argv[0] == sys.executable and "runner.py" not in " ".join(spec.argv), str(spec.argv[:3]))
    check("it has no pid and the log line says it is sandboxed and stops with the server", started["pid"] is None and started["status"] == "starting")
    time.sleep(0.3)
    log_text = (directory2 / apps_manager.LOG_NAME).read_text()
    check("the log says so, and holds the app's output copied by the platform", "in a sandbox" in log_text and "stops when the server restarts" in log_text and "hello from the app" in log_text, log_text[:200])
    check("the app's environment holds no variable of the API's", "AWS_SECRET_ACCESS_KEY" not in spec.env and spec.env["LAKEHOUSE_APP_PORT"] == str(started["port"]) and spec.env["PATH"] == "/usr/bin:/bin")
    check("start twice is idempotent: the same unit, nothing launched again", mgr.start(created["id"], "http://127.0.0.1:9")["status"] == "starting" and len(h.launched) == 1)
    mgr.stop(created["id"])
    check("stop signals the unit (terminate, then kill) and clears the record", h.handles[0].terminated and apps_store.get(created["id"])["status"] == "stopped" and created["id"] not in mgr._procs)
    mgr.stop(created["id"])
    check("stop twice is fine", apps_store.get(created["id"])["status"] == "stopped")
    mgr.delete(created["id"])
    check("delete removes the app's directory through the sandbox cleanup", not directory2.exists() and apps_store.get(created["id"]) is None)


# ---------------------------------------------------------------- model serving

def section_serving() -> None:
    print("serving")
    from app.ml import guard, procs, serve_proc
    from app.ml.procs import ProcessError
    from app.paths import control_dir

    class Alive(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a) -> None:
            pass

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    web = http.server.HTTPServer(("127.0.0.1", port), Alive)  # stands in for the scoring app's /health
    threading.Thread(target=web.serve_forever, daemon=True).start()
    names = ("a_b", "a-b", "ab", "x" * 63, "9" + "_" * 40 + "z")
    ids = [serve_proc.run_id(n) for n in names]
    check("every endpoint name gets a valid, distinct unit name (underscores, 63 characters)", len(set(ids)) == len(ids) and all(policy._NAME.match(i) for i in ids), str(ids))  # noqa: SLF001
    layout = serve_proc.layout("my_ep")
    check("a serving run lives in sandbox/serving/<id>, inside the data root", layout.root == workspace.sandbox_root() / "serving" / serve_proc.run_id("my_ep") and layout.rw == [str(layout.root)])

    configure("auto")
    h = helper(script=Script(stdout=b"model loaded\n", exit=None))
    mounted(True, h)
    model = serve_proc.prepare("my_ep")
    check("prepare gives an empty run directory with the guard next to a model directory", model == layout.root / serve_proc.MODEL_DIR and model.is_dir() and (layout.bin / "guard.py").read_bytes() == serve_proc.GUARD_FILE.read_bytes())
    (model / "MLmodel").write_text("x")
    check("preparing again starts from nothing", serve_proc.prepare("my_ep") == model and not (model / "MLmodel").exists())
    proc = serve_proc.ServeProcess("my_ep", port, str(model), 2)
    with mock.patch.object(serve_proc, "port_in_use", lambda p: False):  # the stand-in listens on the port the scoring app would
        proc.start(wait=10)
        spec = h.launched[0]
        check("an endpoint starts as a sandbox unit of its own: its directory writable, its port, the guard factory", spec.kind == "app" and spec.rw == [str(layout.root)] and spec.listen_port == port
              and "guard:mlflow_serve" in spec.argv and spec.argv[spec.argv.index("--workers") + 1] == "2" and spec.cwd == str(layout.root) and "runner.py" not in " ".join(spec.argv), str(spec.argv))
        check("nothing of the platform is mounted: not the control directory, not the data root, not the backend source", not {str(control_dir()), str(data_root()), str(serve_proc.GUARD_FILE.parent.parent)} & set(spec.ro + spec.rw))
        check("the model code finds only the guard: PYTHONPATH is the run's own bin, and the model path and token are handed over",
              spec.env["PYTHONPATH"] == str(layout.bin) and spec.env[guard.MODEL_PATH_ENV] == str(model) and len(spec.env[guard.TOKEN_ENV]) >= 24 and spec.env["PATH"] == "/usr/bin:/bin", str(spec.env))
        check("the API's environment does not reach it", all(k not in spec.env for k in ("AWS_SECRET_ACCESS_KEY", "LAKEHOUSE_HOME", "LAKEHOUSE_AUTH")))
        check("it is alive, sandboxed, has no pid of this process and the platform holds the bearer token", proc.alive and proc.sandboxed is True and proc.pid is None
              and proc.auth_headers() == {"Authorization": "Bearer " + spec.env[guard.TOKEN_ENV]})
        time.sleep(0.3)
        log_text = proc.log_path.read_text()
        check("the log says it runs in a sandbox and holds the output the platform copied", "in a sandbox" in log_text and "model loaded" in log_text, log_text[:200])
        proc.start(wait=10)
        check("starting twice launches nothing again", len(h.launched) == 1)
        proc.stop()
        check("stop ends the unit (terminate) and forgets it", h.handles[0].terminated and not proc.alive)
        proc.stop()
        check("stop twice is fine", not proc.alive)
        serve_proc.remove("my_ep")
        check("removing the run takes its directory away, twice", not layout.root.exists() and serve_proc.remove("my_ep") is None)

        # no sandbox here (macOS, no helper): it degrades like a hosted app, loudly
        local = FakeRunner.local(script=Script(stdout=b"", exit=None))
        mounted(False, None, local)
        model = serve_proc.prepare("my_ep")
        plain = serve_proc.ServeProcess("my_ep", port, str(model), 1)
        plain.start(wait=10)
        lspec = local.launched[0]
        check("without the sandbox the supervisor wraps it, so it ends when the server does", Path(lspec.argv[1]).name == "runner.py" and lspec.argv[3] == "--" and "guard:mlflow_serve" in lspec.argv and plain.sandboxed is False)
        check("its output goes straight to the endpoint's log and the log says it is unsandboxed", local.log_paths == [str(plain.log_path)] and "unsandboxed" in plain.log_path.read_text())
        plain.stop()
        serve_proc.remove("my_ep")

        # required and nothing to confine it
        configure("required")
        mounted(False, None)
        model = serve_proc.prepare("my_ep")
        refused = serve_proc.ServeProcess("my_ep", port, str(model), 1)
        err = raises(ProcessError, refused.start, 5)
        check("under required without a mechanism it does not start, and says why in the plain sentence", err is not None and "turned off on this server" in str(err) and not refused.alive, str(err))
        serve_proc.remove("my_ep")
        configure("auto")
    web.shutdown()
    procs.forget("serve-my_ep")


# ---------------------------------------------------------------- imports

def section_imports() -> None:
    print("imports")
    from app.routers import jobs as jobs_router
    from app.workspace_files import snapshot

    configure("auto")
    client = TestClient(app, base_url="http://localhost:3000", headers={"Origin": "http://localhost:3000"})

    def person(username: str, role: str):
        role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
        p = settings_store.create_principal("user", username, username, [role_id], [])
        token = settings_store.create_token(p["id"], creator=p, comment="imports check", lifetime_days=1, all_permissions=True, allow_admin=False)[1]
        return p, {"Authorization": f"Bearer {token}"}

    alice, ah = person("imp-alice@example.com", "Editor")
    bob, bh = person("imp-bob@example.com", "Editor")
    folder = client.post("/api/workspace/nodes", headers=ah, json={"parent_id": "home", "name": "etl", "kind": "folder"}).json()
    nb = client.post("/api/workspace/nodes", headers=ah, json={"parent_id": folder["id"], "name": "main", "kind": "notebook"}).json()
    client.post("/api/workspace/files", headers=ah, json={"parent_id": folder["id"], "name": "helpers.py", "content": "VALUE = 7\n"})
    check("the notebook's folder is the folder to import from, for a person who may view it", snapshot.python_path_folders(alice["id"], nb["id"]) == [folder["id"]])
    check("a person with no access to the notebook gets no folders", snapshot.python_path_folders(bob["id"], nb["id"]) == [])

    h = helper(script=Script(stdout=b'{"ready": true}\n', exit=None))
    mounted(True, h)

    def start(owner: str, folders=None, notebook_id: str | None = None) -> kernel_manager._Kernel:
        k = kernel_manager._Kernel(notebook_id or nb["id"], "http://127.0.0.1:9", owner, "", folders)
        k.lock.acquire()
        k.start()
        return k

    k = start(alice["id"])
    spec = h.launched[-1]
    dest = k.layout.ws / "0"
    check("the spec binds the snapshot read-only and puts it on PYTHONPATH", str(dest) in spec.ro and spec.env["PYTHONPATH"] == str(dest) and str(dest) not in spec.rw, str(spec.env.get("PYTHONPATH")))
    check("the snapshot holds the person's file and is group readable for the sandbox", (dest / "helpers.py").read_text() == "VALUE = 7\n" and modes(dest) & 0o070 == 0o070)
    check("the working directory stays the scratch", spec.cwd == str(k.layout.scratch))
    check("a second build with nothing new changes nothing", snapshot.build(alice["id"], folder["id"], dest).changed is False)
    client.post("/api/workspace/files", headers=ah, json={"parent_id": folder["id"], "name": "later.py", "content": "X = 1\n"})
    k._sync_workspace()
    check("a file saved after the kernel started is there for the next cell", (dest / "later.py").exists() and modes(dest / "later.py") & 0o060 == 0o060)
    k._sync_workspace()
    check("syncing again is a no-op", snapshot.build(alice["id"], folder["id"], dest).changed is False)
    layout = k.layout
    k.kill()
    check("the snapshot goes with the kernel", not layout.ws.exists() and not layout.root.exists())
    # nobody else gets alice's files, even when named explicitly
    k2 = start(bob["id"], folders=[folder["id"]])
    d2 = k2.layout.ws / "0"
    check("a person with no access gets an empty snapshot of the folder they name", d2.is_dir() and not [f for f in d2.rglob("*") if f.is_file() and f.name != snapshot.MANIFEST])
    k2.kill()
    k3 = start(bob["id"])
    check("a notebook they cannot view gives them no import folders at all", "PYTHONPATH" not in h.launched[-1].env and not k3.layout.ws.exists())
    k3.kill()
    k4 = start(alice["id"], folders=["no-such-folder"])
    check("a folder that no longer exists is skipped", "PYTHONPATH" not in h.launched[-1].env)
    k4.kill()
    # a job run: no owner, the run-as person's files, explicit folders
    k5 = kernel_manager._Kernel("job-abc123", "http://127.0.0.1:9", "", alice["id"], [folder["id"]])
    k5.lock.acquire()
    k5.start()
    check("a job kernel imports as the run-as person", (k5.layout.ws / "0" / "helpers.py").exists() and h.launched[-1].env["PYTHONPATH"] == str(k5.layout.ws / "0"))
    k5.kill()
    # unsandboxed: same files and PYTHONPATH, nothing to bind
    configure("best_effort")
    local = mounted(True, None, FakeRunner.local(script=Script(stdout=b'{"ready": true}\n', exit=None)))
    k6 = start(alice["id"])
    check("without the sandbox the files are still importable", local.launched[-1].env["PYTHONPATH"] == str(k6.layout.ws / "0") and (k6.layout.ws / "0" / "helpers.py").exists())
    k6.kill()
    # job task folder
    err = lambda v: raises(Exception, jobs_router._task_folder, v, "task 't'")  # noqa: E731
    node = client.get(f"/api/workspace/nodes/{folder['id']}", headers=ah).json()
    check("a Python task's folder is stored as an id, given as an id or an absolute path", jobs_router._task_folder(folder["id"], "t") == folder["id"]
          and jobs_router._task_folder(node["path"], "t") == folder["id"], node.get("path"))
    check("a missing folder, or a notebook, is refused", err("nope") is not None and err(nb["id"]) is not None and err("/Users/none/at/all") is not None)
    configure("auto")


# ---------------------------------------------------------------- api

def section_api() -> None:
    print("api")
    configure("auto")
    mounted(False, None)
    settings_store.update_token_policy({"allow_admin_scopes": True})

    def person(username: str, role: str):
        role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
        p = settings_store.create_principal("user", username, username, [role_id], [])
        token = settings_store.create_token(p["id"], creator=p, comment="sandbox check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]
        return p, {"Authorization": f"Bearer {token}"}

    client = TestClient(app, base_url="http://localhost:3000", headers={"Origin": "http://localhost:3000"})
    admin, ah = person("sbx-admin@example.com", "Admin")
    _viewer, vh = person("sbx-viewer@example.com", "Viewer")
    anon = client.get("/api/sandbox/status")
    check("status needs sign-in", anon.status_code == 401, str(anon.status_code))
    r = client.get("/api/sandbox/status", headers=vh)
    check("a viewer gets the state and a sentence, nothing else", r.status_code == 200 and set(r.json()) == {"state", "sandboxed", "message"} and r.json()["state"] == "best_effort", r.text[:200])
    r = client.get("/api/sandbox/status", headers=ah)
    check("an administrator also gets capabilities, what is missing and how to fix it", r.status_code == 200 and {"capabilities", "missing", "warnings", "docs", "installer", "limits"} <= set(r.json()), r.text[:200])
    check("a viewer cannot read the settings", client.get("/api/sandbox/settings", headers=vh).status_code == 403)
    check("a viewer cannot change the settings", client.put("/api/sandbox/settings", headers=vh, json={"network_mode": "none"}).status_code == 403)
    check("an anonymous caller cannot", client.put("/api/sandbox/settings", json={"network_mode": "none"}).status_code == 401)
    r = client.get("/api/sandbox/settings", headers=ah)
    check("an administrator reads settings, choices, bounds and state", r.status_code == 200 and r.json()["settings"]["execution_sandbox"] == "auto" and r.json()["choices"]["network_mode"] == ["egress", "none"]
          and r.json()["bounds"]["memory_mb"]["min"] == 128 and r.json()["state"]["state"] == "best_effort", r.text[:200])
    for body, word in (({"execution_sandbox": "maybe"}, 422), ({"network_mode": "x"}, 422), ({"surprise": 1}, 422), ({"blocked_cidrs": ["bad"]}, 400), ({"limits": {"kernel": {"memory_mb": 1}}}, 400),
                       ({"limits": {"kernel": {"memory_mb": 4096.5}}}, 422), ({"limits": {"kernel": {"memory_mb": True}}}, 422)):
        r = client.put("/api/sandbox/settings", headers=ah, json=body)
        check(f"PUT {json.dumps(body)[:60]} is {word}", r.status_code == word, f"{r.status_code} {r.text[:120]}")
    audit_before = len([e for e in settings_store.query_audit(None, "sandbox.settings.update", None, 50, 0)["items"]]) if isinstance(settings_store.query_audit(None, "sandbox.settings.update", None, 50, 0), dict) else 0
    r = client.put("/api/sandbox/settings", headers=ah, json={"execution_sandbox": "required", "network_mode": "none", "blocked_cidrs": ["10.0.0.0/8"], "limits": {"app": {"memory_mb": 1024}}})
    check("a valid change is saved and returned with the new state", r.status_code == 200 and r.json()["settings"]["network_mode"] == "none" and r.json()["settings"]["limits"]["app"]["memory_mb"] == 1024
          and r.json()["state"]["state"] == "refused", r.text[:200])
    check("the viewer now sees the plain refusal", client.get("/api/sandbox/status", headers=vh).json()["message"].startswith("Code execution is turned off"))
    audit = settings_store.query_audit(None, "sandbox.settings.update", None, 50, 0)
    entries = audit["items"] if isinstance(audit, dict) else audit
    check("the change is in the audit log with before and after", len(entries) == audit_before + 1 and entries[0]["details"]["network_mode"] == {"before": "egress", "after": "none"}, str(entries[:1])[:300])
    r = client.put("/api/sandbox/settings", headers=ah, json={"network_mode": "none"})
    audit2 = settings_store.query_audit(None, "sandbox.settings.update", None, 50, 0)
    check("saving the same value again is fine and is not audited again", r.status_code == 200 and len(audit2["items"] if isinstance(audit2, dict) else audit2) == audit_before + 1)
    denied = settings_store.query_audit(None, "permission.denied", None, 50, 0)
    check("the viewer's refused change was audited as a denial", any(e.get("outcome") == "denied" for e in (denied["items"] if isinstance(denied, dict) else denied)))
    configure("auto", "egress")


def main() -> int:
    try:
        for section in (section_store, section_policy, section_env, section_paths, section_mode, section_refusal, section_warning, section_bridge, section_workspace, section_kernel, section_apps, section_serving, section_imports, section_api):
            try:
                section()
            except Exception as e:  # noqa: BLE001 - one broken section must not hide the others
                import traceback

                traceback.print_exc()
                check(f"{section.__name__} ran to the end", False, repr(e))
            finally:
                sandbox.install()
    finally:
        os.environ.pop("LAKEHOUSE_SANDBOX_GROUP", None)
        for path, dirs, _files in os.walk(HOME):
            for d in dirs:
                with contextlib.suppress(OSError):
                    os.chmod(os.path.join(path, d), 0o700)
        shutil.rmtree(HOME, ignore_errors=True)
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
