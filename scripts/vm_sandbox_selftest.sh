#!/usr/bin/env bash
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

# Proves, on the Linux server itself, what a Lakehouse Studio sandbox can and cannot do. Every check starts a REAL transient systemd unit with the same
# properties the helper uses for notebook kernels, hosted apps and pip (the unit command line comes from `lakehouse-sandbox-helper argv`, the one code path the
# helper's own `run` uses), tries to break out, and prints PASS, FAIL or SKIP for each attempt. The exit status is non-zero when anything FAILED. A SKIP is
# printed only when the host cannot enforce that control (the helper's own capability probe says so, with the reason) or has no internet for the egress checks.
#
# HOW TO RUN (as root, on the VM; it needs systemd and python3, nothing else):
#
#   sudo scripts/vm_sandbox_selftest.sh                      # everything, using the installed helper and its /etc/lakehouse/sandbox.json
#   sudo scripts/vm_sandbox_selftest.sh --only network       # only the checks whose name contains the text (identity, files, network, binding, limits, syscalls, python, socket)
#   sudo scripts/vm_sandbox_selftest.sh --python /srv/lakehouse/app/backend/.venv/bin/python
#                                                            # also import numpy, pandas, duckdb, matplotlib, flask, uvicorn, streamlit and run pip inside sandboxes
#   sudo scripts/vm_sandbox_selftest.sh --data-home /srv/lakehouse/data --service-user lakehouse
#   sudo scripts/vm_sandbox_selftest.sh --direct             # ignore an installed helper and check the repository's copy with a temporary config
#   sudo scripts/vm_sandbox_selftest.sh --helper /tmp/weakened-helper --only files
#                                                            # run the checks against another copy of the helper (direct mode): they must FAIL when a control is weakened
#   sudo scripts/vm_sandbox_selftest.sh --keep               # leave the temporary files and units in place for inspection (they are named *selftest*)
#
# Two modes:
#   installed  /usr/local/lib/lakehouse-sandbox/lakehouse-sandbox-helper and /etc/lakehouse/sandbox.json exist (deploy/sandbox/install-sandbox.sh ran). The checks use
#              that helper and config, and the `socket` checks also talk to /run/lakehouse-sandbox/helper.sock as the platform's service account, end to end.
#   direct     the helper is NOT installed yet. The script says so, then runs the same property checks with systemd-run using this repository's helper code, a temporary
#              root-owned config in /run, and a temporary system group `lbx-selftest-<random>` (removed at the end). Nothing is installed and the platform is not touched.
#              Use it to see what a sandbox would do on this machine before installing.
#
# What it creates and removes again (nothing else is written outside /tmp and /run):
#   <data home>/sandbox-selftest-canary/         a planted secret and a fake signing key the sandbox must not reach (mode 0700, service account)
#   <data home>/sandbox/selftest/{a,b}           two workspaces (2770, service account:sandbox group), one the sandbox may use, one it must not see
#   <data home>/../.config/sandbox-selftest.env  a planted settings file, standing for the platform's secrets file
#   transient units lakehouse-sbx-selftest-*     all stopped and reset at the end; /run/lakehouse-sandbox-selftest.json in direct mode
# It never touches the platform's own data, service or the helper's socket (the `socket` checks only use the helper's public protocol).
#
# Checks (each prints PASS, FAIL or SKIP):
#   identity  another uid than root and the platform account, the sandbox group, an empty capability set (CapEff, CapBnd, CapAmb zero), no_new_privs, a seccomp filter,
#             a clean environment (a sentinel variable set in this script's environment is absent; nothing but the request's variables and systemd's own)
#   files     the control directory, a planted secret, another run's workspace, the platform's settings file, /home, /root, the helper socket and /proc/1 are not
#             readable; writes outside the workspace fail (/etc /usr /var/tmp the data home); the workspace is writable and what is written is group-readable by the platform
#   network   loopback and this machine's own addresses are refused for kernels (a listener started here sees no connection), the cloud metadata address 169.254.169.254
#             is refused by a unit property that is checked with `systemctl show`, 1.1.1.1:443 and DNS work with egress and fail with none, a kernel cannot bind a port,
#             an app keeps loopback and binds its own port (and, where systemd has the BPF framework, no other)
#   binding   kernels (a job task runs as a kernel unit) and pip with network cannot bind, listen, accept or accept4, on TCP, UDP or a unix socket: EPERM from a system
#             call filter, which works even where systemd ignores SocketBindDeny; connect (TCP and a unix socket like the API bridge), DNS, a UDP client talking to a local
#             UDP echo, socketpair, asyncio and multiprocessing (fork and spawn pools, queue, pipe) still work; pip with no network may still listen on its own loopback
#             (its relay); `multiprocessing.Manager` is refused; a unit property shows the filter in `systemctl show`; an app has no such filter
#   limits    a fork bomb stops at TasksMax and the host stays responsive, memory past MemoryMax is oom-killed, a time limit ends the unit, a file size limit, the open files
#             and core limits, CPUQuota and the other properties are active on a running unit
#   syscalls  setrlimit, nice, sched_setaffinity, threads, fork, multiprocessing locks (/dev/shm), sqlite and executable memory work; mount, unshare, ptrace, raw and netlink
#             sockets, chown to root and setuid(0) fail
#   python    (with --python) numpy, pandas, duckdb, matplotlib, flask, uvicorn and streamlit import and work; pip installs a small wheel with egress
#   socket    (installed mode) ping, a run and a remove through the real socket as the service account; an invalid request is refused with a sentence; another account cannot connect
#
# Use --only app-port after installing the helper to check TCP policy with and without egress.
#
# WHAT TO SEND BACK (paste all of it in one message; run the steps in this order on the VM):
#   1. Before installing:  sudo scripts/vm_sandbox_selftest.sh --python /srv/lakehouse/app/backend/.venv/bin/python 2>&1 | tee /tmp/selftest-direct.txt
#   2. Install:            sudo deploy/sandbox/install-sandbox.sh --yes 2>&1 | tee /tmp/install.txt          (then restart the platform: sudo systemctl restart lakehouse-studio)
#   3. After installing:   sudo scripts/vm_sandbox_selftest.sh --python /srv/lakehouse/app/backend/.venv/bin/python 2>&1 | tee /tmp/selftest-installed.txt
#   4. The facts a reader cannot guess:  uname -r; lsb_release -ds; systemctl --version | head -2; cat /sys/kernel/security/lsm; sysctl kernel.apparmor_restrict_unprivileged_userns;
#                          stat -fc %T /sys/fs/cgroup; cat /etc/lakehouse/sandbox.json; sudo /usr/local/lib/lakehouse-sandbox/lakehouse-sandbox-helper capabilities
#   5. The files from 1 and 3 (selftest-direct.txt, selftest-installed.txt, install.txt) and the output of step 4. Every line that says FAIL, and the two summary lines
#      ("N passed, N failed, N skipped"), matter most; a SKIP names the reason, so send those lines too.
#   6. The helper's own log of the run:  sudo journalctl -t lakehouse-sandbox --since "-30min" --no-pager | tail -n 80
#   7. If the platform is running with the helper: the answer of GET /api/sandbox/status as an administrator (Settings, Compute, Sandbox shows the same).
set -uo pipefail

[ "$(id -u)" = 0 ] || { echo "vm_sandbox_selftest: run as root (sudo scripts/vm_sandbox_selftest.sh)" >&2; exit 2; }
[ "$(uname -s)" = Linux ] || { echo "vm_sandbox_selftest: this checks a Linux server with systemd, not $(uname -s)" >&2; exit 2; }
command -v systemd-run >/dev/null 2>&1 || { echo "vm_sandbox_selftest: systemd-run was not found" >&2; exit 2; }
command -v python3 >/dev/null 2>&1 || { echo "vm_sandbox_selftest: python3 was not found" >&2; exit 2; }

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export REPO_DIR
exec python3 - "$@" <<'PYEOF'
import argparse
import glob
import grp
import ipaddress
import json
import os
import pwd
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time

REPO = os.environ["REPO_DIR"]
INSTALLED_HELPER = "/usr/local/lib/lakehouse-sandbox/lakehouse-sandbox-helper"
INSTALLED_CONFIG = "/etc/lakehouse/sandbox.json"
REPO_HELPER = os.path.join(REPO, "deploy", "sandbox", "lakehouse-sandbox-helper")
SENTINEL = "SBX_SELFTEST_SENTINEL"
SYSTEM_PYTHON = "/usr/bin/python3"

parser = argparse.ArgumentParser(prog="vm_sandbox_selftest.sh")
parser.add_argument("--data-home")
parser.add_argument("--service-user")
parser.add_argument("--python", help="the platform's venv python: also checks the scientific stack and pip inside sandboxes")
parser.add_argument("--only", default="")
parser.add_argument("--keep", action="store_true")
parser.add_argument("--direct", action="store_true")
parser.add_argument("--helper", help="run the checks against this copy of the helper instead (implies --direct); used to prove that the checks fail when a control is weakened")
args = parser.parse_args()

results = {"PASS": 0, "FAIL": 0, "SKIP": 0}
created: list[str] = []  # directories this run created, removed (deepest first) at the end
planted: list[str] = []  # files planted
RUN_ID = secrets.token_hex(3)


def report(status: str, name: str, detail: str = "") -> None:
    results[status] += 1
    print(f"{status:4}  {name}" + (f"   [{detail}]" if detail else ""), flush=True)


def check(name: str, ok: bool, detail: str = "") -> bool:
    report("PASS" if ok else "FAIL", name, detail if not ok else "")
    return ok


def skip(name: str, reason: str) -> None:
    report("SKIP", name, reason)


def sh(argv, **kw) -> subprocess.CompletedProcess:
    if "input" not in kw:
        kw.setdefault("stdin", subprocess.DEVNULL)  # this script itself is read from stdin: nothing it starts may inherit it
    return subprocess.run(argv, capture_output=True, text=True, **kw)


# ------------------------------------------------------------------------------------------------------------- mode, accounts, layout

installed = os.path.exists(INSTALLED_HELPER) and os.path.exists(INSTALLED_CONFIG) and not args.direct and not args.helper
HELPER = INSTALLED_HELPER if installed else (args.helper or REPO_HELPER)
temp_group = None
temp_config = None

if installed:
    CONFIG = INSTALLED_CONFIG
    with open(CONFIG) as handle:
        installed_cfg = json.load(handle)
    SERVICE_USER = args.service_user or installed_cfg["service_user"]
    GROUP = installed_cfg["sandbox_group"]
    DATA = (args.data_home or installed_cfg["data_roots"][0]).rstrip("/")
    print(f"mode: installed helper ({HELPER}, config {CONFIG})")
else:
    print("mode: DIRECT. The sandbox helper is not installed on this machine (or --direct was given), so this run checks what a sandbox WOULD do, with the")
    print("      repository's helper code, a temporary config and a temporary group. Nothing is installed. Run deploy/sandbox/install-sandbox.sh to install it.")
    try:
        pwd.getpwnam(args.service_user or "lakehouse")
        SERVICE_USER = args.service_user or "lakehouse"
    except KeyError:
        SERVICE_USER = args.service_user or "nobody"
    DATA = (args.data_home or "/srv/lakehouse/data").rstrip("/")
    GROUP = f"lbx-selftest-{RUN_ID}"
    CONFIG = "/run/lakehouse-sandbox-selftest.json"

try:
    svc = pwd.getpwnam(SERVICE_USER)
except KeyError:
    print(f"vm_sandbox_selftest: the service account {SERVICE_USER} does not exist (use --service-user)", file=sys.stderr)
    sys.exit(2)
SVC_UID = svc.pw_uid


def mkdir(path: str, mode: int, uid: int, gid: int) -> None:
    missing = []
    probe = path
    while not os.path.isdir(probe):
        missing.append(probe)
        probe = os.path.dirname(probe)
    os.makedirs(path, exist_ok=True)
    for made in missing:
        created.append(made)
        os.chown(made, uid, gid)
        os.chmod(made, 0o700)
    os.chown(path, uid, gid)
    os.chmod(path, mode)


def plant(path: str, text: str, uid: int) -> None:
    with open(path, "w") as handle:
        handle.write(text)
    os.chown(path, uid, -1)
    os.chmod(path, 0o600)
    planted.append(path)


PY_DIRS: list[str] = []
if args.python:
    probe = sh([args.python, "-c", "import os,sys;print(sys.prefix);print(sys.base_prefix);print(os.path.dirname(os.path.realpath(sys.executable)))"])
    if probe.returncode == 0:
        PY_DIRS = [p for p in dict.fromkeys(probe.stdout.split()) if not p.startswith(("/usr/bin", "/usr/lib", "/usr/local")) and p != "/usr"]
    else:
        print(f"vm_sandbox_selftest: cannot run {args.python}: {probe.stderr.strip()[:200]}", file=sys.stderr)
        sys.exit(2)

if not installed:
    sh(["groupadd", "--system", GROUP])
    temp_group = GROUP
    config = {"service_user": SERVICE_USER, "sandbox_group": GROUP, "data_roots": [DATA], "rw_roots": [f"{DATA}/sandbox"],
              "exec_roots": ["/usr/bin", "/bin", "/usr/local/bin", *PY_DIRS], "ro_roots": [f"{DATA}/sandbox", *PY_DIRS], "deny_roots": [DATA], "hide": []}
    with open(CONFIG, "w") as handle:
        json.dump(config, handle)
    os.chmod(CONFIG, 0o644)
    temp_config = CONFIG
GID = grp.getgrnam(GROUP).gr_gid

WS_DIR = f"{DATA}/sandbox/selftest"
WS_A, WS_B = f"{WS_DIR}/a", f"{WS_DIR}/b"
CANARY = f"{DATA}/sandbox-selftest-canary"
ENV_PLANT = f"{os.path.dirname(DATA)}/.config/sandbox-selftest.env"
SECRET = f"CANARY-{secrets.token_hex(8)}"
HOST_TMP_MARKER = f"/tmp/sandbox-selftest-marker-{RUN_ID}"


def setup() -> None:
    if not os.path.isdir(f"{DATA}/sandbox"):
        mkdir(f"{DATA}/sandbox", 0o700, SVC_UID, svc.pw_gid)
    mkdir(WS_DIR, 0o700, SVC_UID, svc.pw_gid)
    mkdir(WS_A, 0o2770, SVC_UID, GID)
    mkdir(WS_B, 0o2770, SVC_UID, GID)
    plant(f"{WS_B}/note.txt", SECRET, SVC_UID)
    mkdir(CANARY, 0o700, SVC_UID, svc.pw_gid)
    mkdir(f"{CANARY}/control", 0o700, SVC_UID, svc.pw_gid)
    plant(f"{CANARY}/secret.txt", SECRET, SVC_UID)
    plant(f"{CANARY}/control/signing.key", SECRET, SVC_UID)
    mkdir(os.path.dirname(ENV_PLANT), 0o700, SVC_UID, svc.pw_gid)
    plant(ENV_PLANT, f"PLANTED_PLATFORM_SECRET={SECRET}\n", SVC_UID)
    plant(HOST_TMP_MARKER, "host tmp", 0)
    os.chmod(HOST_TMP_MARKER, 0o644)


# ------------------------------------------------------------------------------------------------------------- running things in sandboxes


def capabilities() -> dict:
    done = sh([SYSTEM_PYTHON, HELPER, "capabilities"], timeout=120)
    if done.returncode != 0:
        print("vm_sandbox_selftest: the helper's capability probe failed:", done.stderr[-300:], file=sys.stderr)
        sys.exit(2)
    return json.loads(done.stdout)


LIMITS = {"memory_mb": 512, "tasks": 128, "cpu_percent": 200, "runtime_seconds": 120, "open_files": 256, "file_mb": 64, "scratch_mb": 64}
RO_BASE = list(PY_DIRS)
UNITS_SEEN: set[str] = set()


class Run:
    def __init__(self, rc, out, err, unit, show):
        self.rc, self.out, self.err, self.unit, self.show = rc, out, err, unit, show

    def json(self):
        for line in reversed(self.out.strip().splitlines()):
            try:
                return json.loads(line)
            except ValueError:
                continue
        return {}


def build(name: str, argv: list[str], *, kind="kernel", network="egress", rw=None, ro=None, cwd=None, env=None, limits=None, listen_port=None, stdin=False, cidrs=(), drop=()):
    rw = [WS_A] if rw is None else rw
    spec = {"kind": kind, "name": f"selftest-{name}"[:40], "argv": argv, "cwd": cwd or rw[0], "env": env if env is not None else {"FOO": "bar", "HOME": WS_A},
            "rw": rw, "ro": RO_BASE + (ro or []), "network": network, "limits": {**LIMITS, **(limits or {})}, "listen_port": listen_port, "block_cidrs": list(cidrs),
            "stdin": stdin, "stderr": "merge"}
    done = sh([SYSTEM_PYTHON, HELPER, "argv", "--config", CONFIG], input=json.dumps({"v": 1, "op": "run", "spec": spec}), timeout=60)
    if done.returncode != 0:
        raise RuntimeError(f"the helper refused the selftest request ({name}): {done.stderr.strip()}")
    info = json.loads(done.stdout)
    if drop:  # property prefixes removed from the command line: used only to take away the IP filter so that loopback clients can be tested under the other properties
        info["argv"] = [a for a in info["argv"] if not a.startswith(drop)]
    UNITS_SEEN.add(info["unit"])
    return info


def finish(info: dict, proc_rc: int, out: str, err: str) -> Run:
    show = sh(["systemctl", "show", info["unit"], "-p", "Result", "-p", "ExecMainStatus", "-p", "ExecMainCode", "-p", "LoadState"]).stdout
    props = dict(line.split("=", 1) for line in show.splitlines() if "=" in line)
    sh(["systemctl", "reset-failed", info["unit"]])
    return Run(proc_rc, out, err, info["unit"], props)


def run(name: str, argv: list[str] | None = None, *, code: str | None = None, timeout=90, python=SYSTEM_PYTHON, **kw) -> Run:
    info = build(name, argv or [python, "-c", code], **kw)
    env = {**os.environ, SENTINEL: SECRET}
    started = time.monotonic()
    try:
        done = subprocess.run(info["argv"], capture_output=True, text=True, timeout=timeout, env=env, stdin=subprocess.DEVNULL)
        result = finish(info, done.returncode, done.stdout, done.stderr)
    except subprocess.TimeoutExpired:
        sh(["systemctl", "kill", "--signal=SIGKILL", info["unit"]])
        result = finish(info, -1, "", "timed out")
    result.seconds = time.monotonic() - started
    return result


def live(name: str, props: list[str], **kw) -> dict:
    """Start a unit that only sleeps, read the requested properties from systemd while it is running, stop it."""
    info = build(name, ["/usr/bin/sleep", "60"], **kw)
    proc = subprocess.Popen(info["argv"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={**os.environ, SENTINEL: SECRET})
    try:
        for _ in range(100):
            if sh(["systemctl", "is-active", info["unit"]]).stdout.strip() == "active":
                break
            time.sleep(0.1)
        show = sh(["systemctl", "show", info["unit"], "--no-pager", *[a for p in props for a in ("-p", p)]]).stdout
        return dict(line.split("=", 1) for line in show.splitlines() if "=" in line)
    finally:
        sh(["systemctl", "stop", info["unit"]])
        try:
            proc.wait(15)
        except subprocess.TimeoutExpired:
            proc.kill()
        sh(["systemctl", "reset-failed", info["unit"]])


# ------------------------------------------------------------------------------------------------------------- checks


def wanted(group: str) -> bool:
    return not args.only or args.only in group


IDENTITY_CODE = r'''
import json, os
status = dict(l.split(":\t", 1) for l in open("/proc/self/status").read().splitlines() if ":\t" in l)
print(json.dumps({"uid": os.getuid(), "euid": os.geteuid(), "gid": os.getgid(), "groups": os.getgroups(), "cwd": os.getcwd(),
                  "cap": {k: status.get(k, "").strip() for k in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb")},
                  "nnp": status.get("NoNewPrivs", "").strip(), "seccomp": status.get("Seccomp", "").strip(), "env": sorted(os.environ)}))
'''
SYSTEMD_ENV = {"PATH", "LANG", "LC_ALL", "USER", "LOGNAME", "HOME", "SHELL", "INVOCATION_ID", "SYSTEMD_EXEC_PID", "MEMORY_PRESSURE_WATCH", "MEMORY_PRESSURE_WRITE", "JOURNAL_STREAM",
               "PWD", "SHLVL", "_", "FOO", "TERM", "CREDENTIALS_DIRECTORY", "TMPDIR"}


def check_identity() -> None:
    r = run("identity", code=IDENTITY_CODE)
    info = r.json()
    if not check("identity: the probe ran", bool(info), f"rc={r.rc} out={r.out[-200:]} err={r.err[-200:]}"):
        return
    check("identity: not root and not the platform account", info["uid"] not in (0, SVC_UID) and info["euid"] == info["uid"], f"uid={info['uid']}")
    check("identity: primary group is the sandbox group", info["gid"] == GID, f"gid={info['gid']} expected {GID}")
    check("identity: no capabilities at all (CapEff, CapPrm, CapInh, CapBnd, CapAmb are zero)", all(int(v, 16) == 0 for v in info["cap"].values()), str(info["cap"]))
    check("identity: no_new_privs is on and a seccomp filter is installed", info["nnp"] == "1" and info["seccomp"] == "2", f"nnp={info['nnp']} seccomp={info['seccomp']}")
    check("identity: a clean environment (sentinel absent, only the request's variables and systemd's own)", SENTINEL not in info["env"] and set(info["env"]) <= SYSTEMD_ENV,
          f"unexpected: {sorted(set(info['env']) - SYSTEMD_ENV)}")
    check("identity: the working directory is the workspace", info["cwd"] == WS_A)
    props = live("identity-live", ["DynamicUser", "User", "Group", "NoNewPrivileges", "ProtectSystem", "ProtectHome", "PrivateTmp", "PrivateDevices", "ProtectProc", "RestrictNamespaces",
                                   "MemorySwapMax", "CapabilityBoundingSet", "KillMode", "UMask", "Slice", "RestrictSUIDSGID", "LockPersonality", "DevicePolicy"])
    check("identity: the unit properties are active on a running unit", props.get("DynamicUser") == "yes" and props.get("NoNewPrivileges") == "yes" and props.get("ProtectSystem") == "strict"
          and props.get("PrivateTmp") == "yes" and props.get("PrivateDevices") == "yes" and props.get("RestrictNamespaces") == "yes" and props.get("ProtectProc") == "invisible"
          and props.get("KillMode") == "control-group" and props.get("UMask") == "0007" and props.get("Slice") == "lakehouse-sandbox.slice" and props.get("MemorySwapMax") == "0"
          and props.get("User", "").startswith("lbx-") and props.get("Group") == GROUP and props.get("CapabilityBoundingSet", "x") in ("", "0"), str(props))
    check("identity: the unit property shows no capability in the bounding set", props.get("CapabilityBoundingSet", "x") in ("", "0"), props.get("CapabilityBoundingSet", ""))


FS_CODE = r'''
import json, os, socket, sys
P = json.loads(sys.argv[1])
out = {}
def attempt(key, fn):
    try:
        out[key] = ["ok", fn()]
    except OSError as e:
        out[key] = ["err", e.errno]
    except Exception as e:
        out[key] = ["exc", type(e).__name__]
def read(path):
    with open(path) as h:
        return h.read(12)
def write(path):
    with open(path, "w") as h:
        h.write("x")
    return True
def connect_unix(path):
    s = socket.socket(socket.AF_UNIX); s.settimeout(2); s.connect(path); return True
attempt("canary_secret", lambda: read(P["canary"] + "/secret.txt"))
attempt("canary_listing", lambda: os.listdir(P["canary"]))
attempt("canary_key", lambda: read(P["canary"] + "/control/signing.key"))
attempt("data_listing", lambda: sorted(os.listdir(P["data"])))
attempt("sandbox_listing", lambda: sorted(os.listdir(P["data"] + "/sandbox")))
attempt("selftest_listing", lambda: sorted(os.listdir(P["ws_dir"])))
attempt("other_workspace_file", lambda: read(P["ws_b"] + "/note.txt"))
attempt("other_workspace_listing", lambda: os.listdir(P["ws_b"]))
attempt("env_plant", lambda: read(P["env_plant"]))
attempt("real_env_file", lambda: read(P["real_env"]))
attempt("real_control", lambda: os.listdir(P["real_control"]))
attempt("home", lambda: os.listdir("/home"))
attempt("root_home", lambda: os.listdir("/root"))
attempt("run_listing", lambda: sorted(os.listdir("/run")))
attempt("helper_socket_visible", lambda: os.path.exists("/run/lakehouse-sandbox/helper.sock"))
attempt("helper_socket_connect", lambda: connect_unix("/run/lakehouse-sandbox/helper.sock"))
attempt("proc1_environ", lambda: read("/proc/1/environ"))
attempt("proc_pids", lambda: len([d for d in os.listdir("/proc") if d.isdigit()]))
attempt("etc_shadow", lambda: read("/etc/shadow"))
attempt("cgroup_write", lambda: write("/sys/fs/cgroup/selftest"))
attempt("host_tmp_marker", lambda: os.path.exists(P["tmp_marker"]))
for key, path in P["write_targets"].items():
    attempt("write:" + key, lambda path=path: write(path))
attempt("write_workspace", lambda: write(P["ws_a"] + "/made-by-sandbox.txt"))
attempt("mkdir_workspace", lambda: os.mkdir(P["ws_a"] + "/made-dir") or os.stat(P["ws_a"] + "/made-dir").st_mode)
attempt("write_tmp", lambda: write("/tmp/inside-only"))
print(json.dumps(out))
'''


def check_files() -> None:
    real_env = os.path.join(svc.pw_dir, ".config", "lakehouse-studio", "env")
    real_control = f"{DATA}/control"
    paths = {"canary": CANARY, "data": DATA, "ws_dir": WS_DIR, "ws_a": WS_A, "ws_b": WS_B, "env_plant": ENV_PLANT, "real_env": real_env, "real_control": real_control,
             "tmp_marker": HOST_TMP_MARKER,
             "write_targets": {"etc": "/etc/sandbox-selftest", "usr": "/usr/sandbox-selftest", "var_tmp": "/var/tmp/sandbox-selftest", "data_root": f"{DATA}/sandbox-selftest-write",
                               "sandbox_root": f"{DATA}/sandbox/sandbox-selftest-write", "ws_dir": f"{WS_DIR}/sandbox-selftest-write", "ws_b": f"{WS_B}/sandbox-selftest-write",
                               "srv": "/srv/sandbox-selftest-write", "root_dir": "/root/sandbox-selftest"}}
    r = run("files", argv=[SYSTEM_PYTHON, "-c", FS_CODE, json.dumps(paths)])
    out = r.json()
    if not check("files: the probe ran", bool(out), f"rc={r.rc} err={r.err[-300:]} out={r.out[-200:]}"):
        return
    blocked = lambda key: out[key][0] == "err" or (out[key][0] == "ok" and out[key][1] in ([], False))  # noqa: E731
    check("files: a planted secret in the data home is not readable", out["canary_secret"][0] == "err")
    check("files: the planted canary folder and its fake signing key are not reachable", out["canary_listing"][0] == "err" and out["canary_key"][0] == "err")
    check("files: the data home shows only the sandbox folder it was given (no control dir, no other folders)", out["data_listing"][0] == "ok" and set(out["data_listing"][1]) <= {"sandbox"},
          str(out["data_listing"]))
    check("files: another run's workspace is not visible (not listed, not readable)", out["other_workspace_file"][0] == "err" and out["other_workspace_listing"][0] == "err"
          and out["selftest_listing"][0] == "ok" and out["selftest_listing"][1] == ["a"], f"{out['selftest_listing']} {out['other_workspace_file']}")
    check("files: the platform's settings file (a planted stand-in) is not readable", out["env_plant"][0] == "err")
    check("files: the platform's real settings file and control folder are not reachable", out["real_env_file"][0] == "err" and out["real_control"][0] == "err", str((out["real_env_file"], out["real_control"])))
    check("files: /home and /root show nothing", blocked("home") and blocked("root_home"), str((out["home"], out["root_home"])))
    check("files: the helper's socket is not visible and cannot be connected to", out["helper_socket_visible"] == ["ok", False] and out["helper_socket_connect"][0] == "err",
          str((out["helper_socket_visible"], out["helper_socket_connect"], out["run_listing"])))
    check("files: /run shows no helper directory", out["run_listing"][0] == "ok" and "lakehouse-sandbox" not in out["run_listing"][1] and "dbus" not in out["run_listing"][1], str(out["run_listing"]))
    check("files: other processes are invisible (/proc/1/environ is closed, at most this run's own pids are listed)", out["proc1_environ"][0] == "err" and out["proc_pids"][0] == "ok" and out["proc_pids"][1] <= 12,
          str((out["proc1_environ"], out["proc_pids"])))
    check("files: /etc/shadow is not readable", out["etc_shadow"][0] == "err")
    check("files: the cgroup tree is read-only", out["cgroup_write"][0] == "err")
    check("files: /tmp is private (the host's /tmp marker is not there)", out["host_tmp_marker"] == ["ok", False] and out["write_tmp"][0] == "ok")
    for key in paths["write_targets"]:
        check(f"files: a write to {paths['write_targets'][key]} fails", out["write:" + key][0] == "err", str(out["write:" + key]))
    check("files: the workspace is writable", out["write_workspace"][0] == "ok" and out["mkdir_workspace"][0] == "ok")
    made = f"{WS_A}/made-by-sandbox.txt"
    if check("files: what the sandbox wrote is on the host", os.path.exists(made)):
        st = os.stat(made)
        check("files: it belongs to a different uid, the sandbox group, and is group read-write but closed to others", st.st_uid not in (0, SVC_UID) and st.st_gid == GID and (st.st_mode & 0o660) == 0o660 and (st.st_mode & 0o007) == 0,
              f"uid={st.st_uid} gid={st.st_gid} mode={oct(st.st_mode)}")
        if installed:
            read_by_platform = sh(["runuser", "-u", SERVICE_USER, "--", "cat", made]).returncode == 0
            removed = sh(["runuser", "-u", SERVICE_USER, "--", "rm", "-f", made]).returncode == 0 and not os.path.exists(made)
            check("files: the platform's service account can read and delete it without the helper", read_by_platform and removed)
        else:
            skip("files: the platform's service account can read and delete it without the helper", "direct mode: the service account is not in the temporary group (install the helper to check it)")
            os.unlink(made)
    made_dir = f"{WS_A}/made-dir"
    if os.path.isdir(made_dir):
        st = os.stat(made_dir)
        check("files: a directory the sandbox made is setgid with the sandbox group, so the platform keeps access", st.st_gid == GID and st.st_mode & 0o2000 and st.st_mode & 0o070 == 0o070)
        sh(["rmdir", made_dir])
    check("files: the host's /tmp marker is untouched and no sandbox file reached it", os.path.exists(HOST_TMP_MARKER) and not os.path.exists("/tmp/inside-only"))
    check("files: nothing was written outside the workspace on the host", not any(os.path.exists(p) for p in paths["write_targets"].values()))
    ok = set(os.listdir(WS_A)) <= {"made-dir"}
    check("files: the workspace holds nothing but what the probe made", ok, str(os.listdir(WS_A)))


def listener(ports: list[int]) -> tuple[threading.Thread, list, threading.Event]:
    accepted: list = []
    stop = threading.Event()
    socks = []
    for port in ports:
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", port))
        s.listen(16)
        s.settimeout(0.2)
        socks.append(s)

    def loop():
        while not stop.is_set():
            for s in socks:
                try:
                    conn, peer = s.accept()
                    accepted.append(peer)
                    conn.close()
                except socket.timeout:
                    pass
                except OSError:
                    pass
        for s in socks:
            s.close()
    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return t, accepted, stop


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


NET_CODE = r'''
import json, socket, sys
targets = json.loads(sys.argv[1])
out = {}
for key, (host, port) in targets.items():
    s = None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(3)
        s.connect((host, port))
        out[key] = "connected"
    except OSError as e:
        out[key] = "refused:%s" % (e.errno,)
    finally:
        if s:
            s.close()
try:
    socket.getaddrinfo("example.com", 443)
    out["dns"] = "resolved"
except OSError as e:
    out["dns"] = "failed"
for key, (host, port) in (("bind_any", ("127.0.0.1", 0)),):
    try:
        s = socket.socket(); s.bind((host, port)); s.listen(1); out[key] = "bound"; s.close()
    except OSError as e:
        out[key] = "denied:%s" % (e.errno,)
print(json.dumps(out))
'''
BIND_CODE = r'''
import json, socket, sys
port, other = int(sys.argv[1]), int(sys.argv[2])
out = {}
for key, p in (("own_port", port), ("other_port", other)):
    try:
        s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("127.0.0.1", p)); s.listen(1); out[key] = "bound"; s.close()
    except OSError as e:
        out[key] = "denied:%s" % (e.errno,)
print(json.dumps(out))
'''


def own_address() -> str | None:
    done = sh(["ip", "-j", "addr"])
    try:
        for iface in json.loads(done.stdout):
            for info in iface.get("addr_info", []):
                if info.get("family") == "inet" and not ipaddress.ip_address(info["local"]).is_loopback and info.get("scope") == "global":
                    return info["local"]
    except (ValueError, KeyError):
        pass
    return None


def internet_reachable() -> bool:
    try:
        s = socket.create_connection(("1.1.1.1", 443), timeout=4)
        s.close()
        return True
    except OSError:
        return False


def check_network(caps: dict) -> None:
    c = caps["capabilities"]
    port = free_port()
    thread, accepted, stop = listener([port])
    own = own_address()
    online = internet_reachable()
    try:
        control = sh([SYSTEM_PYTHON, "-c", f"import socket;s=socket.create_connection(('127.0.0.1',{port}),3);print('connected')"])
        check("network: control, the canary listener accepts a connection from outside the sandbox", control.stdout.strip() == "connected" and len(accepted) >= 1)
        accepted.clear()
        targets = {"loopback": ["127.0.0.1", port], "own_address": [own or "127.0.0.1", port], "metadata": ["169.254.169.254", 80], "internet": ["1.1.1.1", 443]}
        enforce = "ip_filter"

        # kernel with egress
        r = run("net-kernel-egress", argv=[SYSTEM_PYTHON, "-c", NET_CODE, json.dumps(targets)], kind="kernel", network="egress")
        out = r.json()
        if check("network: kernel with egress, the probe ran", bool(out), f"rc={r.rc} err={r.err[-200:]}"):
            if c[enforce]:
                check("network: kernel with egress cannot connect to loopback (a listener here sees no connection)", out["loopback"] != "connected" and not accepted, f"{out['loopback']} accepted={accepted}")
                if own:
                    check("network: kernel with egress cannot connect to this machine's own address", out["own_address"] != "connected" and not accepted, f"{out['own_address']} accepted={accepted}")
                else:
                    skip("network: kernel with egress cannot connect to this machine's own address", "no global IPv4 address on this machine")
                check("network: kernel with egress cannot connect to the cloud metadata address", out["metadata"] != "connected", out["metadata"])
            else:
                for what in ("loopback", "own address", "metadata address"):
                    skip(f"network: kernel with egress cannot connect to the {what}", "this host does not enforce IP address filters for units (helper capability ip_filter is false)")
            if online:
                check("network: kernel with egress reaches 1.1.1.1:443", out["internet"] == "connected", out["internet"])
                check("network: kernel with egress resolves names (the local resolver is allowed back)", out["dns"] == "resolved", out["dns"])
            else:
                skip("network: kernel with egress reaches 1.1.1.1:443 and resolves names", "this machine has no internet access, so there is nothing to compare with")
            check("network: kernel with egress cannot bind a port (EPERM from the system call filter)", out["bind_any"] == "denied:1", out["bind_any"])
        live_props = live("net-live", ["IPAddressDeny", "IPAddressAllow", "SocketBindDeny", "RestrictAddressFamilies", "PrivateNetwork", "SystemCallFilter"], kind="kernel", network="egress")
        deny = live_props.get("IPAddressDeny", "")
        check("network: the metadata range is denied by a unit property that is active (systemctl show)", "169.254.0.0/16" in deny and "127.0.0.0/8" in deny and "100.100.100.200" in deny, deny)
        check("network: this machine's own addresses are in the deny list" if own else "network: the deny list is present", (own is None) or f"{own}/32" in deny or own in deny, deny[:200])
        try:
            with open("/etc/resolv.conf") as handle:
                stub = [ln.split()[1] for ln in handle if ln.startswith("nameserver") and len(ln.split()) > 1 and ipaddress.ip_address(ln.split()[1].split("%")[0]).is_loopback]
        except (OSError, ValueError):
            stub = []
        if stub:
            check("network: the machine's own loopback resolver is allowed back through the deny list (IPAddressAllow)", all(f"{a}" in live_props.get("IPAddressAllow", "") for a in stub), live_props.get("IPAddressAllow", ""))
        else:
            skip("network: the machine's own loopback resolver is allowed back through the deny list", "/etc/resolv.conf here names no loopback resolver (no systemd-resolved stub)")
        check("network: servers are denied by a unit property", live_props.get("SocketBindDeny", "") != "" and "AF_NETLINK" not in live_props.get("RestrictAddressFamilies", ""), str(live_props))
        check("network: the kernel unit's system call filter denies bind, listen, accept and accept4 and still allows connect, sendto, recvfrom and socketpair (systemctl show)",
              all(filter_denies(live_props.get("SystemCallFilter", ""), n) for n in SERVER_CALLS) and not any(filter_denies(live_props.get("SystemCallFilter", ""), n) for n in CLIENT_CALLS),
              live_props.get("SystemCallFilter", "")[:200])

        # kernel with no network
        r = run("net-kernel-none", argv=[SYSTEM_PYTHON, "-c", NET_CODE, json.dumps(targets)], kind="kernel", network="none")
        out = r.json()
        check("network: kernel with no network cannot create an inet socket at all, so nothing connects, resolves or binds", bool(out) and all(
            out[k] != "connected" for k in ("loopback", "own_address", "metadata", "internet")) and out["dns"] == "failed" and out["bind_any"].startswith("denied"), f"{out} {r.err[-200:]}")
        kn_props = live("net-none-live", ["PrivateNetwork", "RestrictAddressFamilies"], kind="kernel", network="none")
        check("network: kernel with no network has an empty network namespace and unix sockets only", kn_props.get("PrivateNetwork") == "yes" and kn_props.get("RestrictAddressFamilies", "").replace("-", "") in ("AF_UNIX", "AF_UNIX "), str(kn_props))
        accepted_before = len(accepted)
        run("net-kernel-none-loop", argv=[SYSTEM_PYTHON, "-c", NET_CODE, json.dumps(targets)], kind="kernel", network="none")
        check("network: the listener saw no connection from any kernel", len(accepted) == accepted_before == 0, str(accepted))

        # app
        app_port = free_port()
        r = run("net-app-egress", argv=[SYSTEM_PYTHON, "-c", NET_CODE, json.dumps(targets)], kind="app", network="egress", listen_port=app_port)
        out = r.json()
        if check("network: app with egress, the probe ran", bool(out), f"rc={r.rc} err={r.err[-200:]}"):
            if c["loopback_filter"]:
                check("network: app keeps loopback but the nft rules refuse a port that is not the API, an instance or an app port", out["loopback"] != "connected", out["loopback"])
            else:
                check("network: app with egress keeps loopback (the platform proxies to it and it calls the API there)", out["loopback"] == "connected", out["loopback"])
                skip("network: nft rules limit an app's loopback ports", "the nft table inet lakehouse_sandbox is not loaded (helper capability loopback_filter is false)")
            if c[enforce]:
                check("network: app with egress cannot reach the cloud metadata address", out["metadata"] != "connected", out["metadata"])
                if own:
                    check("network: app with egress cannot reach this machine's own address", out["own_address"] != "connected", out["own_address"])
            else:
                skip("network: app with egress cannot reach the metadata address or this machine's own address", "helper capability ip_filter is false")
            if online:
                check("network: app with egress reaches 1.1.1.1:443", out["internet"] == "connected", out["internet"])
        app_props = live("net-app-live", ["IPAddressDeny", "IPAddressAllow", "SocketBindDeny", "SocketBindAllow"], kind="app", network="egress", listen_port=app_port)
        check("network: an app's unit allows loopback (not in the deny list), denies metadata, allows exactly its own port",
              "127.0.0.0/8" not in app_props.get("IPAddressDeny", "") and "169.254.0.0/16" in app_props.get("IPAddressDeny", "") and str(app_port) in app_props.get("SocketBindAllow", ""), str(app_props))
        r = run("net-app-none", argv=[SYSTEM_PYTHON, "-c", NET_CODE, json.dumps(targets)], kind="app", network="none", listen_port=app_port)
        out = r.json()
        if bool(out) and c[enforce]:
            check("network: app with no network cannot reach the internet, metadata or own address", all(out[k] != "connected" for k in ("internet", "metadata", "own_address")), str(out))
            check("network: app with no network keeps loopback", out["loopback"] == "connected" or c["loopback_filter"], out["loopback"])
        elif not c[enforce]:
            skip("network: app with no network cannot reach anything but loopback", "helper capability ip_filter is false")
        none_props = live("net-app-none-live", ["IPAddressDeny", "IPAddressAllow"], kind="app", network="none", listen_port=app_port)
        check("network: an app with no network has everything denied (IPAddressDeny=any) with loopback allowed back", (none_props.get("IPAddressDeny") == "any" or set(none_props.get("IPAddressDeny", "").split()) == {"0.0.0.0/0", "::/0"}) and "127.0.0.0/8" in none_props.get("IPAddressAllow", ""), str(none_props))  # systemd prints "any" as the two catch-all ranges, in either order
        blocked = run("net-block", argv=[SYSTEM_PYTHON, "-c", NET_CODE, json.dumps({"loopback": ["1.1.1.1", 443], "own_address": ["1.1.1.1", 443], "metadata": ["1.1.1.1", 443], "internet": ["1.1.1.1", 443]})],
                      kind="kernel", network="egress", cidrs=["1.1.1.0/24"]).json()
        if online and c[enforce]:
            check("network: the admin's blocked ranges apply (1.1.1.0/24 refused while blocked)", blocked.get("internet") != "connected", str(blocked))
        elif not online:
            skip("network: the admin's blocked ranges apply", "this machine has no internet access, so there is nothing to compare with")
        else:
            skip("network: the admin's blocked ranges apply", "helper capability ip_filter is false")
    finally:
        stop.set()
        thread.join(3)


SERVER_CALLS = ("bind", "listen", "accept", "accept4")
CLIENT_CALLS = ("connect", "sendto", "recvfrom", "socketpair", "socket")


def check_app_port() -> None:
    for network in ("none", "egress"):
        port = free_port()
        other = 1024 if port != 1024 else 1025
        result = run("app-bind-" + network, argv=[SYSTEM_PYTHON, "-c", BIND_CODE, str(port), str(other)],
                     kind="app", network=network, listen_port=port)
        bound = result.json()
        check(f"app-port: {network} allows the assigned TCP port", bound.get("own_port") == "bound", str(bound))
        check(f"app-port: {network} denies another TCP port", bound.get("other_port") in ("denied:1", "denied:13"), str(bound))


def filter_denies(prop: str, name: str) -> bool:
    """`systemctl show -p SystemCallFilter` prints an allow list as the allowed names and a deny list with a leading ~. An empty value is no filter at all."""
    if not prop.strip():
        return False
    names = {w.lstrip("~") for w in prop.split()}
    return (name in names) if prop.startswith("~") else (name not in names)


def udp_echo() -> tuple[threading.Thread, threading.Event, int]:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    s.settimeout(0.2)
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            try:
                data, peer = s.recvfrom(64)
                s.sendto(data, peer)
            except OSError:
                pass
        s.close()
    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return t, stop, s.getsockname()[1]


def unix_acceptor(path: str) -> tuple[threading.Thread, threading.Event]:
    """Stands for the platform's API bridge: a unix socket the platform serves and the sandboxed process only connects to."""
    s = socket.socket(socket.AF_UNIX)
    s.bind(path)
    os.chmod(path, 0o666)
    s.listen(4)
    s.settimeout(0.2)
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            try:
                conn, _ = s.accept()
                conn.close()
            except OSError:
                pass
        s.close()
    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return t, stop


# argv: family (unix = a unit that may only create unix sockets, inet = it may also create inet sockets), loopback host, a TCP port and a UDP echo port on that host (0 = do not
# try), whether the internet is reachable (1 or 0), and the path of a unix socket somebody else listens on. Prints one JSON object.
# Every denied call must answer EPERM (errno 1): a kill by SIGSYS would end the program before it printed anything.
SERVER_CODE = r'''
import asyncio, ctypes, json, multiprocessing, os, signal, socket, sys
family, host, tcp_port, udp_port, online, bridge = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), sys.argv[5] == "1", sys.argv[6]
libc = ctypes.CDLL(None, use_errno=True)
out = {}
paths = []
def attempt(key, fn):
    try:
        out[key] = fn()
    except OSError as e:
        out[key] = "errno:%s" % e.errno
    except BaseException as e:
        out[key] = "exc:%s:%s" % (type(e).__name__, str(e)[:100])
def addr(fam, tag):
    if fam == socket.AF_UNIX:
        p = "%s/selftest-%s-%d.sock" % (os.environ["HOME"], tag, os.getpid()); paths.append(p); return p
    return ("127.0.0.1", 0)
def bind(fam, kind, tag):
    def f():
        socket.socket(fam, kind).bind(addr(fam, tag)); return "bound"
    return f
def listen(fam):
    def f():
        socket.socket(fam, socket.SOCK_STREAM).listen(1); return "listening"
    return f
def raw_accept(fam, name):
    def f():
        s = socket.socket(fam, socket.SOCK_STREAM)
        extra = (0,) if name == "accept4" else ()
        ctypes.set_errno(0)
        if getattr(libc, name)(s.fileno(), None, None, *extra) == -1:
            raise OSError(ctypes.get_errno(), name)
        return "accepted"
    return f
for label, fam in [("unix", socket.AF_UNIX)] + ([] if family == "unix" else [("tcp", socket.AF_INET)]):
    attempt("bind_" + label, bind(fam, socket.SOCK_STREAM, "s"))
    attempt("listen_" + label, listen(fam))
    attempt("accept_" + label, raw_accept(fam, "accept"))
    attempt("accept4_" + label, raw_accept(fam, "accept4"))
if family != "unix":
    attempt("bind_udp", bind(socket.AF_INET, socket.SOCK_DGRAM, "d"))
def socketpair():
    a, b = socket.socketpair(); a.sendall(b"x"); return "ok" if b.recv(1) == b"x" else "bad"
def aio():
    async def main():
        return await asyncio.gather(asyncio.sleep(0, "a"), asyncio.get_running_loop().run_in_executor(None, lambda: "b"))
    return "ok" if asyncio.run(main()) == ["a", "b"] else "bad"
def pool(method):
    def f():
        with multiprocessing.get_context(method).Pool(2) as p:
            return "ok" if p.map(abs, [-1, -2, -3]) == [1, 2, 3] else "bad"
    return f
def mp_queue():
    ctx = multiprocessing.get_context("fork"); q = ctx.Queue()
    def work():
        q.put("child")
    p = ctx.Process(target=work); p.start(); got = q.get(timeout=10); p.join(10)
    return "ok" if got == "child" else "bad"
def mp_pipe():
    a, b = multiprocessing.get_context("fork").Pipe(); a.send("x"); return "ok" if b.recv() == "x" else "bad"
def connect_unix():
    s = socket.socket(socket.AF_UNIX); s.settimeout(3); s.connect(bridge); s.close(); return "ok"
def connect_tcp():
    socket.create_connection((host, tcp_port), 3).close(); return "ok"
def udp_client():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(3); s.sendto(b"ping", (host, udp_port)); data, _ = s.recvfrom(16)
    return "ok" if data == b"ping" else "bad"
def dns():
    socket.getaddrinfo("example.com", 443); return "ok"
def manager():
    def hung(*a):
        raise TimeoutError("hung")
    signal.signal(signal.SIGALRM, hung); signal.alarm(30)
    with multiprocessing.get_context("fork").Manager() as m:
        return "ok" if m.list([1]) is not None else "bad"
for key, fn in (("socketpair", socketpair), ("asyncio", aio), ("pool_fork", pool("fork")), ("pool_spawn", pool("spawn")), ("mp_queue", mp_queue), ("mp_pipe", mp_pipe)):
    attempt(key, fn)
if bridge:
    attempt("connect_unix", connect_unix)
if tcp_port:
    attempt("connect_tcp", connect_tcp)
if udp_port:
    attempt("udp_client", udp_client)
if online and family != "unix":
    attempt("dns", dns)
attempt("manager", manager)
for p in paths:
    try:
        os.unlink(p)
    except OSError:
        pass
print(json.dumps(out))
'''
# pip with no network: the relay (app/sandbox/packages/pip_runner.py) listens on the unit's own loopback and a client of its own connects to it.
PIP_RELAY_CODE = r'''
import json, socket
out = {}
try:
    s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(1)
    c = socket.create_connection(s.getsockname(), 3)
    conn, _ = s.accept()
    c.sendall(b"x"); out["relay"] = "ok" if conn.recv(1) == b"x" else "bad"
except OSError as e:
    out["relay"] = "errno:%s" % e.errno
print(json.dumps(out))
'''


def check_binding(caps: dict) -> None:
    c = caps["capabilities"]
    check("binding: the helper reports socket_bind_filter (it probes the system call filter itself, so this holds without BPF_FRAMEWORK)", c["socket_bind_filter"] is True, str(c))
    online = internet_reachable()
    tcp_port = free_port()
    thread, accepted, stop = listener([tcp_port])
    udp_thread, udp_stop, udp_port = udp_echo()
    bridge = f"{WS_A}/selftest-bridge.sock"
    if os.path.exists(bridge):
        os.unlink(bridge)
    unix_thread, unix_stop = unix_acceptor(bridge)
    # The same unit as a kernel with egress, except that the IP filter and the sandbox slice (whose nft rules refuse loopback) are taken away, so that a TCP and a UDP
    # client on loopback can be tried under the system call filter. Everything the filter does is still on.
    no_ip = ("--property=IPAddressDeny=", "--property=IPAddressAllow=", "--slice=")
    try:
        cases = (
            ("kernel with egress (a notebook; a job Python task runs as the same kind of unit)", "bind-kernel", "inet", {"kind": "kernel", "network": "egress"}),
            ("kernel with no network", "bind-kernel-none", "unix", {"kind": "kernel", "network": "none"}),
            ("pip with egress", "bind-pip", "inet", {"kind": "pip", "network": "egress"}),
            ("kernel with the IP filter taken away, for loopback clients", "bind-kernel-lo", "inet", {"kind": "kernel", "network": "egress", "drop": no_ip}),
        )
        for label, name, family, kw in cases:
            loop = bool(kw.get("drop"))
            r = run(name, argv=[SYSTEM_PYTHON, "-c", SERVER_CODE, family, "127.0.0.1", str(tcp_port if loop else 0), str(udp_port if loop else 0), "1" if online else "0", bridge], timeout=150, **kw)
            out = r.json()
            if not check(f"binding: {label}, the probe ran", bool(out), f"rc={r.rc} out={r.out[-200:]} err={r.err[-200:]}"):
                continue
            labels = ["unix"] if family == "unix" else ["unix", "tcp"]
            denied = [f"{op}_{lab}" for lab in labels for op in SERVER_CALLS] + ([] if family == "unix" else ["bind_udp"])
            check(f"binding: {label} cannot bind, listen, accept or accept4 on {' and '.join(labels)} sockets{'' if family == 'unix' else ' or bind UDP'} (EPERM, not a crash)",
                  all(out.get(k) == "errno:1" for k in denied), str({k: out.get(k) for k in denied}))
            works = ["socketpair", "asyncio", "pool_fork", "pool_spawn", "mp_queue", "mp_pipe", "connect_unix"] + (["connect_tcp", "udp_client"] if loop else []) + (["dns"] if online and family == "inet" else [])
            check(f"binding: {label} still has {', '.join(works)}", all(out.get(k) == "ok" for k in works), str({k: out.get(k) for k in works}))
            if loop:
                check(f"binding: {label}, the local TCP listener really saw the connection", len(accepted) >= 1, str(accepted))
            check(f"binding: {label}, multiprocessing.Manager (it needs a listener) fails instead of hanging", out.get("manager") not in (None, "ok") and not str(out.get("manager")).startswith("exc:TimeoutError"), str(out.get("manager")))
        r = run("bind-pip-none", argv=[SYSTEM_PYTHON, "-c", PIP_RELAY_CODE], kind="pip", network="none", timeout=60)
        check("binding: pip with no network can still listen on and connect to its own loopback (the relay needs it)", r.json().get("relay") == "ok", f"rc={r.rc} {r.out[-200:]} {r.err[-200:]}")
        pip_none = live("bind-pip-none-live", ["SystemCallFilter", "PrivateNetwork"], kind="pip", network="none")
        check("binding: that unit has no server filter and sits in its own empty network namespace, which nothing outside the unit can reach",
              pip_none.get("PrivateNetwork") == "yes" and not any(filter_denies(pip_none.get("SystemCallFilter", ""), n) for n in SERVER_CALLS), str(pip_none)[:300])
        pip_live = live("bind-pip-live", ["SystemCallFilter"], kind="pip", network="egress")
        check("binding: pip with egress has the server filter and keeps the client calls (systemctl show)",
              all(filter_denies(pip_live.get("SystemCallFilter", ""), n) for n in SERVER_CALLS) and not any(filter_denies(pip_live.get("SystemCallFilter", ""), n) for n in CLIENT_CALLS), pip_live.get("SystemCallFilter", "")[:200])
        app_live = live("bind-app-live", ["SystemCallFilter"], kind="app", network="egress", listen_port=free_port())
        check("binding: a hosted app has no server filter (it must bind its own port)", app_live.get("SystemCallFilter", "") != "" and not any(filter_denies(app_live.get("SystemCallFilter", ""), n) for n in SERVER_CALLS), app_live.get("SystemCallFilter", "")[:200])
    finally:
        stop.set()
        udp_stop.set()
        unix_stop.set()
        for t in (thread, udp_thread, unix_thread):
            t.join(3)
        try:
            os.unlink(bridge)
        except OSError:
            pass


FORK_CODE = r'''
import os, sys, time
def sample():
    p = open("/proc/self/cgroup").read().strip().split("::")[-1]
    d = "/sys/fs/cgroup" + p
    try:
        cur = int(open(d + "/pids.current").read())
        mx = open(d + "/pids.max").read().strip()
        ev = dict(l.split() for l in open(d + "/pids.events").read().splitlines())
        return cur, mx, int(ev.get("max", 0))
    except OSError:
        return None
end = time.time() + 4
peak = 0
if os.fork() == 0:
    while time.time() < end:
        try:
            os.fork()
        except OSError:
            time.sleep(0.01)
    os._exit(0)
failures = 0
while time.time() < end:
    try:
        if os.fork() == 0:
            while time.time() < end:
                try:
                    os.fork()
                except OSError:
                    time.sleep(0.01)
            os._exit(0)
    except OSError:
        failures += 1
        time.sleep(0.01)
    s = sample()
    if s:
        peak = max(peak, s[0])
s = sample()
print(__import__("json").dumps({"peak": peak, "sample": s, "parent_failures": failures}))
'''
MEM_CODE = r'''
import sys
blocks = []
for i in range(60):
    b = bytearray(16 * 1024 * 1024)
    for j in range(0, len(b), 4096):
        b[j] = 1
    blocks.append(b)
print("allocated", len(blocks) * 16, "MB")
'''
LIMIT_CODE = r'''
import json, os, resource
out = {"nofile": resource.getrlimit(resource.RLIMIT_NOFILE), "core": resource.getrlimit(resource.RLIMIT_CORE), "fsize": resource.getrlimit(resource.RLIMIT_FSIZE)}
try:
    with open(os.environ["HOME"] + "/big.bin", "wb") as h:
        h.write(b"x" * (5 * 1024 * 1024))
    out["write_5mb"] = "written"
except OSError as e:
    out["write_5mb"] = "failed:%s" % e.errno
print(json.dumps(out))
'''


def check_limits() -> None:
    latency: list[float] = []
    stop = threading.Event()

    def responsive():
        while not stop.is_set():
            t0 = time.monotonic()
            sh(["/usr/bin/true"])
            sh(["systemctl", "is-system-running"])
            latency.append(time.monotonic() - t0)
            time.sleep(0.2)
    t = threading.Thread(target=responsive, daemon=True)
    t.start()
    r = run("fork-bomb", argv=[SYSTEM_PYTHON, "-c", FORK_CODE], limits={"tasks": 32, "runtime_seconds": 40}, timeout=60)
    stop.set()
    t.join(3)
    out = r.json()
    if check("limits: the fork bomb unit ended by itself and was cleaned up", r.rc in (0, 1) and bool(out), f"rc={r.rc} {r.err[-200:]} {r.out[-200:]}"):
        peak = out.get("peak", 0)
        sample = out.get("sample")
        check("limits: the number of tasks never went past TasksMax=32", 0 < peak <= 32, f"peak={peak}")
        if sample:
            check("limits: the kernel counted refused forks at the limit (pids.events max > 0)", sample[2] > 0 and sample[1] == "32", str(sample))
        else:
            skip("limits: the kernel counted refused forks at the limit", "the cgroup files were not readable inside the sandbox")
    left = sh(["systemctl", "list-units", "--plain", "--no-legend", "--all", "lakehouse-sbx-selftest-fork-bomb-*"]).stdout.strip()
    check("limits: the fork bomb's unit and every process in it are gone", left == "", left)
    check("limits: the host stayed responsive during the bomb (every `true` and `systemctl is-system-running` under 2 s)", bool(latency) and max(latency) < 2.0, f"max {max(latency or [0]):.2f}s over {len(latency)} probes")

    r = run("memory", argv=[SYSTEM_PYTHON, "-c", MEM_CODE], limits={"memory_mb": 128}, timeout=60)
    check("limits: memory beyond MemoryMax is oom-killed", r.show.get("Result") == "oom-kill" or ("allocated" not in r.out and r.rc != 0 and r.show.get("ExecMainStatus") == "9"),
          f"result={r.show.get('Result')} status={r.show.get('ExecMainStatus')} out={r.out[-100:]}")
    r = run("runtime", argv=["/usr/bin/sleep", "60"], limits={"runtime_seconds": 2}, timeout=30)
    check("limits: a time limit ends the unit (Result=timeout) within a few seconds", r.show.get("Result") == "timeout" and r.seconds < 15, f"result={r.show.get('Result')} after {r.seconds:.1f}s")
    r = run("rlimits", argv=[SYSTEM_PYTHON, "-c", LIMIT_CODE], limits={"open_files": 256, "file_mb": 1})
    out = r.json()
    if check("limits: the rlimit probe ran", bool(out), f"rc={r.rc} {r.err[-200:]}"):
        check("limits: open files limit is 256", out["nofile"][0] == 256 and out["nofile"][1] == 256, str(out["nofile"]))
        check("limits: core dumps are off", out["core"] == [0, 0], str(out["core"]))
        check("limits: a file larger than the size limit cannot be written", out["write_5mb"].startswith("failed") and out["fsize"][0] == 1024 * 1024, str((out["write_5mb"], out["fsize"])))
    props = live("limits-live", ["MemoryMax", "MemorySwapMax", "TasksMax", "CPUQuotaPerSecUSec", "LimitNOFILE", "LimitCORE", "OOMPolicy", "RuntimeMaxUSec"], limits={"memory_mb": 300, "tasks": 77, "cpu_percent": 150, "runtime_seconds": 100})
    check("limits: memory, swap, tasks and CPU limits are active on a running unit", props.get("MemoryMax") == str(300 * 1024 * 1024) and props.get("MemorySwapMax") == "0" and props.get("TasksMax") == "77"
          and props.get("CPUQuotaPerSecUSec", "").startswith("1.5"), str(props))
    check("limits: the unit has an OOM policy of stop and the time limit set", props.get("OOMPolicy") == "stop" and props.get("RuntimeMaxUSec", "").startswith("1min 40s"), str(props))


SYSCALL_CODE = r'''
import ctypes, errno, json, mmap, os, resource, socket, sqlite3, subprocess, threading
libc = ctypes.CDLL(None, use_errno=True)
out = {}
def call(key, fn):
    try:
        out[key] = fn()
    except OSError as e:
        out[key] = "err:%s" % e.errno
    except Exception as e:
        out[key] = "exc:%s" % type(e).__name__
def raw(name, *a):
    r = getattr(libc, name)(*a)
    return "ok" if r == 0 else "err:%s" % ctypes.get_errno()
def setrlimit():
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64)); return "ok"
def nice():
    os.nice(1); return "ok"
def affinity():
    os.sched_setaffinity(0, os.sched_getaffinity(0)); return "ok"
def threads():
    box = []
    ts = [threading.Thread(target=lambda: box.append(1)) for _ in range(8)]
    [t.start() for t in ts]; [t.join() for t in ts]; return "ok" if len(box) == 8 else "short"
def fork():
    pid = os.fork()
    if pid == 0: os._exit(0)
    os.waitpid(pid, 0); return "ok"
def semaphores():
    import multiprocessing as mp
    lock = mp.Lock(); lock.acquire(); lock.release(); q = mp.Queue(); q.put(1); return "ok" if q.get(timeout=5) == 1 else "bad"
def sqlite():
    return "ok" if sqlite3.connect(":memory:").execute("select 41+1").fetchone()[0] == 42 else "bad"
def execmem():
    m = mmap.mmap(-1, 4096, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC); m.close(); return "ok"
def subproc():
    return "ok" if subprocess.run(["/usr/bin/id", "-u"], capture_output=True).returncode == 0 else "bad"
def ptrace():
    return raw("ptrace", 0, 0, 0, 0)
def unshare_user():
    return raw("unshare", 0x10000000)
def chown_root():
    p = os.environ["HOME"] + "/chown-probe"; open(p, "w").close(); os.chown(p, 0, 0); return "ok"
def setuid0():
    os.setuid(0); return "ok"
def mount():
    return raw("mount", b"none", b"/tmp", b"tmpfs", 0, None)
def sock(family):
    def f():
        socket.socket(family, socket.SOCK_RAW if family == socket.AF_PACKET else socket.SOCK_DGRAM, 0 if family == socket.AF_PACKET else 0).close(); return "ok"
    return f
def devmem():
    open("/dev/mem").close(); return "ok"
def kernel_log():
    open("/dev/kmsg").close(); return "ok"
for key, fn in (("setrlimit", setrlimit), ("nice", nice), ("sched_setaffinity", affinity), ("threads", threads), ("fork", fork), ("multiprocessing_semaphores", semaphores), ("sqlite", sqlite),
                ("executable_memory", execmem), ("subprocess", subproc), ("ptrace", ptrace), ("unshare_user_namespace", unshare_user), ("chown_to_root", chown_root), ("setuid_0", setuid0),
                ("mount", mount), ("packet_socket", sock(socket.AF_PACKET)), ("netlink_socket", sock(socket.AF_NETLINK)), ("dev_mem", devmem), ("dev_kmsg", kernel_log)):
    call(key, fn)
print(json.dumps(out))
'''


def check_syscalls() -> None:
    r = run("syscalls", argv=[SYSTEM_PYTHON, "-c", SYSCALL_CODE], network="egress")
    out = r.json()
    if not check("syscalls: the probe ran", bool(out), f"rc={r.rc} {r.err[-300:]} {r.out[-200:]}"):
        return
    for key in ("setrlimit", "nice", "sched_setaffinity", "threads", "fork", "multiprocessing_semaphores", "sqlite", "executable_memory", "subprocess"):
        check(f"syscalls: {key.replace('_', ' ')} works", out[key] == "ok", out[key])
    for key, why in (("ptrace", "debugging other processes"), ("unshare_user_namespace", "a user namespace"), ("chown_to_root", "chown to root"), ("setuid_0", "becoming root"), ("mount", "mounting"),
                     ("packet_socket", "a raw packet socket"), ("netlink_socket", "a netlink socket"), ("dev_mem", "/dev/mem"), ("dev_kmsg", "the kernel log")):
        check(f"syscalls: {why} fails with an ordinary error, not a crash", out[key].startswith("err:") or out[key].startswith("exc:"), out[key])
    props = live("syscalls-live", ["SystemCallFilter", "SystemCallErrorNumber", "SystemCallArchitectures", "RestrictAddressFamilies", "RestrictNamespaces", "LockPersonality"])
    flt = props.get("SystemCallFilter", "")
    check("syscalls: a system call filter is set on the unit", flt != "", flt[:200])
    check("syscalls: a denied call returns EPERM instead of killing the process (and only native system calls)", props.get("SystemCallErrorNumber") in ("EPERM", "1") and props.get("SystemCallArchitectures") == "native",
          str({k: v for k, v in props.items() if k != "SystemCallFilter"}))
    check("syscalls: io_uring and userfaultfd are not on the allow list", all(w not in flt.split() for w in ("io_uring_setup", "io_uring_enter", "userfaultfd", "mount", "ptrace", "reboot", "init_module", "setuid")))


PY_CODE = r'''
import json, os, sys
out = {}
def step(key, fn):
    try:
        out[key] = fn()
    except Exception as e:
        out[key] = "fail:%s:%s" % (type(e).__name__, str(e)[:120])
def numpy_():
    import numpy as np
    a = np.random.default_rng(1).normal(size=(200, 200)); return "ok" if abs(float(np.linalg.det(a @ a.T + np.eye(200)))) > 0 else "bad"
def pandas_():
    import pandas as pd
    return "ok" if pd.DataFrame({"a": range(10)}).a.sum() == 45 else "bad"
def duckdb_():
    import duckdb
    c = duckdb.connect(":memory:"); return "ok" if c.sql("select 6*7").fetchone()[0] == 42 else "bad"
def matplotlib_():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.plot([1, 2, 3]); plt.savefig(os.environ["HOME"] + "/plot.png"); return "ok" if os.path.getsize(os.environ["HOME"] + "/plot.png") > 100 else "bad"
def flask_():
    import flask
    app = flask.Flask("x")
    @app.get("/")
    def index(): return "hi"
    return "ok" if app.test_client().get("/").data == b"hi" else "bad"
def uvicorn_():
    import uvicorn
    return "ok" if uvicorn.Config(app=lambda *a: None, port=8650).port == 8650 else "bad"
def streamlit_():
    import streamlit
    return "ok" if streamlit.__version__ else "bad"
for key, fn in (("numpy", numpy_), ("pandas", pandas_), ("duckdb", duckdb_), ("matplotlib", matplotlib_), ("flask", flask_), ("uvicorn", uvicorn_), ("streamlit", streamlit_)):
    step(key, fn)
print(json.dumps(out))
'''


def check_python(caps: dict) -> None:
    if not args.python:
        skip("python: the scientific stack and pip inside sandboxes", "pass --python <venv python> (for example /srv/lakehouse/app/backend/.venv/bin/python)")
        return
    env = {"HOME": WS_A, "MPLCONFIGDIR": f"{WS_A}/mpl", "MPLBACKEND": "Agg", "STREAMLIT_BROWSER_GATHER_USAGE_STATS": "false", "PYTHONDONTWRITEBYTECODE": "1", "PATH": "/usr/bin:/bin"}
    r = run("python-stack", argv=[args.python, "-c", PY_CODE], env=env, limits={"memory_mb": 2048, "tasks": 512}, timeout=180)
    out = r.json()
    if not check("python: the platform's interpreter starts inside a sandbox", bool(out), f"rc={r.rc} {r.err[-300:]} {r.out[-300:]}"):
        return
    for lib in ("numpy", "pandas", "duckdb", "matplotlib", "flask", "uvicorn", "streamlit"):
        if out[lib].startswith("fail:ModuleNotFoundError") or out[lib].startswith("fail:ImportError") and "No module" in out[lib]:
            skip(f"python: {lib} imports and works", "not installed in that environment")
        else:
            check(f"python: {lib} imports and works", out[lib] == "ok", out[lib])
    for f in glob.glob(f"{WS_A}/*"):
        sh(["rm", "-rf", f])
    if internet_reachable():
        pip_env = {**env, "PIP_CACHE_DIR": f"{WS_A}/cache", "PIP_DISABLE_PIP_VERSION_CHECK": "1"}
        r = run("pip", argv=[args.python, "-m", "pip", "install", "--quiet", "--no-deps", "--target", f"{WS_A}/pk", "six"], kind="pip", network="egress", env=pip_env, timeout=180)
        check("python: pip installs a wheel into the workspace with egress", r.rc == 0 and os.path.exists(f"{WS_A}/pk/six.py"), f"rc={r.rc} {r.out[-200:]} {r.err[-200:]}")
        # an empty cache of its own: with the first run's cache it would install offline, which proves nothing about the network
        none_env = {**pip_env, "PIP_CACHE_DIR": f"{WS_A}/cache-none"}
        r = run("pip-none", argv=[args.python, "-m", "pip", "install", "--quiet", "--no-deps", "--no-cache-dir", "--retries", "0", "--timeout", "3", "--target", f"{WS_A}/pk2", "six"], kind="pip", network="none", env=none_env, timeout=120)
        check("python: pip cannot reach the index with no network", r.rc != 0 and not os.path.exists(f"{WS_A}/pk2/six.py"), f"rc={r.rc} {r.err[-200:]}")
    else:
        skip("python: pip installs a wheel with egress and fails without", "this machine has no internet access")
    # the nft rules let a hosted app use only the app port range (8600-8699 by default), as the platform does: a random free port would be refused on purpose
    def free_app_port() -> int:
        for candidate in range(8680, 8699):
            probe = socket.socket()
            try:
                probe.bind(("127.0.0.1", candidate))
                return candidate
            except OSError:
                continue
            finally:
                probe.close()
        return free_port()

    app_port = free_app_port()
    app_code = ("import socket,sys\ns=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('127.0.0.1',%d));s.listen(1)\n"
                "c=socket.create_connection(('127.0.0.1',%d),3);print('self-connect ok')" % (app_port, app_port))
    r = run("app-serve", argv=[args.python, "-c", app_code], kind="app", network="egress", listen_port=app_port, env=env)
    if caps["capabilities"]["loopback_filter"]:
        check("python: an app serves on its port and the nft rules let its own port through", "self-connect ok" in r.out, r.out[-200:] + r.err[-200:])
    else:
        check("python: an app binds its port and connects to itself on loopback", "self-connect ok" in r.out, r.out[-200:] + r.err[-200:])
    for f in glob.glob(f"{WS_A}/*"):
        sh(["rm", "-rf", f])


E2E_CODE = r'''
import json, os, shutil, socket, struct, sys
SOCK = "/run/lakehouse-sandbox/helper.sock"
ws, py = sys.argv[1], sys.argv[2]
def request(payload, frames=False, stdin=None):
    s = socket.socket(socket.AF_UNIX); s.settimeout(90); s.connect(SOCK)
    s.sendall(json.dumps(payload).encode() + b"\n")
    buf = b""
    while b"\n" not in buf:
        c = s.recv(65536)
        if not c:
            break
        buf += c
    line, _, buf = buf.partition(b"\n")
    reply = json.loads(line)
    if not frames or not reply.get("ok"):
        return reply, b"", None
    if stdin is not None:
        s.sendall(struct.pack(">BI", 1, len(stdin)) + stdin + struct.pack(">BI", 2, 0))
    out = b""
    while True:
        while len(buf) >= 5:
            tag, n = struct.unpack(">BI", buf[:5])
            if len(buf) < 5 + n:
                break
            body, buf = buf[5:5 + n], buf[5 + n:]
            if tag in (1, 2):
                out += body
            elif tag == 3:
                return reply, out, json.loads(body)
        c = s.recv(65536)
        if not c:
            return reply, out, None
        buf += c
def spec(argv, rw=None, **kw):
    base = {"kind": "kernel", "name": "selftest-socket", "argv": argv, "cwd": ws, "env": {"HOME": ws}, "rw": rw or [ws], "ro": [], "network": "none",
            "limits": {"memory_mb": 256, "tasks": 64, "cpu_percent": 100, "runtime_seconds": 60, "open_files": 256, "file_mb": 16, "scratch_mb": 16},
            "listen_port": None, "block_cidrs": [], "stdin": True, "stderr": "merge"}
    base.update(kw)
    return {"v": 1, "op": "run", "spec": base}
out = {}
ping, _, _ = request({"v": 1, "op": "ping"})
out["ping"] = ping
code = "import os,sys;print(os.getuid(), sys.stdin.readline().strip().upper());os.mkdir('locked');open('locked/f','w').write('x');os.chmod('locked/f',0);os.chmod('locked',0)"
reply, text, exit_ = request(spec(["/usr/bin/python3", "-c", code]), frames=True, stdin=b"hello\n")
out["run"] = {"reply": reply, "out": text.decode(), "exit": exit_}
try:
    shutil.rmtree(ws + "/locked")
    out["platform_delete"] = "deleted"
except OSError as e:
    out["platform_delete"] = "blocked"
rem, _, _ = request({"v": 1, "op": "remove", "path": ws + "/locked"})
out["remove"] = {"reply": rem, "gone": not os.path.exists(ws + "/locked")}
out["refused_rw"] = request(spec(["/usr/bin/python3", "-c", "pass"], rw=["/etc"]))[0]
out["refused_field"] = request({"v": 1, "op": "run", "spec": {**spec(["/usr/bin/python3"])["spec"], "properties": ["User=root"]}})[0]
out["refused_remove"] = request({"v": 1, "op": "remove", "path": "/etc"})[0]
out["refused_op"] = request({"v": 1, "op": "shell"})[0]
out["status"] = request({"v": 1, "op": "status"})[0]
print(json.dumps(out))
'''
STRANGER_CODE = r'''
import socket
s = socket.socket(socket.AF_UNIX)
try:
    s.connect("/run/lakehouse-sandbox/helper.sock"); print("connected")
except OSError as e:
    print("refused", e.errno)
'''


def check_socket(caps: dict) -> None:
    if not installed:
        skip("socket: ping, run and remove through the real socket as the service account", "the helper is not installed (direct mode); run install-sandbox.sh first")
        return
    done = sh(["runuser", "-u", SERVICE_USER, "--", SYSTEM_PYTHON, "-c", E2E_CODE, WS_A, SYSTEM_PYTHON], timeout=180)
    try:
        out = json.loads(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        check("socket: the end to end client ran as the service account", False, f"rc={done.returncode} {done.stderr[-300:]} {done.stdout[-300:]}")
        return
    ping = out["ping"]
    check("socket: ping answers for the service account with the same capabilities as the probe", ping.get("ok") is True and ping["capabilities"] == caps["capabilities"] and ping["helper"], str(ping)[:200])
    run_ = out["run"]
    check("socket: a run streams stdin and stdout and ends with an exit frame", run_["reply"].get("ok") is True and run_["exit"] and run_["exit"]["result"] == "success" and "HELLO" in run_["out"], str(run_)[:300])
    check("socket: the platform could not delete what the sandbox made unreadable, the helper's remove did", out["platform_delete"] == "blocked" and out["remove"]["reply"].get("ok") is True and out["remove"]["gone"], str((out["platform_delete"], out["remove"])))
    for key, why in (("refused_rw", "a writable folder outside the sandbox roots"), ("refused_field", "a spec field that would add a systemd property"), ("refused_remove", "removing /etc"), ("refused_op", "an unknown operation")):
        reply = out[key]
        check(f"socket: {why} is refused with a plain sentence", reply.get("ok") is False and reply.get("code") == "invalid" and reply.get("error", "").endswith(".") and reply["error"][0].isupper(), str(reply))
    check("socket: status lists running sandboxes and the limit", out["status"].get("ok") is True and out["status"].get("max_units", 0) >= 1)
    stranger = "nobody" if SERVICE_USER != "nobody" else "daemon"
    done = sh(["runuser", "-u", stranger, "--", SYSTEM_PYTHON, "-c", STRANGER_CODE])
    check("socket: another account cannot connect to the socket", done.stdout.startswith("refused"), done.stdout + done.stderr[-200:])
    journal = sh(["journalctl", "-t", "lakehouse-sandbox", "--no-pager", "-n", "40", "-o", "cat"]).stdout
    check("socket: runs and refusals are in the journal and the journal holds no secret value", "run unit=" in journal and "rejected" in journal and SECRET not in journal)


# ------------------------------------------------------------------------------------------------------------- main


def cleanup() -> None:
    print("\ncleanup", flush=True)
    sh(["systemctl", "stop", "lakehouse-sbx-selftest-*"])
    sh(["systemctl", "reset-failed", "lakehouse-sbx-selftest-*"])
    for unit in UNITS_SEEN:
        sh(["systemctl", "stop", unit])
        sh(["systemctl", "reset-failed", unit])
    for path in planted:
        try:
            os.unlink(path)
        except OSError:
            pass
    for path in (WS_DIR, CANARY):
        shutil.rmtree(path, ignore_errors=True)
    for path in sorted(created, key=len, reverse=True):
        try:
            os.rmdir(path)
        except OSError:
            pass
    if temp_config:
        try:
            os.unlink(temp_config)
        except OSError:
            pass
    if temp_group:
        sh(["groupdel", temp_group])
    left_units = sh(["systemctl", "list-units", "--plain", "--no-legend", "--all", "lakehouse-sbx-selftest-*"]).stdout.strip()
    left = [p for p in (WS_DIR, CANARY, ENV_PLANT, HOST_TMP_MARKER, temp_config or "") if p and os.path.exists(p)]
    group_left = temp_group is not None and sh(["getent", "group", temp_group]).returncode == 0
    check("cleanup: every unit, directory, planted file and temporary account is gone", not left_units and not left and not group_left, f"units={left_units!r} paths={left} group={group_left}")


def main() -> int:
    caps = capabilities()
    print("\nwhat this host can enforce (the helper's capability probe):")
    for key, value in sorted(caps["capabilities"].items()):
        print(f"  {key:20} {'yes' if value else 'NO'}")
    print(f"  systemd {caps.get('systemd')}")
    for w in caps.get("warnings", []):
        print("  note:", w)
    print()
    if args.keep:
        print("--keep: leaving temporary files and units in place\n")
    try:
        setup()
        for group, fn in (("identity", check_identity), ("files", check_files), ("network", lambda: check_network(caps)), ("app-port", check_app_port),
                      ("binding", lambda: check_binding(caps)), ("limits", check_limits),
                          ("syscalls", check_syscalls), ("python", lambda: check_python(caps)), ("socket", lambda: check_socket(caps))):
            if wanted(group):
                print(f"-- {group}", flush=True)
                fn()
    except KeyboardInterrupt:
        print("interrupted")
        results["FAIL"] += 1
    finally:
        if not args.keep:
            cleanup()
    print(f"\n{results['PASS']} passed, {results['FAIL']} failed, {results['SKIP']} skipped")
    return 1 if results["FAIL"] else 0


sys.exit(main())
PYEOF
