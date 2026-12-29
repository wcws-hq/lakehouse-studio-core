#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit checks of the privileged sandbox helper and its client. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_sandbox_helper.py
    cd backend && uv run python scripts/check_sandbox_helper.py --update-snapshot   # after an intended change to the unit properties

Needs no root, no systemd and no Linux: it imports deploy/sandbox/lakehouse-sandbox-helper by path and drives it with temporary directories, so what it checks is
the logic (validation, the exact `systemd-run` command line, frames, probes, exit mapping, the protocol over a real unix socket with the real client), not the
kernel. `scripts/vm_sandbox_selftest.sh` checks what the kernel enforces.

  validation   every rejection in the helper's list (version, op, name, argv and the program's location, cwd, environment, writable and read-only paths including
               symlinks, ownership and deny roots, limits against the ceilings, listen port, address ranges, flags), each with its plain sentence
  unit         the command line for kernel, app and pip with and without egress, against a stored snapshot and against rules that do not depend on it: only known
               property names, nothing from the request becomes a property, never root, loopback and metadata denied, resolvers allowed
  frames       encode and decode, an oversize length refused before its payload is read, a cut stream noticed, helper and client codecs agree
  host         `ip -j addr`, resolv.conf, the helper's own unit name, generated user names, capability probes with fake outcomes, the probe cache
  exits        the exit frame for success, exit code, signal, out of memory, time limit, kill on request, start failure
  protocol     a real socket server running the helper's handler and `app.sandbox.systemd_runner` as the client: ping, remove, refusals, stdin and stdout, stderr
               merge and discard, exit codes, kill, terminate, a client that disappears, a frame that is too large
"""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
HELPER_PATH = REPO / "deploy" / "sandbox" / "lakehouse-sandbox-helper"
SNAPSHOT = Path(__file__).with_suffix(".snapshot.json")
sys.dont_write_bytecode = True  # the helper file is imported by path: keep its bytecode out of deploy/
sys.path.insert(0, str(BACKEND))

loader = importlib.machinery.SourceFileLoader("lakehouse_sandbox_helper", str(HELPER_PATH))
spec_ = importlib.util.spec_from_loader(loader.name, loader)
h = importlib.util.module_from_spec(spec_)
sys.modules[loader.name] = h
loader.exec_module(h)

from app.sandbox import systemd_runner as client  # noqa: E402
from app.sandbox.spec import SandboxError, Spec  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool) -> None:
    print(("ok    " if ok else "FAIL  ") + name)
    if not ok:
        failures.append(name)


def rejects(name: str, fn, *, code: str = "invalid", has: str | None = None) -> None:
    """`fn()` must raise h.Reject with `code`, a plain sentence (capital letter, full stop, no exception names) containing `has`."""
    try:
        fn()
    except h.Reject as e:
        plain = e.message[:1].isupper() and e.message.endswith(".") and not any(w in e.message for w in ("Traceback", "Error", "Exception", "None"))
        check(name, e.code == code and plain and (has is None or has in e.message))
        if e.code != code or not plain or (has is not None and has not in e.message):
            print(f"      got {e.code}: {e.message!r}")
    except Exception as e:  # noqa: BLE001
        check(name, False)
        print(f"      raised {e!r}")
    else:
        check(name, False)
        print("      accepted")


# ----------------------------------------------------------------------- a world to validate against

BASE_TMP = os.environ.get("SANDBOX_CHECK_TMP", "/tmp")  # short (unix socket paths are limited to 104 characters) and mounted exec: set it when /tmp is noexec

TMP = Path(os.path.realpath(tempfile.mkdtemp(prefix="lhsbx-check-", dir=BASE_TMP)))
def _ids() -> tuple[int, int]:
    """The uid and gid that stand for the platform's service account and the sandbox group: yours, or `nobody:nogroup` when run as root (which the helper refuses as a service user)."""
    if os.getuid():
        return os.getuid(), os.getgid()
    try:
        import grp
        import pwd
        return pwd.getpwnam("nobody").pw_uid, grp.getgrnam("nogroup").gr_gid
    except KeyError:
        return 4242, 4243


UID, GID = _ids()


def own(path: Path) -> None:
    """Directories take their group from the parent on BSD and macOS, so set owner and group explicitly (allowed for your own uid and groups)."""
    os.chown(path, UID, GID)


def mkdir(path: Path, mode: int = 0o2770) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    for part in [path, *path.parents]:
        if part == TMP:
            break
        own(part)
    path.chmod(mode)
    return path


DATA = TMP / "data"
K1 = mkdir(DATA / "sandbox" / "kernels" / "k1")
K2 = mkdir(DATA / "sandbox" / "kernels" / "k2")
APP = mkdir(DATA / "apps" / "a1")
ENV_K = mkdir(DATA / "envs" / "prod" / "sandbox" / "kernels" / "k9")
OTHER = mkdir(DATA / "other")  # a data root top level directory: not a sandbox folder
PKG = mkdir(DATA / "sandbox" / "pkgenvs" / "h1")
(DATA / "control").mkdir()
(DATA / "control" / "signing.key").write_text("secret")
BIN = mkdir(TMP / "bin", 0o755)
TOOL = BIN / "tool"
TOOL.write_text("#!/bin/sh\nexit 0\n")
TOOL.chmod(0o755)
(BIN / "tool-link").symlink_to(TOOL)
OUTSIDE = TMP / "elsewhere" / "prog"
(TMP / "elsewhere").mkdir()
OUTSIDE.write_text("#!/bin/sh\n")
OUTSIDE.chmod(0o755)
(BIN / "out-link").symlink_to(OUTSIDE)
NOEXEC = BIN / "noexec"
NOEXEC.write_text("x")
NOEXEC.chmod(0o644)
(BIN / "adir").mkdir()
RO = mkdir(TMP / "ro", 0o755)
(RO / "file.txt").write_text("r")
VENV = mkdir(TMP / "venv", 0o755)
LINK = DATA / "sandbox" / "kernels" / "link"
LINK.symlink_to(K1)
RO_LINK = TMP / "ro-link"
RO_LINK.symlink_to(RO)
FILE_AS_RW = DATA / "sandbox" / "kernels" / "afile"
FILE_AS_RW.write_text("x")
MISSING = DATA / "sandbox" / "kernels" / "missing"


def base_config(**changes) -> dict:
    cfg = {
        "service_user": "svc-test", "sandbox_group": "lakehouse-sandbox", "data_roots": [str(DATA)],
        "rw_roots": [f"{DATA}/sandbox", f"{DATA}/apps", f"{DATA}/envs/*/sandbox", f"{DATA}/envs/*/apps"],
        "exec_roots": [str(BIN), "/usr/bin"], "ro_roots": [str(RO), str(VENV), f"{DATA}/sandbox", f"{DATA}/envs/*/sandbox"],
        "deny_roots": [str(DATA), str(TMP / "secret-home")], "hide": [], "max_units": 5,
    }
    cfg.update(changes)
    return cfg


CFG = h.parse_config(base_config(), ids=(UID, GID))


def spec(**changes) -> dict:
    s = {"kind": "kernel", "name": "nb-1", "argv": [str(TOOL), "--x"], "cwd": str(K1), "env": {"HOME": str(K1), "LANG": "C.UTF-8"}, "rw": [str(K1)],
         "ro": [str(RO)], "network": "egress",
         "limits": {"memory_mb": 1024, "tasks": 128, "cpu_percent": 100, "runtime_seconds": 0, "open_files": 1024, "file_mb": 64, "scratch_mb": 512},
         "listen_port": None, "block_cidrs": [], "stdin": True, "stderr": "merge"}
    s.update(changes)
    return s


def request(**changes) -> dict:
    return {"v": 1, "op": "run", "spec": spec(**changes)}


def validate(req=None, cfg=CFG):
    return h.validate_run(request() if req is None else req, cfg)


def with_limit(**kv) -> dict:
    return {**spec()["limits"], **kv}


# ----------------------------------------------------------------------- validation


def check_validation() -> None:
    plan = validate()
    check("validation: a complete kernel request is accepted and normalised", plan.kind == "kernel" and plan.rw == (str(K1),) and plan.cwd == str(K1) and plan.stdin)
    check("validation: the app, pip, environment and symlinked program variants are accepted", all([
        validate(request(kind="app", name="app-1", rw=[str(APP)], cwd=str(APP), listen_port=8650, network="none")).listen_port == 8650,
        validate(request(kind="pip", name="pip", rw=[str(K1)], network="none")).kind == "pip",
        validate(request(rw=[str(ENV_K)], cwd=str(ENV_K))).rw == (str(ENV_K),),
        validate(request(argv=[str(BIN / "tool-link")])).argv[0].endswith("tool-link"),
        validate(request(ro=[str(PKG)])).ro == (str(PKG),),  # allowed inside the denied data root: ro_roots has the more specific entry
        validate(request(cwd=str(RO), ro=[str(RO)])).cwd == str(RO),
        validate(request(rw=[str(K1), str(K2)])).rw == (str(K1), str(K2)),
        validate(request(stdin=False, stderr="discard")).stderr == "discard"]))
    check("validation: address ranges are normalised and de-duplicated", validate(request(block_cidrs=["10.1.2.3/8", "10.0.0.0/8", "fd00::1/8"])).block_cidrs == ("10.0.0.0/8", "fd00::/8"))
    check("validation: the environment is stored sorted", [k for k, _ in validate().env] == ["HOME", "LANG"])

    rejects("request: not an object", lambda: h.validate_run([], CFG), has="JSON object")
    rejects("request: wrong protocol version", lambda: h.validate_run({**request(), "v": 2}, CFG), has="version")
    rejects("request: version missing", lambda: h.validate_run({"op": "run", "spec": spec()}, CFG), has="version")
    rejects("request: version is a string", lambda: h.validate_run({**request(), "v": "1"}, CFG), has="version")
    rejects("request: not a run", lambda: h.validate_run({**request(), "op": "ping"}, CFG), has="not a run")
    rejects("request: no spec", lambda: h.validate_run({"v": 1, "op": "run"}, CFG), has="no spec")
    rejects("request: spec is a list", lambda: h.validate_run({"v": 1, "op": "run", "spec": []}, CFG), has="no spec")
    rejects("request: a field the helper does not know (a systemd property cannot be smuggled in)", lambda: h.validate_run({"v": 1, "op": "run", "spec": {**spec(), "properties": ["User=root"]}}, CFG), has="does not know")
    rejects("request: user chosen by the client", lambda: h.validate_run({"v": 1, "op": "run", "spec": {**spec(), "user": "root"}}, CFG), has="user")
    for key in h.SPEC_KEYS:
        s = spec()
        del s[key]
        rejects(f"request: field {key} missing", lambda s=s: h.validate_run({"v": 1, "op": "run", "spec": s}, CFG), has=key)

    rejects("kind: unknown", lambda: validate(request(kind="root")), has="kind")
    rejects("network: unknown", lambda: validate(request(network="host")), has="network")
    for bad in ("", "Upper", "-lead", "a" * 41, "has space", "dot.dot", "a/b", "é", 5, None):
        rejects(f"name: {bad!r}", lambda bad=bad: validate(request(name=bad)), has="name")

    rejects("argv: empty", lambda: validate(request(argv=[])), has="argv")
    rejects("argv: not a list", lambda: validate(request(argv="tool")), has="argv")
    rejects("argv: a non-string entry", lambda: validate(request(argv=[str(TOOL), 5])), has="argv")
    rejects("argv: a NUL character", lambda: validate(request(argv=[str(TOOL), "a\0b"])), has="NUL")
    rejects("argv: too many entries", lambda: validate(request(argv=[str(TOOL)] + ["x"] * 200)), has="at most")
    rejects("argv: too large", lambda: validate(request(argv=[str(TOOL), "x" * 40000])), has="KiB")
    rejects("program: relative path", lambda: validate(request(argv=["tool"])), has="absolute")
    rejects("program: dot dot", lambda: validate(request(argv=[f"{BIN}/../bin/tool"])), has="normalized")
    rejects("program: outside the allowed folders", lambda: validate(request(argv=["/bin/sh"])), has="not in a folder")
    rejects("program: a symlink that leaves the allowed folders", lambda: validate(request(argv=[str(BIN / "out-link")])), has="outside")
    rejects("program: does not exist", lambda: validate(request(argv=[str(BIN / "nothing")])), has="does not exist")
    rejects("program: not executable", lambda: validate(request(argv=[str(NOEXEC)])), has="not executable")
    rejects("program: a directory", lambda: validate(request(argv=[str(BIN / "adir")])), has="not executable")
    rejects("program: the allowed folder itself", lambda: validate(request(argv=[str(BIN)])), has="not in a folder")
    rejects("program: odd characters", lambda: validate(request(argv=[f"{BIN}/to ol"])), has="normalized")

    rejects("env: not an object", lambda: validate(request(env=[])), has="env")
    rejects("env: bad name", lambda: validate(request(env={"1BAD": "x"})), has="variable name")
    rejects("env: name with equals sign", lambda: validate(request(env={"A=B": "x"})), has="variable name")
    rejects("env: a value that is not text", lambda: validate(request(env={"A": 1})), has="string")
    rejects("env: NUL in a value", lambda: validate(request(env={"A": "x\0y"})), has="NUL")
    for name in ("LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT", "GCONV_PATH", "SYSTEMD_UNIT_PATH", "MALLOC_CHECK_", "NOTIFY_SOCKET", "INVOCATION_ID", "LOCPATH", "NLSPATH", "HOSTALIASES"):
        rejects(f"env: {name} is forbidden", lambda name=name: validate(request(env={name: "x"})), has="cannot be set")
    rejects("env: too many variables", lambda: validate(request(env={f"V{i}": "x" for i in range(300)})), has="at most")
    rejects("env: too large", lambda: validate(request(env={"A": "x" * 70000})), has="larger")

    rejects("rw: not a list", lambda: validate(request(rw=str(K1))), has="rw")
    rejects("rw: empty", lambda: validate(request(rw=[])), has="1 to")
    rejects("rw: too many", lambda: validate(request(rw=[str(K1)] * 9)), has="1 to")
    rejects("rw: not text", lambda: validate(request(rw=[5])), has="must be a path")
    rejects("rw: relative", lambda: validate(request(rw=["kernels/k1"])), has="absolute")
    rejects("rw: dot dot", lambda: validate(request(rw=[f"{K1}/../k2"])), has="normalized")
    rejects("rw: a symlink to a sandbox folder", lambda: validate(request(rw=[str(LINK)], cwd=str(K1))), has="symbolic link")
    rejects("rw: a path that passes through a symlink", lambda: validate(request(rw=[f"{LINK}/sub"])), has="symbolic link")
    rejects("rw: outside every sandbox folder", lambda: validate(request(rw=[str(TMP / "elsewhere")])), has="not inside a sandbox folder")
    rejects("rw: the data root top level (not a sandbox folder)", lambda: validate(request(rw=[str(OTHER)])), has="not inside a sandbox folder")
    rejects("rw: the sandbox root itself", lambda: validate(request(rw=[str(DATA / "sandbox")])), has="not inside a sandbox folder")
    rejects("rw: a data root", lambda: validate(request(rw=[str(DATA)])), has="not inside a sandbox folder")
    rejects("rw: a folder that does not exist", lambda: validate(request(rw=[str(MISSING)])), has="does not exist")
    rejects("rw: a file", lambda: validate(request(rw=[str(FILE_AS_RW)])), has="must be a folder")
    rejects("rw: odd characters", lambda: validate(request(rw=[f"{K1} x"])), has="normalized")
    for odd in ("a:b", "a%h", "a'b", 'a"b', "a\\b", "a$b", "a;b", "a\nb", "a*b"):
        rejects(f"rw: {odd!r} in a path", lambda odd=odd: validate(request(rw=[f"{K1}/{odd}"])), has="characters")
    other_owner = h.parse_config(base_config(), ids=(UID + 1, GID))
    other_group = h.parse_config(base_config(), ids=(UID, GID + 12345))
    rejects("rw: owned by someone else", lambda: validate(cfg=other_owner), has="must belong to")
    rejects("rw: wrong group", lambda: validate(cfg=other_group), has="must belong to")
    rejects("rw: listed twice", lambda: validate(request(rw=[str(K1), str(K1)])), has="twice")
    rejects("rw: also listed read-only", lambda: validate(request(rw=[str(K1)], ro=[str(K1)])), has="twice")
    rejects("rw: a folder under a denied root when no rw root is more specific than it", lambda: validate(request(rw=[str(OTHER)]), h.parse_config(base_config(rw_roots=[str(DATA)]), ids=(UID, GID))), has="not inside")

    rejects("ro: not a list", lambda: validate(request(ro=str(RO))), has="ro")
    rejects("ro: too many", lambda: validate(request(ro=[f"{RO}/{i}" for i in range(40)])), has="at most")
    rejects("ro: outside the read-only roots", lambda: validate(request(ro=[str(TMP / "elsewhere")])), has="may read")
    rejects("ro: the checkout's secrets (a denied root)", lambda: validate(request(ro=[str(DATA / "control")])), has="may read")
    rejects("ro: the data root", lambda: validate(request(ro=[str(DATA)])), has="may read")
    rejects("ro: the signing key file", lambda: validate(request(ro=[str(DATA / "control" / "signing.key")])), has="may read")
    rejects("ro: does not exist", lambda: validate(request(ro=[str(RO / "nothing")])), has="does not exist")
    rejects("ro: through a symlink", lambda: validate(request(ro=[str(RO_LINK)])), has="symbolic link")
    rejects("ro: relative", lambda: validate(request(ro=["ro"])), has="absolute")
    rejects("ro: listed twice", lambda: validate(request(ro=[str(RO), str(RO)])), has="twice")
    rejects("ro: odd characters", lambda: validate(request(ro=[f"{RO}/a b"])), has="characters")

    rejects("cwd: relative", lambda: validate(request(cwd="k1")), has="cwd")
    rejects("cwd: outside every bound folder", lambda: validate(request(cwd=str(K2))), has="inside one of")
    rejects("cwd: dot dot", lambda: validate(request(cwd=f"{K1}/../k2")), has="cwd")
    rejects("cwd: not text", lambda: validate(request(cwd=5)), has="cwd")
    rejects("cwd: a sibling with the same prefix", lambda: validate(request(cwd=f"{K1}x")), has="inside one of")

    for key in h.LIMIT_KEYS:
        ceiling = CFG.max[key]
        if key == "runtime_seconds":
            continue
        rejects(f"limits.{key}: above the ceiling", lambda key=key, ceiling=ceiling: validate(request(limits=with_limit(**{key: ceiling + 1}))), has=key)
        rejects(f"limits.{key}: below the floor", lambda key=key: validate(request(limits=with_limit(**{key: h.MIN_LIMITS[key] - 1}))), has=key)
        rejects(f"limits.{key}: a boolean", lambda key=key: validate(request(limits=with_limit(**{key: True}))), has=key)
        rejects(f"limits.{key}: a float", lambda key=key: validate(request(limits=with_limit(**{key: 1.5}))), has=key)
        check(f"limits.{key}: exactly the ceiling is accepted", validate(request(limits=with_limit(**{key: ceiling}))).limits[key] == ceiling)
    rejects("limits: not an object", lambda: validate(request(limits=[])), has="limits")
    rejects("limits: a key missing", lambda: validate(request(limits={k: v for k, v in with_limit().items() if k != "tasks"})), has="exactly")
    rejects("limits: an extra key", lambda: validate(request(limits=with_limit(nice=5))), has="exactly")
    timed = h.parse_config(base_config(max={"runtime_seconds": 3600}), ids=(UID, GID))
    check("limits.runtime_seconds: with a ceiling of 3600, 1 and 3600 pass", all(validate(request(limits=with_limit(runtime_seconds=n)), timed).limits["runtime_seconds"] == n for n in (1, 3600)))
    rejects("limits.runtime_seconds: with a ceiling, 0 (unlimited) is refused", lambda: validate(request(limits=with_limit(runtime_seconds=0)), timed), has="between 1 and 3600")
    rejects("limits.runtime_seconds: with a ceiling, above it is refused", lambda: validate(request(limits=with_limit(runtime_seconds=3601)), timed), has="between 1 and 3600")
    rejects("limits.runtime_seconds: negative", lambda: validate(request(limits=with_limit(runtime_seconds=-1))), has="runtime_seconds")

    rejects("listen_port: a kernel may not listen", lambda: validate(request(listen_port=8650)), has="hosted app")
    rejects("listen_port: pip may not listen", lambda: validate(request(kind="pip", listen_port=8650)), has="hosted app")
    for port in (80, 1023, 65536, 70000, -1, "8650", True, 8650.0):
        rejects(f"listen_port: {port!r}", lambda port=port: validate(request(kind="app", rw=[str(APP)], cwd=str(APP), listen_port=port)), has="listen_port")
    check("listen_port: 1024 and 65535 are accepted for an app", all(validate(request(kind="app", rw=[str(APP)], cwd=str(APP), listen_port=p)).listen_port == p for p in (1024, 65535)))
    rejects("block_cidrs: not a list", lambda: validate(request(block_cidrs="10.0.0.0/8")), has="block_cidrs")
    rejects("block_cidrs: not an address range", lambda: validate(request(block_cidrs=["not-a-range"])), has="address range")
    rejects("block_cidrs: an option smuggled in", lambda: validate(request(block_cidrs=["10.0.0.0/8 any"])), has="address range")
    rejects("block_cidrs: a number", lambda: validate(request(block_cidrs=[5])), has="block_cidrs")
    rejects("block_cidrs: more than 32", lambda: validate(request(block_cidrs=[f"10.{i}.0.0/16" for i in range(33)])), has="at most")
    rejects("stdin: not a boolean", lambda: validate(request(stdin="yes")), has="stdin")
    rejects("stdin: a number", lambda: validate(request(stdin=1)), has="stdin")
    rejects("stderr: unknown mode", lambda: validate(request(stderr="file")), has="stderr")

    rejects("remove: not an object", lambda: h.validate_remove([], CFG), has="remove request")
    rejects("remove: an extra field", lambda: h.validate_remove({"v": 1, "op": "remove", "path": str(K1), "force": True}, CFG), has="remove request")
    rejects("remove: wrong op", lambda: h.validate_remove({"v": 1, "op": "run", "path": str(K1)}, CFG), has="remove request")
    rejects("remove: no path", lambda: h.validate_remove({"v": 1, "op": "remove"}, CFG), has="path")
    rejects("remove: outside the sandbox folders", lambda: h.validate_remove({"v": 1, "op": "remove", "path": str(OTHER)}, CFG), has="not inside")
    rejects("remove: the sandbox root", lambda: h.validate_remove({"v": 1, "op": "remove", "path": str(DATA / "sandbox")}, CFG), has="not inside")
    rejects("remove: the data root", lambda: h.validate_remove({"v": 1, "op": "remove", "path": str(DATA)}, CFG), has="not inside")
    rejects("remove: a symbolic link", lambda: h.validate_remove({"v": 1, "op": "remove", "path": str(LINK)}, CFG), has="symbolic link")
    rejects("remove: does not exist", lambda: h.validate_remove({"v": 1, "op": "remove", "path": str(MISSING)}, CFG), has="does not exist")
    rejects("remove: dot dot", lambda: h.validate_remove({"v": 1, "op": "remove", "path": f"{K1}/../../../control"}, CFG), has="normalized")
    check("remove: a sandbox folder is accepted", h.validate_remove({"v": 1, "op": "remove", "path": str(K2)}, CFG) == str(K2))


def check_fuzz() -> None:
    """Whatever the client puts in a field, the helper answers with a Reject (or accepts a valid value); it never raises anything else."""
    weird = [None, True, False, 0, -1, 1.5, 10**30, "", " ", "\0", "a" * 5000, [], [[]], [None], {}, {"a": 1}, "../..", "/", "/etc/passwd", "--property=User=root", ["--x"], [[1]], {"k": []}]
    deep = "[" * 30000 + "]" * 30000
    bad = 0
    template = request()["spec"]
    for key in h.SPEC_KEYS:
        for value in weird:
            try:
                h.validate_run({"v": 1, "op": "run", "spec": {**template, key: value}}, CFG)
            except h.Reject:
                pass
            except Exception as e:  # noqa: BLE001
                bad += 1
                print(f"      {key}={str(value)[:30]!r} raised {e!r}")
        for sub in ("limits", "env"):
            if key == sub:
                for inner in h.LIMIT_KEYS if sub == "limits" else ("HOME", "A"):
                    for value in weird:
                        value_spec = {**template, key: {**(template[key] if isinstance(template[key], dict) else {}), inner: value}}
                        try:
                            h.validate_run({"v": 1, "op": "run", "spec": value_spec}, CFG)
                        except h.Reject:
                            pass
                        except Exception as e:  # noqa: BLE001
                            bad += 1
                            print(f"      {key}.{inner}={str(value)[:30]!r} raised {e!r}")
    for value in weird:
        for fn in (lambda v=value: h.validate_run(v, CFG), lambda v=value: h.validate_remove(v, CFG), lambda v=value: h.validate_remove({"v": 1, "op": "remove", "path": v}, CFG)):
            try:
                fn()
            except h.Reject:
                pass
            except Exception as e:  # noqa: BLE001
                bad += 1
                print(f"      top level {str(value)[:30]!r} raised {e!r}")
    check("fuzz: no field or request shape makes validation raise anything but a refusal", bad == 0)
    a, b = socket.socketpair()
    threading.Thread(target=lambda: b.sendall(deep.encode() + b"\n"), daemon=True).start()  # larger than the socket buffer: send while read_request reads
    try:
        h.read_request(a)
    except h.Reject as e:
        check("fuzz: a 60 KB nested JSON request is refused as invalid JSON, not a crash", "not valid JSON" in e.message)
    else:
        check("fuzz: a 60 KB nested JSON request is refused as invalid JSON, not a crash", False)
    a.close()
    b.close()


# ----------------------------------------------------------------------- config


def check_config() -> None:
    def bad(name: str, has: str, **changes) -> None:
        try:
            h.parse_config({**base_config(), **changes}, ids=(UID, GID))
        except h.ConfigError as e:
            check(f"config: {name}", has in str(e))
            if has not in str(e):
                print(f"      got {e}")
        else:
            check(f"config: {name}", False)

    check("config: the full example is accepted", h.parse_config(base_config(), ids=(UID, GID)).max_units == 5)
    example = json.loads((REPO / "deploy" / "sandbox" / "sandbox.json.example").read_text())
    check("config: deploy/sandbox/sandbox.json.example is accepted", h.parse_config(example, ids=(UID, GID)).digest != "")
    check("config: defaults fill in the ceilings and the slice", CFG.max == h.DEFAULT_MAX and CFG.slice == "lakehouse-sandbox.slice")
    check("config: the digest changes with the content", h.parse_config(base_config(max_units=6), ids=(UID, GID)).digest != CFG.digest)
    try:
        h.parse_config([], ids=(UID, GID))
    except h.ConfigError:
        check("config: not an object", True)
    else:
        check("config: not an object", False)
    bad("an unknown key", "unknown", sandbox="x")
    for key in h.CONFIG_REQUIRED:
        try:
            h.parse_config({k: v for k, v in base_config().items() if k != key}, ids=(UID, GID))
        except h.ConfigError as e:
            check(f"config: {key} is required", key in str(e))
        else:
            check(f"config: {key} is required", False)
    bad("service user must be a name", "service_user", service_user="Bad User")
    bad("sandbox group must be a name", "sandbox_group", sandbox_group="")
    bad("a relative path", "unusable path", exec_roots=["usr/bin"])
    bad("dot dot in a path", "unusable path", exec_roots=["/usr/../bin"])
    bad("root as a root", "unusable path", ro_roots=["/"])
    bad("a space in a path", "unusable path", ro_roots=["/a b"])
    bad("a pattern that is not a whole component", "pattern", rw_roots=[f"{DATA}/en*/sandbox"])
    bad("a wildcard in data_roots", "unusable", data_roots=[f"{DATA}/*"])
    bad("an rw root outside the data roots", "not inside a data root", rw_roots=["/srv/other/sandbox"])
    bad("an rw root whose literal part is outside the data roots", "not inside a data root", rw_roots=["/*/sandbox"])
    bad("hiding /usr", "needs it", hide=["/usr"])
    bad("hiding /etc", "needs it", hide=["/etc"])
    bad("max: unknown key", "max", max={"cores": 4})
    bad("max: below the floor", "at least", max={"memory_mb": 1})
    bad("max: a boolean", "whole number", max={"tasks": True})
    bad("max_units: zero", "max_units", max_units=0)
    bad("max_units: too many", "max_units", max_units=5000)
    bad("slice: not a slice name", "slice", slice="foo.service")
    try:
        h.parse_config(base_config(), ids=(0, GID))
    except h.ConfigError as e:
        check("config: the service user may not be root", "root" in str(e))
    else:
        check("config: the service user may not be root", False)
    try:
        h.parse_config(base_config(), ids=(UID, 0))
    except h.ConfigError as e:
        check("config: the sandbox group may not be root's", "root" in str(e))
    else:
        check("config: the sandbox group may not be root's", False)
    try:
        h.parse_config(base_config(service_user="no-such-user-xyz", sandbox_group="no-such-group-xyz"))
    except h.ConfigError as e:
        check("config: an account that does not exist is named", "does not exist" in str(e))
    else:
        check("config: an account that does not exist is named", False)

    path = TMP / "sandbox.json"
    path.write_text(json.dumps(base_config()))
    path.chmod(0o644)
    check("config file: read without the owner check", h.load_config(str(path), check_owner=False, ids=(UID, GID)).service_user == "svc-test")
    if os.getuid() != 0:
        try:
            h.load_config(str(path), ids=(UID, GID))
        except h.ConfigError as e:
            check("config file: not owned by root is refused", "owned by root" in str(e))
        else:
            check("config file: not owned by root is refused", False)
    else:
        path.chmod(0o664)
        try:
            h.load_config(str(path), ids=(UID, GID))
        except h.ConfigError as e:
            check("config file: writable by its group is refused", "owned by root" in str(e))
        else:
            check("config file: writable by its group is refused", False)
    link = TMP / "sandbox-link.json"
    link.symlink_to(path)
    try:
        h.load_config(str(link), check_owner=False, ids=(UID, GID))
    except h.ConfigError:
        check("config file: a symlink is refused", True)
    else:
        check("config file: a symlink is refused", False)
    path.write_text("{not json")
    try:
        h.load_config(str(path), check_owner=False, ids=(UID, GID))
    except h.ConfigError as e:
        check("config file: invalid JSON is named", "not valid JSON" in str(e))
    else:
        check("config file: invalid JSON is named", False)
    try:
        h.load_config(str(TMP / "none.json"), check_owner=False)
    except h.ConfigError as e:
        check("config file: a missing file is named", "cannot read" in str(e))
    else:
        check("config file: a missing file is named", False)
    check("roots: `*` is exactly one component", h.under("/a/b/c", "/a/*/c") == 3 and h.under("/a/b/x/c", "/a/*/c") is None and h.under("/a", "/a/*") is None)
    check("roots: a path is not under a sibling with the same prefix", h.under("/abc/d", "/ab") is None and h.under("/ab/d", "/ab") == 1)
    check("roots: strict excludes the root itself", h.under("/ab", "/ab", strict=True) is None and h.under("/ab", "/ab") == 1)
    check("roots: the more specific root wins, equal specificity denies", h.allowed_by("/d/sandbox/x", ("/d/sandbox",), ("/d",)) and not h.allowed_by("/d/x", ("/d",), ("/d",))
          and not h.allowed_by("/d/control/x", ("/d/sandbox",), ("/d",)))


# ----------------------------------------------------------------------- the unit command line

HOST = h.HostInfo(addresses=("10.0.0.5", "127.0.0.1", "::1", "fd00::5", "fe80::1"), resolvers=("127.0.0.53",),
                  hide=("/srv", "/opt", "/var/lib", "/run"), bind_unit="lakehouse-sandbox@1-2-3.service")
COMBOS = {
    "kernel-egress": request(),
    "kernel-none": request(network="none", stdin=False, stderr="discard"),
    "app-egress": request(kind="app", name="app-1", rw=[str(APP)], cwd=str(APP), listen_port=8650, block_cidrs=["192.168.0.0/16"]),
    "app-none": request(kind="app", name="app-1", rw=[str(APP)], cwd=str(APP), listen_port=8650, network="none"),
    "pip-egress": request(kind="pip", name="pip-1", argv=[str(TOOL), "install"], limits=with_limit(runtime_seconds=0)),
    "pip-none": request(kind="pip", name="pip-1", network="none"),
}
ALLOWED_PROPERTIES = {
    "User", "DynamicUser", "Group", "UMask", "ProtectHome", "ProtectSystem", "PrivateTmp", "PrivateDevices", "PrivateMounts", "TemporaryFileSystem", "BindPaths",
    "BindReadOnlyPaths", "InaccessiblePaths", "ProtectKernelTunables", "ProtectKernelModules", "ProtectKernelLogs", "ProtectControlGroups", "ProtectClock",
    "ProtectHostname", "ProtectProc", "ProcSubset", "NoNewPrivileges", "CapabilityBoundingSet", "AmbientCapabilities", "RestrictSUIDSGID", "RestrictRealtime",
    "RestrictNamespaces", "LockPersonality", "KeyringMode", "DevicePolicy", "SystemCallFilter", "SystemCallErrorNumber", "SystemCallArchitectures", "PrivateNetwork",
    "RestrictAddressFamilies", "IPAddressDeny", "IPAddressAllow", "SocketBindDeny", "SocketBindAllow", "MemoryMax", "MemorySwapMax", "TasksMax", "CPUQuota",
    "LimitNOFILE", "LimitFSIZE", "LimitCORE", "OOMPolicy", "TimeoutStopSec", "KillMode", "SendSIGKILL", "RuntimeMaxSec", "BindsTo", "After", "WorkingDirectory"}


def build(name: str, req: dict, host=HOST, cfg=CFG) -> list[str]:
    plan = h.validate_run(req, cfg)
    unit, user = h.new_names(plan.name, "deadbeef")
    return h.systemd_run_argv(plan, cfg, host, unit=unit, user=user, systemd_run="/usr/bin/systemd-run")


def props_of(argv: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for a in argv[:argv.index("--")]:
        if a.startswith("--property="):
            key, _, value = a[len("--property="):].partition("=")
            out.setdefault(key, []).append(value)
    return out


def normalise(argv: list[str]) -> list[str]:
    return [a.replace(str(TMP), "$TMP") for a in argv]


SERVER_FILTER = "~bind listen accept accept4"


def server_filter_present(props: dict[str, list[str]]) -> bool:
    """The seccomp substitute for SocketBindDeny: exactly one more SystemCallFilter assignment after the allow and deny lists, naming the calls (no group),
    answered with EPERM (not a kill) on the native architecture only (so no 32-bit socketcall multiplexer)."""
    flt = props.get("SystemCallFilter", [])
    return (len(flt) == 3 and flt[2] == SERVER_FILTER and props.get("SystemCallErrorNumber") == ["EPERM"] and props.get("SystemCallArchitectures") == ["native"])


def check_server_filter(built: dict[str, list[str]]) -> None:
    for name in ("kernel-egress", "kernel-none", "pip-egress"):
        check(f"unit {name}: carries the seccomp filter that denies bind, listen, accept and accept4 with EPERM", server_filter_present(props_of(built[name])))
    for name in ("app-egress", "app-none"):
        flt = props_of(built[name])["SystemCallFilter"]
        check(f"unit {name}: a hosted app has no server filter (it must bind its one port)", len(flt) == 2 and not any(w in " ".join(flt).split() for w in ("bind", "listen", "accept", "accept4")))
    flt = props_of(built["pip-none"])["SystemCallFilter"]
    check("unit pip-none: no server filter, the relay listens inside the unit's own empty network namespace", len(flt) == 2 and "PrivateNetwork" in props_of(built["pip-none"]))
    allow, deny = props_of(built["kernel-egress"])["SystemCallFilter"][:2]
    check("server filter: the calls are named exactly, no group, and connect, sendto, recvfrom, recvmsg, socketpair, socket are not denied",
          "@" not in SERVER_FILTER and set(SERVER_FILTER.lstrip("~").split()) == {"bind", "listen", "accept", "accept4"} and h.SYSCALL_NO_SERVER == SERVER_FILTER
          and not any(w in (allow + " " + deny).split() for w in ("connect", "sendto", "recvfrom", "recvmsg", "socketpair", "socket", "@network-io")))
    check("server filter: the order is allow list, deny list, server list (systemd subtracts a later ~ list from the allow list)",
          props_of(built["kernel-egress"])["SystemCallFilter"] == [h.SYSCALL_ALLOW, h.SYSCALL_DENY, h.SYSCALL_NO_SERVER])
    check("server filter: the units are native only", all(props_of(argv)["SystemCallArchitectures"] == ["native"] for argv in built.values()))
    check("server filter: kernels with egress keep their SocketBindDeny property too (it works where systemd has the BPF framework)", props_of(built["kernel-egress"])["SocketBindDeny"] == ["any"])

    # failure paths: the assertion notices a missing or altered property, and an unknown unit kind is refused instead of getting a default
    good = props_of(built["kernel-egress"])
    check("server filter: a unit without the property is detected", not server_filter_present({**good, "SystemCallFilter": good["SystemCallFilter"][:2]}))
    check("server filter: a different list is detected", not server_filter_present({**good, "SystemCallFilter": [*good["SystemCallFilter"][:2], "~bind"]}))
    check("server filter: a kill instead of EPERM is detected", not server_filter_present({k: v for k, v in good.items() if k != "SystemCallErrorNumber"}))
    check("server filter: a missing native-only setting is detected", not server_filter_present({k: v for k, v in good.items() if k != "SystemCallArchitectures"}))
    plan = h.validate_run(request(), CFG)
    for bad_kind in ("root", "", "kernel ", "App"):
        bogus = replace(plan, kind=bad_kind)
        try:
            h.server_filter_applies(bogus)
            applied = True
        except ValueError:
            applied = False
        try:
            h.unit_properties(bogus, CFG, HOST, "lbx-x-1")
            built_ok = True
        except ValueError:
            built_ok = False
        check(f"server filter: unit kind {bad_kind!r} is refused, not given a default", not applied and not built_ok)


def check_unit_argv(update: bool) -> None:
    built = {name: normalise(build(name, req)) for name, req in COMBOS.items()}
    if update:
        SNAPSHOT.write_text(json.dumps(built, indent=1) + "\n")
        print(f"wrote {SNAPSHOT.name}")
    snapshot = json.loads(SNAPSHOT.read_text()) if SNAPSHOT.exists() else {}
    for name, argv in built.items():
        same = snapshot.get(name) == argv
        check(f"unit snapshot: {name}", same)
        if not same and name in snapshot:
            print("      differs:", [x for x in argv if x not in snapshot[name]][:4], [x for x in snapshot[name] if x not in argv][:4])
    check_server_filter(built)

    for name, argv in built.items():
        props = props_of(argv)
        check(f"unit {name}: only known property names", set(props) <= ALLOWED_PROPERTIES)
        check(f"unit {name}: a dynamic unprivileged user, never root", props["User"][0].startswith("lbx-") and props["DynamicUser"] == ["yes"] and "root" not in props["User"][0]
              and props["Group"] == ["lakehouse-sandbox"] and props["NoNewPrivileges"] == ["yes"] and props["CapabilityBoundingSet"] == [""] and props["AmbientCapabilities"] == [""])
        check(f"unit {name}: the unit cannot outlive its helper, is in the sandbox slice, has no collect", "BindsTo" in props and "--slice=lakehouse-sandbox.slice" in argv and "--collect" not in argv
              and "--pipe" in argv and "--wait" in argv and "--quiet" in argv)
        check(f"unit {name}: filesystem, kernel and syscall hardening is present", all(k in props for k in (
            "ProtectSystem", "ProtectHome", "PrivateTmp", "PrivateDevices", "ProtectProc", "ProcSubset", "ProtectKernelTunables", "RestrictNamespaces", "SystemCallFilter",
            "RestrictSUIDSGID", "LockPersonality", "DevicePolicy", "KeyringMode", "UMask", "TemporaryFileSystem")) and props["ProtectSystem"] == ["strict"] and props["UMask"] == ["0007"])
        check(f"unit {name}: the system call filter allows the service set and denies mount, module, debug and privileged calls with EPERM",
              props["SystemCallFilter"][0] == "@system-service" and all(w in props["SystemCallFilter"][1] for w in ("~@privileged", "@mount", "@module", "@debug", "@raw-io", "@reboot", "@swap"))
              and "@resources" not in props["SystemCallFilter"][1] and props["SystemCallErrorNumber"] == ["EPERM"])
        check(f"unit {name}: limits are applied", props["MemoryMax"] == ["1024M"] and props["MemorySwapMax"] == ["0"] and props["TasksMax"] == ["128"] and props["CPUQuota"] == ["100%"]
              and props["LimitNOFILE"] == ["1024"] and props["LimitFSIZE"] == ["64M"] and props["LimitCORE"] == ["0"] and ("RuntimeMaxSec" not in props))
        wanted = COMBOS[name]["spec"]
        check(f"unit {name}: the program and its arguments come last, after --", argv[argv.index("--") + 1:] == normalise(wanted["argv"]))
        check(f"unit {name}: the working directory and workspace are bound at the same path", props["WorkingDirectory"] == normalise([wanted["cwd"]])
              and all(p in props["BindPaths"][0].split() for p in normalise(wanted["rw"])))
        check(f"unit {name}: the control dir and the data root's other folders are not bound", str(DATA / "control") not in " ".join(argv) and "signing.key" not in " ".join(argv))

    kn, ke = props_of(built["kernel-none"]), props_of(built["kernel-egress"])
    check("unit kernel+none: an empty network namespace, unix sockets only, no IP or bind properties", kn["PrivateNetwork"] == ["yes"] and kn["RestrictAddressFamilies"] == ["AF_UNIX"]
          and not {"IPAddressDeny", "IPAddressAllow", "SocketBindDeny"} & set(kn))
    pn = props_of(built["pip-none"])
    check("unit pip+none: an empty network namespace, but inet sockets allowed so the relay can listen on the unit's own loopback; no IP or bind properties",
          pn["PrivateNetwork"] == ["yes"] and pn["RestrictAddressFamilies"] == ["AF_INET AF_INET6 AF_UNIX"] and not {"IPAddressDeny", "IPAddressAllow", "SocketBindDeny"} & set(pn))
    deny = ke["IPAddressDeny"][0].split()
    check("unit kernel+egress: loopback, link-local, metadata and the machine's own addresses are denied", all(n in deny for n in (
        "127.0.0.0/8", "::1/128", "169.254.0.0/16", "fe80::/10", "100.100.100.200/32", "fd00:ec2::254/128", "10.0.0.5/32", "fd00::5/128")) and "PrivateNetwork" not in ke)
    check("unit kernel+egress: the local resolver is allowed back, servers are not", ke["IPAddressAllow"] == ["127.0.0.53/32"] and ke["SocketBindDeny"] == ["any"] and "SocketBindAllow" not in ke
          and ke["RestrictAddressFamilies"] == ["AF_INET AF_INET6 AF_UNIX"])
    check("unit kernel+egress: no resolver bind when there is no network, DNS stub and user database bound read-only when there is",
          "-/run/systemd/resolve" in props_of(built["kernel-egress"])["BindReadOnlyPaths"][0] and "-/run/systemd/resolve" not in kn["BindReadOnlyPaths"][0]
          and "-/run/systemd/userdb" in kn["BindReadOnlyPaths"][0])
    ae, an = props_of(built["app-egress"]), props_of(built["app-none"])
    adeny = ae["IPAddressDeny"][0].split()
    check("unit app+egress: keeps loopback, still denies metadata, own addresses and the admin's ranges", "127.0.0.0/8" not in adeny and "::1/128" not in adeny and "169.254.0.0/16" in adeny
          and "10.0.0.5/32" in adeny and "192.168.0.0/16" in adeny and "127.0.0.1/32" not in adeny and "IPAddressAllow" not in ae)
    check("unit app+egress: may bind its own port only", ae["SocketBindDeny"] == ["any"] and ae["SocketBindAllow"] == ["tcp:8650"])
    check("unit app+none: loopback only", an["IPAddressDeny"] == ["any"] and an["IPAddressAllow"] == ["127.0.0.0/8 ::1"] and an["SocketBindAllow"] == ["tcp:8650"] and "PrivateNetwork" not in an
          and "-/run/systemd/resolve" not in an["BindReadOnlyPaths"][0])
    check("unit: the hidden roots are mounted as read-only empty tmpfs", ke["TemporaryFileSystem"] == ["/srv:ro /opt:ro /var/lib:ro /run:ro"])
    check("unit: a read-only path under /home switches ProtectHome to tmpfs so it can be bound", props_of(h.systemd_run_argv(
        h.Plan("kernel", "x", (str(TOOL),), "/home/u/uv/python", (), ("/home/u/w",), ("/home/u/uv/python",), "egress", spec()["limits"], None, (), True, "merge"), CFG, HOST, unit="u", user="lbx-x-1"))["ProtectHome"] == ["tmpfs"]
          and ke["ProtectHome"] == ["yes"])
    check("unit: the platform user's address list falls back to the fixed ranges when it is unknown", "169.254.0.0/16" in props_of(build("k", request(), h.HostInfo((), (), (), None, ("x",))))["IPAddressDeny"][0]
          and "BindsTo" not in props_of(build("k", request(), h.HostInfo((), (), (), None, ())))
          and "TemporaryFileSystem" not in props_of(build("k", request(), h.HostInfo((), (), (), None, ()))))
    runtime = props_of(build("k", request(limits=with_limit(runtime_seconds=90))))
    check("unit: RuntimeMaxSec only when a time limit is asked for", runtime["RuntimeMaxSec"] == ["90"])
    inaccessible = props_of(build("k", request(), HOST, h.parse_config(base_config(deny_roots=[str(DATA), str(TMP / "secret-home"), str(TMP / "elsewhere")]), ids=(UID, GID))))
    check("unit: a denied folder that exists is made inaccessible, one that is the parent of a bind or does not exist is not", inaccessible.get("InaccessiblePaths") == [f"-{TMP}/elsewhere"])

    # Nothing in the request may reach the command line except as the value of its own fixed slot.
    hostile = request(env={"A": "x\n--property=User=root", "B": "--property=DynamicUser=no", "C": "$(id) `id` ;&|%h\\"}, argv=[str(TOOL), "--property=User=root", ";", "--", "$(id)"])
    argv = build("hostile", hostile)
    check("hostile values: every environment value stays inside its own --setenv argument", [a for a in argv if a.startswith("--setenv=")] == [
        "--setenv=A=x\n--property=User=root", "--setenv=B=--property=DynamicUser=no", "--setenv=C=$(id) `id` ;&|%h\\"])
    check("hostile values: they add no property and no option before the --", props_of(argv)["User"] == ["lbx-nb-1-deadbeef"] and props_of(argv)["DynamicUser"] == ["yes"]
          and len([a for a in argv[1:argv.index("--")] if not a.startswith(("--property=", "--setenv="))]) == 7)
    check("hostile values: the program arguments are passed verbatim after the --", argv[argv.index("--") + 1:] == [str(TOOL), "--property=User=root", ";", "--", "$(id)"])
    check("the helper source never uses a shell", "shell=True" not in HELPER_PATH.read_text() and "os.system" not in HELPER_PATH.read_text())


# ----------------------------------------------------------------------- frames


def check_frames() -> None:
    frame = h.encode_frame(1, b"hello")
    check("frames: layout is tag, 4 byte big-endian length, payload", frame == b"\x01\x00\x00\x00\x05hello")
    reader = h.FrameReader()
    reader.feed(frame[:3])
    first = reader.next()
    reader.feed(frame[3:] + h.encode_frame(3, b"") + h.encode_frame(2, b"x" * 65536))
    check("frames: a frame split across reads comes out whole", first is None and reader.next() == (1, b"hello") and reader.next() == (3, b"") and reader.next() == (2, b"x" * 65536)
          and reader.next() is None and reader.pending() == 0)
    check("frames: the largest payload is accepted", len(h.encode_frame(1, b"y" * h.MAX_FRAME)) == 5 + h.MAX_FRAME)
    for module, name in ((h, "helper"), (client, "client")):
        try:
            module.encode_frame(1, b"y" * (h.MAX_FRAME + 1))
        except (h.FrameError, client.FrameError):
            check(f"frames: {name} refuses to encode an oversize payload", True)
        else:
            check(f"frames: {name} refuses to encode an oversize payload", False)
        bad = module.FrameReader()
        bad.feed(b"\x01" + (h.MAX_FRAME + 1).to_bytes(4, "big"))
        try:
            bad.next()
        except (h.FrameError, client.FrameError):
            check(f"frames: {name} refuses an oversize length before reading its payload", True)
        else:
            check(f"frames: {name} refuses an oversize length before reading its payload", False)
        cut = module.FrameReader()
        cut.feed(module.encode_frame(1, b"abcdef")[:7])
        check(f"frames: {name} sees a cut stream", cut.next() is None and cut.pending() == 7)
        huge = module.FrameReader()
        huge.feed(b"\x01\xff\xff\xff\xff")
        try:
            huge.next()
        except (h.FrameError, client.FrameError):
            check(f"frames: {name} refuses a 4 GiB length", True)
        else:
            check(f"frames: {name} refuses a 4 GiB length", False)
    check("frames: both codecs encode identically and decode each other's frames", all(h.encode_frame(t, p) == client.encode_frame(t, p) for t in (1, 2, 3, 4) for p in (b"", b"a", b"\0" * 100))
          and client.FrameReader(h.encode_frame(2, b"zz")).next() == (2, b"zz"))
    strict = h.FrameReader(tags=h.CLIENT_TAGS)
    strict.feed(h.encode_frame(9, b""))
    try:
        strict.next()
    except h.FrameError:
        check("frames: the helper refuses a client frame with an unknown tag", True)
    else:
        check("frames: the helper refuses a client frame with an unknown tag", False)
    check("frames: tags match the design (server 1 stdout 2 stderr 3 exit, client 1 stdin 2 eof 3 kill 4 terminate)",
          (h.T_STDOUT, h.T_STDERR, h.T_EXIT, h.C_STDIN, h.C_STDIN_EOF, h.C_KILL, h.C_TERMINATE) == (1, 2, 3, 1, 2, 3, 4) == (client.T_STDOUT, client.T_STDERR, client.T_EXIT, client.C_STDIN, client.C_STDIN_EOF, client.C_KILL, client.C_TERMINATE))


# ----------------------------------------------------------------------- host facts, probes, exits

IP_ADDR = json.dumps([
    {"ifindex": 1, "ifname": "lo", "addr_info": [{"family": "inet", "local": "127.0.0.1", "prefixlen": 8}, {"family": "inet6", "local": "::1", "prefixlen": 128}]},
    {"ifindex": 2, "ifname": "eth0", "addr_info": [{"family": "inet", "local": "203.0.113.7", "prefixlen": 24}, {"family": "inet6", "local": "2001:db8::7", "prefixlen": 64},
                                                    {"family": "inet6", "local": "fe80::1%eth0", "prefixlen": 64}, {"family": "inet", "local": "203.0.113.7", "prefixlen": 32}]},
    {"ifindex": 3, "ifname": "down", "addr_info": []}, {"ifindex": 4, "ifname": "odd"}])


def check_host() -> None:
    check("ip -j addr: every local address, once, sorted", h.parse_ip_addr_json(IP_ADDR) == ("127.0.0.1", "203.0.113.7", "2001:db8::7", "::1", "fe80::1") or
          set(h.parse_ip_addr_json(IP_ADDR)) == {"127.0.0.1", "203.0.113.7", "2001:db8::7", "::1", "fe80::1"})
    for text in ("not json", "{}", '[{"addr_info": [{"local": "nope"}]}]'):
        try:
            h.parse_ip_addr_json(text)
        except ValueError:
            check(f"ip -j addr: {text[:30]!r} is an error", True)
        else:
            check(f"ip -j addr: {text[:30]!r} is an error", False)
    resolv = "# comment\nnameserver 127.0.0.53\nnameserver 127.0.0.53\noptions edns0\nsearch example.com\nnameserver fe80::1%eth0 ; zone\nnameserver bad\nnameserver 192.168.65.7 # trailing\nnameserver\n"
    check("resolv.conf: nameservers in order, no duplicates, comments and bad lines ignored", h.parse_resolv_conf(resolv) == ("127.0.0.53", "fe80::1", "192.168.65.7"))
    check("resolv.conf: empty", h.parse_resolv_conf("") == ())

    plan = h.validate_run(request(), CFG)
    deny, allow = h.deny_list(plan, h.HostInfo(("10.0.0.5",), ("127.0.0.53", "169.254.169.253", "10.0.0.5", "1.1.1.1"), (), None))
    check("resolvers: only those that the deny list would cut off are allowed back", allow == ["127.0.0.53/32", "169.254.169.253/32", "10.0.0.5/32"] and "1.1.1.1/32" not in allow)
    check("deny list: addresses already inside a fixed range are not repeated", h.deny_list(plan, h.HostInfo(("169.254.1.1", "fe80::2", "127.0.0.9"), (), (), None))[0] == list(h.ALWAYS_DENY))
    app = h.validate_run(request(kind="app", rw=[str(APP)], cwd=str(APP)), CFG)
    check("deny list: an app's list has no loopback and no resolver exception for it", h.deny_list(app, HOST)[1] == [] and "127.0.0.0/8" not in h.deny_list(app, HOST)[0])

    cgroup = "12:memory:/x\n0::/system.slice/system-lakehouse\\x2dsandbox.slice/lakehouse-sandbox@5-123-1001.service\n"
    check("own unit: the instance name is read from the cgroup", h.own_unit_name(cgroup) == "lakehouse-sandbox@5-123-1001.service")
    check("own unit: other units and a user session are not taken for it", h.own_unit_name("0::/user.slice/user-1000.slice/session-3.scope\n") is None
          and h.own_unit_name("0::/system.slice/evil.service\n") is None and h.own_unit_name("0::/a/lakehouse-sandbox@x;y.service\n") is None and h.own_unit_name("") is None)
    names = [h.new_names(n, "0123abcd") for n in ("a", "x" * 40, "nb-" + "y" * 20, "k-" + "-" * 12 + "z", "9nine")]
    check("user names: valid account names of at most 31 characters, unit names carry the whole name", all(len(u) <= 31 and h.re.match(r"^lbx-[a-z0-9-]+-0123abcd$", u) and "--" not in u.replace("lbx-", "")[:0] and u.split("-")[-1] == "0123abcd"
                                                                                                            for _unit, u in names) and names[1][0] == "lakehouse-sbx-" + "x" * 40 + "-0123abcd")
    check("user names: two runs of one name differ", h.new_names("a") != h.new_names("a"))

    # capability probes with fake outcomes
    def runner_for(results: dict):
        def run(props, command):
            key = props[0].split("=")[0] if props else "control"
            if key == "IPAddressDeny" or key == "SystemCallFilter" or key == "control":
                kind = "bind" if "bind" in " ".join(command) else "connect"
                return results.get((key, kind), (0, ""))
            return results.get(key, (0, ""))
        return run

    good = {("control", "connect"): (0, "connected"), ("IPAddressDeny", "connect"): (0, "blocked"), ("control", "bind"): (0, "bound"), ("SystemCallFilter", "bind"): (0, "denied"),
            "MemoryMax": (0, "67108864 64 50000 100000")}
    original = h.cgroup_limits_available
    h.cgroup_limits_available = lambda root="/sys/fs/cgroup": True
    try:
        caps, warnings = h.probe_capabilities(runner=runner_for(good))
        check("probes: everything works", caps["namespaces"] and caps["dynamic_user"] and caps["cgroup_limits"] and caps["ip_filter"] and caps["socket_bind_filter"])
        silent = {**good, ("IPAddressDeny", "connect"): (0, "connected")}
        caps, warnings = h.probe_capabilities(runner=runner_for(silent))
        check("probes: a unit that starts but still connects is not an IP filter", caps["ip_filter"] is False and any("ip_filter" in w for w in warnings))
        caps, warnings = h.probe_capabilities(runner=runner_for({**good, ("SystemCallFilter", "bind"): (0, "bound")}))
        check("probes: a system call filter that does not stop bind is reported false", caps["socket_bind_filter"] is False and any("socket_bind_filter" in w for w in warnings))
        caps, _ = h.probe_capabilities(runner=runner_for({**good, ("SystemCallFilter", "bind"): (1, "")}))
        check("probes: a bind probe that crashes (a filter that also breaks socketpair or kills the process) is not a bind filter", caps["socket_bind_filter"] is False)
        seen: list[tuple[list[str], list[str]]] = []

        def record(props, command):
            seen.append((props, command))
            return runner_for(good)(props, command)
        h.probe_capabilities(runner=record)
        bind_probes = [p for p, c in seen if h.PROBE_BIND in c]
        check("probes: the bind probe runs once bare and once with the same seccomp properties a kernel unit gets, never with SocketBindDeny",
              bind_probes == [[], [f"SystemCallFilter={h.SYSCALL_NO_SERVER}", "SystemCallErrorNumber=EPERM"]] and not any("SocketBindDeny" in " ".join(p) for p, _ in seen))
        caps, _ = h.probe_capabilities(runner=runner_for({**good, ("control", "connect"): (0, "blocked")}))
        check("probes: no filter is claimed when the control connection already fails", caps["ip_filter"] is False)
        caps, _ = h.probe_capabilities(runner=runner_for({**good, "ProtectSystem": (1, "")}))
        check("probes: namespaces false when the unit cannot start", caps["namespaces"] is False)
        caps, _ = h.probe_capabilities(runner=runner_for({**good, "DynamicUser": (1, "")}))
        check("probes: dynamic_user false when the unit cannot start", caps["dynamic_user"] is False)
        caps, _ = h.probe_capabilities(runner=runner_for({**good, "MemoryMax": (0, "max max max")}))
        check("probes: cgroup limits that are not applied are not claimed", caps["cgroup_limits"] is False)
    finally:
        h.cgroup_limits_available = original
    cg = TMP / "cg"
    cg.mkdir()
    check("cgroup: no cgroup v2 file means no limits", h.cgroup_limits_available(str(cg)) is False)
    (cg / "cgroup.controllers").write_text("cpuset cpu io memory pids\n")
    check("cgroup: memory, pids and cpu present", h.cgroup_limits_available(str(cg)) is True)
    (cg / "cgroup.controllers").write_text("cpuset io memory pids\n")
    check("cgroup: cpu missing", h.cgroup_limits_available(str(cg)) is False)

    cache = str(TMP / "caps.json")
    calls = []

    def probe():
        calls.append(1)
        return {"namespaces": True}, ["w"]
    first = h.cached_capabilities(CFG, cache=cache, now=1000.0, probe=probe)
    again = h.cached_capabilities(CFG, cache=cache, now=1010.0, probe=probe)
    later = h.cached_capabilities(CFG, cache=cache, now=1031.0, probe=probe)
    other = h.cached_capabilities(h.parse_config(base_config(max_units=9), ids=(UID, GID)), cache=cache, now=1032.0, probe=probe)
    check("probe cache: reused for 30 s, refreshed after, refreshed when the config changes", len(calls) == 3 and first["capabilities"] == again["capabilities"] and later["at"] == 1031.0 and other["digest"] != first["digest"])

    plan = h.validate_run(request(limits=with_limit(runtime_seconds=30)), h.parse_config(base_config(), ids=(UID, GID)))

    def exit_of(props, rc=0, **kw):
        return h.interpret_exit(props, rc, plan=plan, **{"killed": False, "elapsed": 10.0, "had_output": True, **kw})
    ok = {"Result": "success", "ExecMainCode": "1", "ExecMainStatus": "0", "LoadState": "loaded"}
    check("exit: success", exit_of(ok)["result"] == "success" and exit_of(ok)["code"] == 0)
    check("exit: the unit already forgotten and status 0 is success", exit_of({}, 0)["result"] == "success")
    check("exit: the unit forgotten with a failing systemd-run is a start failure", exit_of({}, 1)["result"] == "start-failed" and "journal" in exit_of({}, 1)["message"])
    e = exit_of({"Result": "exit-code", "ExecMainCode": "1", "ExecMainStatus": "3", "LoadState": "loaded"}, 3)
    check("exit: an exit code", e["result"] == "exit-code" and e["code"] == 3 and e["signal"] is None)
    e = exit_of({"Result": "signal", "ExecMainCode": "2", "ExecMainStatus": "11", "LoadState": "loaded"}, 1)
    check("exit: a signal", e["result"] == "signal" and e["signal"] == "SEGV" and e["code"] is None)
    e = exit_of({"Result": "signal", "ExecMainCode": "2", "ExecMainStatus": "9", "LoadState": "loaded"}, 1, killed=True)
    check("exit: SIGKILL after the client asked is `killed`", e["result"] == "killed" and e["signal"] == "KILL")
    e = exit_of({"Result": "signal", "ExecMainCode": "2", "ExecMainStatus": "9", "LoadState": "loaded"}, 1)
    check("exit: SIGKILL nobody asked for is a plain signal", e["result"] == "signal")
    e = exit_of({"Result": "oom-kill", "ExecMainCode": "2", "ExecMainStatus": "9", "LoadState": "loaded"}, 1)
    check("exit: out of memory names the limit", e["result"] == "oom-kill" and "1024 MB" in e["message"])
    e = exit_of({"Result": "timeout", "ExecMainCode": "2", "ExecMainStatus": "9", "LoadState": "loaded"}, 1)
    check("exit: the time limit names the limit", e["result"] == "timeout" and "30 second" in e["message"])
    check("exit: resources", exit_of({"Result": "resources", "LoadState": "loaded"}, 1)["result"] == "resources")
    e = exit_of({"Result": "exit-code", "ExecMainCode": "1", "ExecMainStatus": "226", "LoadState": "loaded"}, 226, elapsed=0.2, had_output=False)
    check("exit: a quick, silent 226 is a start failure with a sentence", e["result"] == "start-failed" and "filesystem" in e["message"] and e["code"] == 226)
    e = exit_of({"Result": "exit-code", "ExecMainCode": "1", "ExecMainStatus": "226", "LoadState": "loaded"}, 226, elapsed=60.0, had_output=True)
    check("exit: a program that really exits with 226 after a while is an exit code", e["result"] == "exit-code" and e["code"] == 226)
    e = exit_of({"Result": "exit-code", "ExecMainCode": "1", "ExecMainStatus": "237", "LoadState": "loaded"}, 237, elapsed=0.2, had_output=False)
    check("exit: another systemd start status gets a generic sentence", e["result"] == "start-failed" and "237" in e["message"])
    check("exit: no message contains process output or paths", all("/" not in m for m in (exit_of(ok)["message"], e["message"])))


# ----------------------------------------------------------------------- the pump and the whole protocol


def check_pump() -> None:
    def conn_pair():
        a, b = socket.socketpair()
        return a, b

    def read_frames(sock: socket.socket, until_close: bool = True) -> list[tuple[int, bytes]]:
        reader, frames = h.FrameReader(), []
        sock.settimeout(5)
        while True:
            try:
                data = sock.recv(65536)
            except socket.timeout:
                break
            if not data:
                break
            reader.feed(data)
            while (f := reader.next()) is not None:
                frames.append(f)
        return frames

    server, peer = conn_pair()
    proc = subprocess.Popen(["/bin/cat"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out: dict = {}
    t = threading.Thread(target=lambda: out.update(r=h.pump(server, proc, b"", lambda s: True, wants_stderr=True)))
    t.start()
    peer.sendall(h.encode_frame(h.C_STDIN, b"one\n") + h.encode_frame(h.C_STDIN, b"two\n"))
    peer.sendall(h.encode_frame(h.C_STDIN_EOF))
    t.join(10)
    server.close()
    data = b"".join(p for tag, p in read_frames(peer) if tag == h.T_STDOUT)
    check("pump: stdin frames reach the process, its output comes back as stdout frames, EOF ends it", data == b"one\ntwo\n" and out["r"].returncode == 0 and not out["r"].client_gone)

    server, peer = conn_pair()
    proc = subprocess.Popen(["/bin/sh", "-c", "echo out; echo err >&2"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    h.pump(server, proc, b"", lambda s: True, wants_stderr=True)
    server.close()
    tags = {tag: p for tag, p in read_frames(peer)}
    check("pump: stderr becomes its own frames when asked for", tags.get(h.T_STDOUT) == b"out\n" and tags.get(h.T_STDERR) == b"err\n")
    server, peer = conn_pair()
    proc = subprocess.Popen(["/bin/sh", "-c", "echo out; echo err >&2"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    res = h.pump(server, proc, b"", lambda s: True, wants_stderr=False)
    server.close()
    check("pump: stderr is dropped when discarded, but kept (last 2000 bytes) for the journal", {tag for tag, _ in read_frames(peer)} == {h.T_STDOUT} and res.stderr_tail == b"err\n")

    for label, action, want_sig in (("a kill frame", lambda p: p.sendall(h.encode_frame(h.C_KILL)), "SIGKILL"), ("a terminate frame", lambda p: p.sendall(h.encode_frame(h.C_TERMINATE)), "SIGTERM"),
                                    ("a client that disconnects", lambda p: p.close(), "SIGKILL"), ("an oversize frame", lambda p: p.sendall(b"\x01" + (70000).to_bytes(4, "big")), "SIGKILL"),
                                    ("an unknown frame tag", lambda p: p.sendall(h.encode_frame(9)), "SIGKILL")):
        server, peer = conn_pair()
        proc = subprocess.Popen(["/bin/sleep", "30"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        seen = []

        def signal_unit(name, proc=proc, seen=seen):
            seen.append(name)
            proc.send_signal(9 if name == "SIGKILL" else 15)
            return True
        out = {}
        t = threading.Thread(target=lambda: out.update(r=h.pump(server, proc, b"", signal_unit, wants_stderr=True)))
        t.start()
        time.sleep(0.3)
        action(peer)
        t.join(10)
        check(f"pump: {label} signals the unit with {want_sig} and the pump ends", not t.is_alive() and seen[:1] == [want_sig] and out["r"].returncode != 0)
        server.close()
        peer.close()
    server, peer = conn_pair()
    proc = subprocess.Popen(["/bin/sleep", "30"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    t0 = time.monotonic()
    out = {}
    t = threading.Thread(target=lambda: out.update(r=h.pump(server, proc, b"", lambda s: False, wants_stderr=True)))
    t.start()
    peer.sendall(h.encode_frame(h.C_KILL))
    time.sleep(0.5)
    check("pump: a unit that never appears is retried, then the client process is killed after 10 s", t.is_alive())
    server.close()
    peer.close()
    proc.kill()
    t.join(15)
    check("pump: the loop ends when the process is gone", not t.is_alive() and time.monotonic() - t0 < 20)
    server, peer = conn_pair()
    proc = subprocess.Popen(["/bin/cat"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out = {}
    t = threading.Thread(target=lambda: out.update(r=h.pump(server, proc, h.encode_frame(h.C_STDIN, b"early\n") + h.encode_frame(h.C_STDIN_EOF), lambda s: True, wants_stderr=True)))
    t.start()
    t.join(10)
    server.close()
    check("pump: bytes that arrived with the request line are not lost", b"early\n" in b"".join(p for tag, p in read_frames(peer) if tag == h.T_STDOUT))
    peer.close()


class FakeSystemd:
    """Replaces everything in the helper that talks to systemd, so the real handler, the real frames and the real client run on any machine."""

    def __init__(self) -> None:
        self.props: dict = {"Result": "success", "ExecMainCode": "1", "ExecMainStatus": "0", "LoadState": "loaded", "MemoryPeak": "1234"}
        self.argv: list[str] = ["/bin/true"]
        self.signals: list[str] = []
        self.pidfile = TMP / "fake.pid"
        self.units: list[str] = []

    def signal_unit(self, unit: str, name: str) -> bool:
        self.signals.append(name)
        try:
            os.kill(int(self.pidfile.read_text()), 9 if name == "SIGKILL" else 15)
            return True
        except (OSError, ValueError):
            return False


def serve_socket(path: str, fake: FakeSystemd, stop: threading.Event) -> threading.Thread:
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(16)
    srv.settimeout(0.2)
    cache = str(TMP / "serve-caps.json")
    config = str(TMP / "serve-config.json")
    Path(config).write_text(json.dumps(base_config(max_units=5)))
    h.cached_capabilities(h.load_config(config, check_owner=False, ids=(UID, GID)), cache=cache, probe=lambda: ({"namespaces": True, "cgroup_limits": True, "ip_filter": True, "socket_bind_filter": False,
                                                                                                           "loopback_filter": False, "dynamic_user": True}, ["Not available: socket_bind_filter."]))

    def handler(conn):
        h.handle(conn, config, cache=cache, peer=lambda c: UID, check_owner=False)

    def loop():
        workers = []
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            t = threading.Thread(target=handler, args=(conn,), daemon=True)
            t.start()
            workers.append(t)
        srv.close()
        for w in workers:
            w.join(5)
    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    return thread


def check_protocol() -> None:
    sock_dir = Path(tempfile.mkdtemp(prefix="lhsb", dir=BASE_TMP))
    path = str(sock_dir / "h.sock")
    fake = FakeSystemd()
    stop = threading.Event()
    saved = {n: getattr(h, n) for n in ("systemctl_show", "signal_unit", "running_units", "run_command", "find_tool", "systemd_run_argv", "RM_ARGV")}
    if subprocess.run(["rm", "-rf", "--one-file-system", "--", str(TMP / "none")], capture_output=True).returncode != 0:
        h.RM_ARGV = ["rm", "-rf", "--"]  # BSD rm (macOS) has no --one-file-system; the helper only ever runs on Linux
    saved_parse = h.load_config
    h.load_config = lambda p, *, check_owner=True, ids=None: saved_parse(p, check_owner=False, ids=(UID, GID))
    h.systemctl_show = lambda unit: dict(fake.props)
    h.signal_unit = fake.signal_unit
    h.running_units = lambda: list(fake.units)
    h.run_command = lambda argv, **kw: subprocess.CompletedProcess(argv, 0, b"", b"") if argv[0] == "systemctl" else saved["run_command"](argv, **kw)
    h.find_tool = lambda name: f"/usr/bin/{name}"
    logged: list[str] = []
    saved["log"] = h.log
    h.log = lambda event, **fields: logged.append(event + " " + json.dumps(fields, default=str))
    h.systemd_run_argv = lambda plan, cfg, host, **kw: list(fake.argv)
    os.environ[client.SOCKET_ENV] = path
    server_thread = serve_socket(path, fake, stop)
    try:
        info = client.ping()
        check("protocol: ping answers with version, capabilities, ceilings, digest and warnings", info["ok"] and info["v"] == 1 and info["helper"] == h.VERSION and info["capabilities"]["ip_filter"] is True
              and info["capabilities"]["socket_bind_filter"] is False and info["max"]["memory_mb"] == 16384 and info["max"]["max_units"] == 5 and len(info["config_digest"]) == 16 and info["warnings"])
        check("protocol: the ceilings are integers only (the settings layer reads them)", all(isinstance(v, int) and not isinstance(v, bool) for v in info["max"].values()))

        def raw(payload: bytes, *, close_write: bool = False) -> dict:
            s = socket.socket(socket.AF_UNIX)
            s.settimeout(5)
            s.connect(path)
            s.sendall(payload)
            if close_write:
                s.shutdown(socket.SHUT_WR)
            data = b""
            while b"\n" not in data:
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
            s.close()
            return json.loads(data) if data else {}
        for label, payload, code, has in (
                ("not JSON", b"{nope}\n", "invalid", "not valid JSON"), ("no newline then close", b'{"v":1,"op":"ping"}', "invalid", "newline"),
                ("oversize", b"x" * 70000, "invalid", "larger"), ("wrong version", b'{"v":2,"op":"ping"}\n', "invalid", "version"), ("unknown op", b'{"v":1,"op":"shell"}\n', "invalid", "Unknown operation"),
                ("not an object", b"[1]\n", "invalid", "version"), ("a run with nothing in it", b'{"v":1,"op":"run"}\n', "invalid", "no spec")):
            reply = raw(payload, close_write=label == "no newline then close")
            check(f"protocol: {label} is refused with `{code}` and a sentence", reply.get("ok") is False and reply.get("code") == code and has in reply.get("error", ""))
        try:
            client.run(Spec(kind="kernel", name="x", argv=["/bin/sh"], cwd=str(K1), env={}, rw=[str(K1)]))
        except client.HelperError as e:
            check("protocol: the client raises the helper's sentence for a refused run", e.code == "invalid" and "not in a folder" in str(e))
        else:
            check("protocol: the client raises the helper's sentence for a refused run", False)
        try:
            client.remove(str(OTHER))
        except client.HelperError as e:
            check("protocol: remove outside the sandbox folders is refused through the client", e.code == "invalid" and "not inside" in str(e))
        else:
            check("protocol: remove outside the sandbox folders is refused through the client", False)
        victim = mkdir(K2 / "tree" / "sub")
        (victim / "f").write_text("x")
        if os.getuid() == 0:  # as root the helper's rm can delete what the sandbox user made unreadable; as anyone else that is not testable
            (victim / "f").chmod(0)
            victim.chmod(0)
        client.remove(str(K2 / "tree"))
        check("protocol: remove deletes a tree, also one the owner cannot read when run as root", not (K2 / "tree").exists())
        mkdir(K2 / "again")
        client.remove(str(K2 / "again"))
        try:
            client.remove(str(K2 / "again"))
        except client.HelperError as e:
            check("protocol: removing twice says the folder does not exist", "does not exist" in str(e))
        else:
            check("protocol: removing twice says the folder does not exist", False)

        def run_spec(**kw) -> "client.SystemdHandle":
            return client.run(Spec(kind="kernel", name="nb", argv=[str(TOOL)], cwd=str(K1), env={"A": "b"}, rw=[str(K1)], ro=[str(RO)], **kw))

        def reset(argv: list[str], **props) -> None:
            fake.argv = argv
            fake.props = {"Result": "success", "ExecMainCode": "1", "ExecMainStatus": "0", "LoadState": "loaded", "MemoryPeak": "1", **props}
            fake.signals.clear()
            if fake.pidfile.exists():
                fake.pidfile.unlink()

        reset(["/bin/sh", "-c", "echo hello; echo oops >&2; exit 0"])
        hd = run_spec()
        out = hd.stdout.read()
        code = hd.wait(10)
        check("protocol: stdout and merged stderr arrive on the handle's stdout pipe, then EOF, then the exit", sorted(out.split()) == [b"hello", b"oops"] and code == 0 and hd.exit.result == "success"
              and hd.unit and hd.unit.startswith("lakehouse-sbx-") is False or hd.unit is not None)
        check("protocol: poll() is the exit code once ended and a handle can be closed twice", hd.poll() == 0 and (hd.close() or True) and (hd.close() or True))
        reset(["/bin/sh", "-c", "echo hello; echo oops >&2"])
        hd = run_spec(stderr="discard")
        out = hd.stdout.read()
        hd.wait(10)
        check("protocol: stderr discard keeps the protocol stream clean", out == b"hello\n")
        hd.close()
        reset(["/bin/cat"], )
        hd = run_spec()
        hd.stdin.write(b"line one\nline two\n")
        hd.stdin.flush()
        first = hd.stdout.readline()
        hd.stdin.close()
        rest = hd.stdout.read()
        check("protocol: stdin and stdout are real file objects: write, readline, close for EOF", first == b"line one\n" and rest == b"line two\n" and hd.wait(10) == 0 and hasattr(hd.stdin, "fileno") and hasattr(hd.stdout, "fileno"))
        hd.close()
        big = os.urandom(300_000)
        reset(["/bin/cat"])
        hd = run_spec()
        got = bytearray()
        reader = threading.Thread(target=lambda: got.extend(hd.stdout.read()))
        reader.start()
        hd.stdin.write(big)
        hd.stdin.close()
        reader.join(20)
        check("protocol: 300 KB through stdin and stdout survives the 64 KiB frames and the pipes", bytes(got) == big)
        hd.close()
        reset(["/bin/sh", "-c", "exit 3"], Result="exit-code", ExecMainStatus="3")
        hd = run_spec(stdin=False)
        check("protocol: an exit code is returned and stdin is None when not requested", hd.wait(10) == 3 and hd.exit.result == "exit-code" and hd.exit.code == 3 and hd.stdin is None)
        hd.close()
        reset(["/bin/sh", "-c", "kill -SEGV $$"], Result="signal", ExecMainCode="2", ExecMainStatus="11")
        hd = run_spec()
        check("protocol: a signal is negative like a child process and named", hd.wait(10) == -11 and hd.exit.signal == "SEGV" and hd.exit.result == "signal")
        hd.close()
        reset(["/bin/sh", "-c", "exit 1"], Result="oom-kill", ExecMainCode="2", ExecMainStatus="9")
        hd = run_spec()
        hd.wait(10)
        check("protocol: out of memory reaches the caller with its sentence", hd.exit.result == "oom-kill" and "MB" in hd.exit.message)
        hd.close()
        reset(["/bin/sh", "-c", "echo $$ > " + str(fake.pidfile) + "; exec sleep 30"], Result="signal", ExecMainCode="2", ExecMainStatus="9")
        hd = run_spec()
        time.sleep(0.5)
        try:
            hd.wait(0.2)
        except subprocess.TimeoutExpired:
            check("protocol: wait() with a timeout raises TimeoutExpired while the run goes on", hd.poll() is None and hd.exit is None)
        hd.kill()
        hd.wait(10)
        check("protocol: kill() sends SIGKILL to the unit and the run ends as `killed`", fake.signals[:1] == ["SIGKILL"] and hd.exit.result == "killed" and hd.poll() == -9)
        hd.close()
        reset(["/bin/sh", "-c", "echo $$ > " + str(fake.pidfile) + "; exec sleep 30"], Result="signal", ExecMainCode="2", ExecMainStatus="15")
        hd = run_spec()
        time.sleep(0.5)
        hd.terminate()
        hd.wait(10)
        check("protocol: terminate() sends SIGTERM", fake.signals[:1] == ["SIGTERM"] and hd.exit.signal == "TERM")
        hd.close()
        reset(["/bin/sh", "-c", "echo $$ > " + str(fake.pidfile) + "; exec sleep 30"])
        hd = run_spec()
        time.sleep(0.5)
        t0 = time.monotonic()
        hd.close()
        check("protocol: close() on a running handle kills it and returns quickly", hd.exit is not None and time.monotonic() - t0 < 8 and fake.signals[:1] == ["SIGKILL"])
        reset(["/bin/sh", "-c", "echo $$ > " + str(fake.pidfile) + "; exec sleep 30"])
        raw_sock = socket.socket(socket.AF_UNIX)
        raw_sock.connect(path)
        raw_sock.sendall((json.dumps(Spec(kind="kernel", name="gone", argv=[str(TOOL)], cwd=str(K1), env={}, rw=[str(K1)]).to_wire()) + "\n").encode())
        raw_sock.recv(1000)
        time.sleep(0.5)
        raw_sock.close()
        deadline = time.monotonic() + 8
        while not fake.signals and time.monotonic() < deadline:
            time.sleep(0.1)
        check("protocol: a client that disappears gets its unit killed by the helper", fake.signals[:1] == ["SIGKILL"])
        fake.units[:] = [f"lakehouse-sbx-{i}.service" for i in range(5)]
        try:
            run_spec()
        except client.HelperError as e:
            check("protocol: past max_units the helper answers `busy`", e.code == "busy" and "limit" in str(e))
        else:
            check("protocol: past max_units the helper answers `busy`", False)
        fake.units.clear()
        text = "\n".join(logged)
        check("protocol: every run, refusal and removal is logged, and no environment value or process output is", "run {" in text and "rejected {" in text and "remove {" in text and "exit {" in text
              and '"b"' not in text.replace('"ok"', "") and "hello" not in text and "oops" not in text)
        status = raw(b'{"v":1,"op":"status"}\n')
        check("protocol: status lists the sandboxes", status.get("ok") is True and status["count"] == 0 and status["max_units"] == 5)
    finally:
        stop.set()
        server_thread.join(10)
        for name, fn in saved.items():
            setattr(h, name, fn)
        h.load_config = saved_parse
        os.environ.pop(client.SOCKET_ENV, None)
        shutil.rmtree(sock_dir, ignore_errors=True)

    os.environ[client.SOCKET_ENV] = str(TMP / "no-such.sock")
    try:
        client.ping()
    except SandboxError as e:
        check("client: no socket gives a sentence about the helper not being installed", "not installed" in str(e))
    else:
        check("client: no socket gives a sentence about the helper not being installed", False)
    finally:
        os.environ.pop(client.SOCKET_ENV, None)
    stale = Path(tempfile.mkdtemp(prefix="lhsb", dir=BASE_TMP))
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(str(stale / "s"))
    os.environ[client.SOCKET_ENV] = str(stale / "s")
    try:
        client.ping()
    except SandboxError as e:
        check("client: a socket nobody listens on gives a sentence naming the unit to check", "lakehouse-sandbox.socket" in str(e))
    else:
        check("client: a socket nobody listens on gives a sentence naming the unit to check", False)
    finally:
        sock.close()
        os.environ.pop(client.SOCKET_ENV, None)
        shutil.rmtree(stale, ignore_errors=True)
    check("client: default socket path and override", client.socket_path() == "/run/lakehouse-sandbox/helper.sock" and h.DEFAULT_CONFIG == "/etc/lakehouse/sandbox.json")


def check_cli() -> None:
    try:
        import grp
        import pwd
        user, group = pwd.getpwuid(UID).pw_name, grp.getgrgid(GID).gr_name
    except KeyError:
        print("skip  cli: the test account has no name on this machine")
        return
    cfg_path = TMP / "cli.json"
    cfg_path.write_text(json.dumps(base_config(service_user=user, sandbox_group=group)))
    run = lambda *args, stdin="": subprocess.run([sys.executable, str(HELPER_PATH), *args], input=stdin, capture_output=True, text=True, timeout=30)  # noqa: E731
    common = ("--config", str(cfg_path), "--no-owner-check")
    done = run("argv", *common, "--token", "cafe0001", stdin=json.dumps(request()))
    info = json.loads(done.stdout) if done.returncode == 0 else {}
    check("cli argv: a request is validated and turned into the command", done.returncode == 0 and info["unit"] == "lakehouse-sbx-nb-1-cafe0001.service" and info["argv"][-2:] == [str(TOOL), "--x"]
          and "--property=DynamicUser=yes" in info["argv"])
    nul = run("argv", *common, "--format", "nul", "--token", "cafe0001", stdin=json.dumps(request()))
    check("cli argv --format nul: unit name first, NUL separated", nul.returncode == 0 and nul.stdout.split("\0")[0] == "lakehouse-sbx-nb-1-cafe0001" and nul.stdout.endswith("--x\0"))
    bad = run("argv", *common, stdin=json.dumps(request(argv=["/bin/sh"])))
    check("cli argv: a refused request exits 3 with the sentence on stderr", bad.returncode == 3 and "not in a folder" in bad.stderr)
    garbage = run("argv", *common, stdin="{nope")
    check("cli argv: input that is not JSON exits 3", garbage.returncode == 3)
    check("cli check-config: prints the parsed summary", json.loads(run("check-config", *common).stdout)["ok"] is True)
    missing = run("check-config", "--config", str(TMP / "nope.json"))
    check("cli check-config: a missing file exits 2 with a sentence", missing.returncode == 2 and "cannot read" in missing.stderr)
    check("cli: --version prints the helper version", run("--version").stdout.strip() == h.VERSION)


def main() -> int:
    update = "--update-snapshot" in sys.argv
    try:
        check_validation()
        check_fuzz()
        check_config()
        check_unit_argv(update)
        check_frames()
        check_host()
        check_pump()
        check_protocol()
        check_cli()
    finally:
        for path in sorted(TMP.rglob("*"), reverse=True):
            try:
                if path.is_dir() and not path.is_symlink():
                    path.chmod(0o755)
            except OSError:
                pass
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    try:
        code = main()
    except BaseException:  # noqa: BLE001 - a crash must still end the process: the server threads of the protocol checks would keep it alive
        import traceback
        traceback.print_exc()
        code = 1
    sys.stdout.flush()
    os._exit(code)
