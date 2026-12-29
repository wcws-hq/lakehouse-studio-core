# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Live verification of the SSH layer: app.cloud.ssh against real sshd processes, then the running API.

    cd backend && .venv/bin/python -m app.cloud.verify.ssh_check

Spawns throw-away sshd instances (127.0.0.1:2222 target, 2223 bastion, 2224 target behind the bastion, 2227 bastion without
forwarding) with temporary keys under /tmp/lh-sshd-*, a rogue paramiko server (2228) that records authentication attempts, and a TCP echo
server. Everything it creates (connections, sshd processes, temp files) is removed at the end. Exits non-zero when any check fails.
Needs the API on http://localhost:8000 for the API phase.
"""
import getpass
import json
import os
import random
import shutil
import signal
import socket
import socketserver
import string
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

import httpx
import paramiko

from app.cloud import ssh
from app.stores import cloud as store

SSHD = "/usr/sbin/sshd"
API = os.environ.get("LAKEHOUSE_API", "http://localhost:8000")
PORT, BASTION_PORT, BEHIND_PORT, ROGUE_PORT, NOFWD_PORT, CLOSED_PORT = 2222, 2223, 2224, 2228, 2227, 2229
USER = getpass.getuser()
PREFIX = "sshcheck-"
ROGUE_PASSWORD = "rogue-pw-" + "".join(random.choices(string.ascii_lowercase, k=8))

results: list[tuple[bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((bool(ok), name))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""), flush=True)
    return bool(ok)


def guarded(label: str):
    def deco(fn):
        def run(*a, **k):
            try:
                return fn(*a, **k)
            except Exception as e:  # noqa: BLE001 - one broken phase must not hide the others
                check(f"{label}: no unexpected exception", False, f"{type(e).__name__}: {e}")
                traceback.print_exc()
        return run
    return deco


def raises(fn, exc) -> BaseException | None:
    try:
        fn()
    except exc as e:
        return e
    return None


# ---------------------------------------------------------------- fixtures

def port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


class Sshd:
    def __init__(self, root: Path, port: int, name: str, authorized: Path, forwarding: bool = True):
        self.port, self.dir = port, root / name
        self.dir.mkdir()
        self.hostkey = self.dir / "host_ed25519"
        self.proc: subprocess.Popen | None = None
        self.conf = self.dir / "sshd_config"
        self.conf.write_text("\n".join([
            f"Port {port}", "ListenAddress 127.0.0.1", f"HostKey {self.hostkey}", f"PidFile {self.dir}/sshd.pid",
            f"AuthorizedKeysFile {authorized}", "UsePAM no", "PasswordAuthentication no", "KbdInteractiveAuthentication no",
            "PubkeyAuthentication yes", "StrictModes no", f"AllowTcpForwarding {'yes' if forwarding else 'no'}",
            "Subsystem sftp /usr/libexec/sftp-server", "LogLevel ERROR", ""]))
        self.newkey()

    def newkey(self) -> None:
        for p in (self.hostkey, Path(f"{self.hostkey}.pub")):
            p.unlink(missing_ok=True)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.hostkey)], check=True)

    def start(self) -> None:
        if port_open(self.port):
            raise RuntimeError(f"port {self.port} is already in use")
        self.log = open(self.dir / "sshd.log", "wb")
        self.proc = subprocess.Popen([SSHD, "-D", "-e", "-f", str(self.conf), "-p", str(self.port)], stderr=self.log, stdout=self.log,
                                     start_new_session=True)
        end = time.time() + 10
        while time.time() < end and not port_open(self.port):
            if self.proc.poll() is not None:
                raise RuntimeError(f"sshd on {self.port} exited: {(self.dir / 'sshd.log').read_text()[-400:]}")
            time.sleep(0.1)
        if not port_open(self.port):
            raise RuntimeError(f"sshd on {self.port} never opened its port")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
                self.proc.wait(5)
        self.proc = None

    def restart_with_new_key(self) -> None:
        self.stop()
        self.newkey()
        self.start()

    def fingerprint(self) -> str:
        return subprocess.run(["ssh-keygen", "-lf", f"{self.hostkey}.pub"], capture_output=True, text=True, check=True).stdout.split()[1]


class Echo(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self):
        class H(socketserver.BaseRequestHandler):
            def handle(self):
                while data := self.request.recv(4096):
                    self.request.sendall(data)
        super().__init__(("127.0.0.1", 0), H)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def port(self) -> int:
        return self.server_address[1]


class Rogue(paramiko.ServerInterface):
    """An SSH server that accepts any host key and records every authentication attempt it sees."""

    def __init__(self):
        self.attempts: list[str] = []
        self.key = paramiko.ECDSAKey.generate()
        self.transports: list[paramiko.Transport] = []
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", ROGUE_PORT))
        self.srv.listen(8)
        self.srv.settimeout(0.5)
        self.stopping = False
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while not self.stopping:
            try:
                sock, _ = self.srv.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            t = paramiko.Transport(sock)
            t.add_server_key(self.key)
            self.transports.append(t)
            try:
                t.start_server(server=self)
            except Exception:  # noqa: BLE001 - clients that abort during key exchange are expected
                pass

    def stop(self):
        self.stopping = True
        self.srv.close()
        for t in self.transports:
            t.close()

    def get_allowed_auths(self, username):
        return "password"

    def check_auth_password(self, username, password):
        self.attempts.append(username)
        return paramiko.AUTH_SUCCESSFUL if password == ROGUE_PASSWORD else paramiko.AUTH_FAILED

    def check_auth_publickey(self, username, key):
        self.attempts.append(username)
        return paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED


class Env:
    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="lh-sshd-"))
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.root / "client")], check=True)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.root / "stranger")], check=True)
        self.client_pem = (self.root / "client").read_text()
        self.stranger_pem = (self.root / "stranger").read_text()
        self.authorized = self.root / "authorized_keys"
        shutil.copy(self.root / "client.pub", self.authorized)
        self.sshds: list[Sshd] = []
        self.conn_ids: list[str] = []
        self.api_ids: list[str] = []
        self.echo: Echo | None = None
        self.rogue: Rogue | None = None

    def sshd(self, port: int, name: str, forwarding: bool = True) -> Sshd:
        d = Sshd(self.root, port, name, self.authorized, forwarding)
        self.sshds.append(d)
        d.start()
        return d

    def conn(self, name: str, port: int, pem: str | None = None, tofu: bool = False, bastion_port: int | None = None, password: str | None = None) -> str:
        config: dict = {"host": "127.0.0.1", "port": port, "username": USER, "auth_method": "password" if password else "key", "trust_on_first_use": tofu}
        secrets: dict = {"password": password} if password else {"private_key": pem or self.client_pem}
        if bastion_port:
            config.update(bastion_host="127.0.0.1", bastion_port=bastion_port, bastion_username=USER)
            secrets["bastion_private_key"] = self.client_pem
        c = store.create_connection(PREFIX + name, "custom", config, secrets, "ssh_check")
        self.conn_ids.append(c["id"])
        return c["id"]

    def cleanup(self) -> None:
        ssh.close_all()
        for cid in self.conn_ids:
            try:
                store.delete_connection(cid)
            except Exception:  # noqa: BLE001
                pass
        for s in self.sshds:
            s.stop()
        if self.echo:
            self.echo.shutdown()
            self.echo.server_close()
        if self.rogue:
            self.rogue.stop()
        shutil.rmtree(self.root, ignore_errors=True)


def pin(cid: str, role: str, fp: str, openssh: str, mode: str = "manual") -> None:
    store.pin_host_key(cid, role, openssh.split()[0], fp, openssh, mode, "ssh_check")


def scan_openssh(port: int) -> ssh.HostKeyInfo:
    return ssh.scan_host_key(ssh.Endpoint("127.0.0.1", port, USER))


def remote_sleep_gone(sess: ssh.Session, pattern: str) -> bool:
    return sess.run(f"pgrep -f '{pattern}'").code == 1  # the character class keeps pgrep from matching its own command line


def echo_roundtrip(port: int, payload: bytes) -> bool:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        s.sendall(payload)
        got = b""
        while len(got) < len(payload):
            chunk = s.recv(4096)
            if not chunk:
                break
            got += chunk
    return got == payload


# ---------------------------------------------------------------- library phases

@guarded("library target")
def phase_target(env: Env, main: Sshd) -> str:
    fp = main.fingerprint()
    info = scan_openssh(PORT)
    check("scan returns the fingerprint ssh-keygen prints", info.fingerprint == fp and info.type == "ssh-ed25519", f"{info.fingerprint} vs {fp}")
    check("scan fingerprint has the SHA256:<unpadded b64> form", info.fingerprint.startswith("SHA256:") and not info.fingerprint.endswith("="))

    cid = env.conn("lib", PORT)
    err = raises(lambda: ssh.session(cid), ssh.HostKeyUnpinned)
    check("unpinned connect raises HostKeyUnpinned with the fingerprint", err is not None and err.fingerprint == fp and err.code == "key_unpinned")
    check("unpinned connect pinned nothing", store.get_host_key(cid, "target") is None)

    pin(cid, "target", info.fingerprint, info.openssh)
    s = ssh.session(cid)
    res = s.run("echo hello && id -un")
    check("pinned connect works and runs a command", res.code == 0 and res.output.split() == ["hello", USER], res.output)
    check("session() returns the pooled session", ssh.session(cid) is s and ssh.pooled(cid) is s)

    # streaming exec
    stamps: list[tuple[float, str]] = []
    t0 = time.monotonic()
    res = s.exec("for i in 1 2 3; do echo line$i; sleep 0.8; done", on_line=lambda ln: stamps.append((time.monotonic() - t0, ln)))
    lines = [ln for _, ln in stamps]
    check("exec streams lines in order and returns code 0", lines == ["line1", "line2", "line3"] and res.code == 0, str(lines))
    check("exec delivers lines incrementally, not at the end", len(stamps) == 3 and stamps[0][0] < 1.0 and stamps[2][0] - stamps[0][0] > 1.2,
          str([round(t, 2) for t, _ in stamps]))
    check("exec output is combined and carries no carriage returns", res.output == "line1\nline2\nline3" and "\r" not in res.output, repr(res.output))
    res = s.exec("echo out; echo err 1>&2; exit 7")
    check("exec returns a non-zero exit code and merges stderr", res.code == 7 and "out" in res.output and "err" in res.output, f"{res.code} {res.output!r}")
    res = s.exec("cat", stdin=b"from-stdin\n")
    check("exec with stdin sends data and EOF", res.code == 0 and res.output == "from-stdin", repr(res.output))
    res = s.exec('echo "$LH_A|$LH_B"', env={"LH_A": "x y", "LH_B": "it's"})
    check("exec env is exported with shell quoting", res.output == "x y|it's", repr(res.output))
    check("run reports a non-zero code", s.run("exit 3").code == 3)

    # cancel
    ev = threading.Event()
    threading.Timer(1.5, ev.set).start()
    t0 = time.monotonic()
    res = s.exec("sleep 60.4242", cancel=ev)
    took = time.monotonic() - t0
    check("cancel stops a sleep 60 quickly with code 130", res.code == 130 and took < 6, f"code {res.code} after {took:.1f}s")
    time.sleep(0.5)
    check("the remote sleep process is gone after cancel", remote_sleep_gone(s, "sleep 60.424[2]"))
    pre = threading.Event()
    pre.set()
    check("an already-set cancel returns 130 without running", s.exec("echo nope", cancel=pre) == ssh.ExecResult(130, ""))

    # timeout
    t0 = time.monotonic()
    res = s.exec("sleep 60.5151", timeout=2)
    took = time.monotonic() - t0
    check("exec timeout returns code 124 quickly", res.code == 124 and took < 6, f"code {res.code} after {took:.1f}s")
    time.sleep(0.5)
    check("the remote process is gone after a timeout", remote_sleep_gone(s, "sleep 60.515[1]"))
    t0 = time.monotonic()
    res = s.run("sleep 30.7", timeout=1.5)
    check("run timeout returns 124", res.code == 124 and time.monotonic() - t0 < 5, f"{res.code}")

    # sftp
    rdir = env.root / "remote"
    s.put_bytes(b"secret-ish\n", str(rdir / "a/b/c.txt"), mode=0o600)
    check("put_bytes creates parent dirs and content", s.run(f"cat {rdir}/a/b/c.txt").output == "secret-ish")
    mode = s.run(f"ls -l {rdir}/a/b/c.txt").output.split()[0]
    check("put_bytes sets the mode and leaves no temp file", mode == "-rw-------" and s.run(f"ls {rdir}/a/b").output == "c.txt", mode)
    local = env.root / "local"
    (local / "sub").mkdir(parents=True)
    (local / "node_modules").mkdir()
    (local / "a.txt").write_text("alpha\n")
    (local / "run.sh").write_text("#!/bin/sh\necho ran\n")
    (local / "run.sh").chmod(0o755)
    (local / "sub/b.txt").write_text("beta\n")
    (local / "node_modules/x.js").write_text("ignored\n")
    s.put_file(local / "run.sh", str(rdir / "bin/run.sh"))
    check("put_file uploads and keeps the executable bit", s.run(f"{rdir}/bin/run.sh").output == "ran")
    logged: list[str] = []
    n1 = s.sync_dir(local, str(rdir / "tree"), exclude=("node_modules",), on_line=logged.append)
    check("sync_dir uploads every non-excluded file", n1 == 3 and s.run(f"cat {rdir}/tree/sub/b.txt").output == "beta"
          and s.run(f"test -e {rdir}/tree/node_modules").code != 0, f"{n1} {logged}")
    n2 = s.sync_dir(local, str(rdir / "tree"), exclude=("node_modules",))
    check("re-sync uploads 0 files", n2 == 0, str(n2))
    (local / "a.txt").write_text("alpha changed\n")
    n3 = s.sync_dir(local, str(rdir / "tree"), exclude=("node_modules",))
    check("sync_dir re-uploads only the changed file", n3 == 1 and s.run(f"cat {rdir}/tree/a.txt").output == "alpha changed", str(n3))
    rm = s.run(f"stat -f %m {rdir}/tree/sub/b.txt").output
    check("sync_dir sets the remote mtime to the local mtime", rm == str(int((local / "sub/b.txt").stat().st_mtime)), rm)
    home_dir = f".lh-sshcheck-{random.randrange(10**8)}"
    s.put_bytes(b"home\n", f"~/{home_dir}/n/x.txt")
    check("put_bytes expands ~/ to the login directory", s.run(f"cat ~/{home_dir}/n/x.txt").output == "home")
    s.run(f"rm -rf ~/{home_dir}")

    # tunnel + reconnect
    assert env.echo is not None
    tun = ssh.open_tunnel(cid, "127.0.0.1", env.echo.port, "manual")
    check("tunnel binds 127.0.0.1 on an ephemeral port", tun.local_port > 0 and ssh.tunnels(cid) == [tun])
    check("tunnel round trip through SSH reaches the echo server", echo_roundtrip(tun.local_port, b"ping-1" * 5000))
    check("tunnel counts connections", tun.connections == 1, str(tun.connections))
    check("open_tunnel reuses an identical tunnel", ssh.open_tunnel(cid, "127.0.0.1", env.echo.port, "manual") is tun)
    first = ssh.session(cid)
    ssh.drop_sessions(cid)
    check("dropping sessions keeps the tunnel open", tun.open and not first.alive and ssh.pooled(cid) is None)
    check("an existing tunnel serves NEW connections after the session was closed (reconnect)", echo_roundtrip(tun.local_port, b"ping-2"))
    second = ssh.pooled(cid)
    check("the session was transparently re-established", second is not None and second is not first and second.alive)
    second._t.close()  # the transport dies underneath the pool
    check("a tunnel survives a dead transport", echo_roundtrip(tun.local_port, b"ping-3") and tun.connections == 3, str(tun.connections))
    third = ssh.session(cid)
    check("session() replaces a dead transport", third.alive and third is not second and third.run("echo again").output == "again")
    ssh.close_tunnel(cid, tun.id)
    check("closing a tunnel stops the listener", not port_open(tun.local_port) and ssh.tunnels(cid) == [])
    ssh.open_tunnel(cid, "127.0.0.1", env.echo.port, "manual")
    ssh.close_all(cid)
    check("close_all closes sessions and tunnels", ssh.pooled(cid) is None and ssh.tunnels(cid) == [])
    check("a session can be opened again after close_all", ssh.session(cid).run("echo back").output == "back")
    return cid


@guarded("library failures")
def phase_failures(env: Env, main: Sshd) -> None:
    info = scan_openssh(PORT)
    bad = env.conn("wrongkey", PORT, pem=env.stranger_pem)
    pin(bad, "target", info.fingerprint, info.openssh)
    err = raises(lambda: ssh.session(bad), ssh.SSHError)
    check("wrong key gives auth_failed with a key hint", err is not None and err.code == "auth_failed" and "private key" in str(err), str(err))
    leaked = [ln.strip() for ln in env.stranger_pem.splitlines() if len(ln.strip()) >= 12 and ln.strip() in str(err)]
    check("the error text contains no private key material", not leaked)

    closed = env.conn("closed", CLOSED_PORT)
    t0 = time.monotonic()
    err = raises(lambda: ssh.session(closed), ssh.SSHError)
    check("a closed port gives unreachable quickly", err is not None and err.code == "unreachable" and time.monotonic() - t0 < 5, str(err))
    err = raises(lambda: ssh.scan_host_key(ssh.Endpoint("127.0.0.1", CLOSED_PORT, USER)), ssh.SSHError)
    check("scan of a closed port gives unreachable", err is not None and err.code == "unreachable")

    tofu = env.conn("tofu", PORT, tofu=True)
    check("tofu: nothing is pinned before the first connect", store.get_host_key(tofu, "target") is None)
    s = ssh.session(tofu)
    pin_row = store.get_host_key(tofu, "target")
    check("tofu pins on first use (mode tofu, actor system) and connects",
          s.run("echo ok").output == "ok" and pin_row is not None and pin_row["mode"] == "tofu" and pin_row["pinned_by"] == "system"
          and pin_row["fingerprint"] == info.fingerprint, str(pin_row))
    ssh.close_all(tofu)
    ssh.close_all(bad)


@guarded("library bastion")
def phase_bastion(env: Env) -> None:
    bastion = env.sshd(BASTION_PORT, "bastion")
    behind = env.sshd(BEHIND_PORT, "behind")
    env.sshd(NOFWD_PORT, "nofwd", forwarding=False)
    cid = env.conn("jump", BEHIND_PORT, bastion_port=BASTION_PORT)
    err = raises(lambda: ssh.session(cid), ssh.HostKeyUnpinned)
    check("jump host: an unpinned bastion raises HostKeyUnpinned(role=bastion)",
          err is not None and err.role == "bastion" and err.fingerprint == bastion.fingerprint(), str(err))
    binfo = scan_openssh(BASTION_PORT)
    pin(cid, "bastion", binfo.fingerprint, binfo.openssh)
    err = raises(lambda: ssh.session(cid), ssh.HostKeyUnpinned)
    check("jump host: an unpinned target behind a pinned bastion raises HostKeyUnpinned(role=target)",
          err is not None and err.role == "target" and err.fingerprint == behind.fingerprint(), str(err))
    target = ssh.target_for(cid)
    seen = ssh.scan_host_key(target.endpoint, target.bastion, bastion_pin=binfo)
    check("scan through a pinned bastion returns the target key", seen.fingerprint == behind.fingerprint())
    err = raises(lambda: ssh.scan_host_key(target.endpoint, target.bastion), ssh.HostKeyUnpinned)
    check("scan through an unpinned bastion refuses and reports the bastion key", err is not None and err.role == "bastion" and err.fingerprint == binfo.fingerprint)
    pin(cid, "target", seen.fingerprint, seen.openssh)
    s = ssh.session(cid)
    check("jump host: connect and run through the bastion", s.run("id -un").output == USER and len(s._upstream) == 1)
    assert env.echo is not None
    tun = ssh.open_tunnel(cid, "127.0.0.1", env.echo.port)
    check("jump host: a tunnel works through the bastion", echo_roundtrip(tun.local_port, b"via-jump"))
    ssh.close_all(cid)

    blocked = env.conn("nofwd", BEHIND_PORT, bastion_port=NOFWD_PORT)
    ninfo = scan_openssh(NOFWD_PORT)
    pin(blocked, "bastion", ninfo.fingerprint, ninfo.openssh)
    err = raises(lambda: ssh.session(blocked), ssh.SSHError)
    check("the target is only reachable through the bastion (forwarding disabled there blocks it)",
          err is not None and err.code == "bastion" and "forward" in str(err).lower(), str(err))
    gone = env.conn("nobastion", BEHIND_PORT, bastion_port=CLOSED_PORT)
    err = raises(lambda: ssh.session(gone), ssh.SSHError)
    check("an unreachable bastion gives code bastion", err is not None and err.code == "bastion", str(err))
    ssh.close_all(blocked)


@guarded("library password and rogue host")
def phase_rogue(env: Env) -> None:
    env.rogue = rogue = Rogue()
    cid = env.conn("rogue", ROGUE_PORT, password=ROGUE_PASSWORD)
    err = raises(lambda: ssh.session(cid), ssh.HostKeyUnpinned)
    check("a password is never sent to an unpinned host", err is not None and rogue.attempts == [], str(rogue.attempts))
    other = ssh.HostKeyInfo("ssh-ed25519", "SHA256:x", "ssh-ed25519 " + paramiko.Ed25519Key.from_private_key_file(str(env.root / "client")).get_base64())
    pin(cid, "target", other.fingerprint, other.openssh)
    err = raises(lambda: ssh.session(cid), ssh.HostKeyChanged)
    check("a password is never sent to a host whose key differs from the pin", err is not None and rogue.attempts == [], str(rogue.attempts))
    check("HostKeyChanged does not rewrite the pin", store.get_host_key(cid, "target")["fingerprint"] == "SHA256:x")
    rinfo = scan_openssh(ROGUE_PORT)
    pin(cid, "target", rinfo.fingerprint, rinfo.openssh)
    s = ssh.session(cid)
    check("password authentication works once the key is pinned", s.alive and rogue.attempts == [USER], str(rogue.attempts))
    ssh.close_all(cid)
    bad = env.conn("roguebad", ROGUE_PORT, password="wrong-" + ROGUE_PASSWORD)
    pin(bad, "target", rinfo.fingerprint, rinfo.openssh)
    err = raises(lambda: ssh.session(bad), ssh.SSHError)
    check("a wrong password gives auth_failed with a password hint",
          err is not None and err.code == "auth_failed" and "password" in str(err) and ROGUE_PASSWORD not in str(err), str(err))


@guarded("library host key change")
def phase_key_change(env: Env, main: Sshd, cid: str) -> None:
    pinned = store.get_host_key(cid, "target")
    ssh.close_all(cid)
    main.restart_with_new_key()
    new_fp = main.fingerprint()
    check("the replaced host key differs", new_fp != pinned["fingerprint"])
    err = raises(lambda: ssh.session(cid), ssh.HostKeyChanged)
    check("a replaced host key raises HostKeyChanged with both fingerprints",
          err is not None and err.pinned == pinned["fingerprint"] and err.presented == new_fp and err.code == "key_changed", str(err))
    again = raises(lambda: ssh.session(cid, tofu=True), ssh.HostKeyChanged)
    check("even tofu never accepts a changed key", again is not None)
    now = store.get_host_key(cid, "target")
    check("the pin was never updated", now["fingerprint"] == pinned["fingerprint"] and now["public_key"] == pinned["public_key"])


# ---------------------------------------------------------------- API phase

class Api:
    def __init__(self):
        self.c = httpx.Client(base_url=API, timeout=90)

    def call(self, method: str, path: str, **kw) -> httpx.Response:
        return self.c.request(method, path, **kw)


@guarded("api")
def phase_api(env: Env, main: Sshd) -> None:
    api = Api()
    r = api.call("GET", "/api/clouds")
    if r.status_code != 200:
        check("API reachable and authorised", False, f"{r.status_code} {r.text[:200]}")
        return
    check("API reachable and authorised", True)
    fp = main.fingerprint()
    name = PREFIX + "api"
    for stale in api.call("GET", "/api/clouds").json()["connections"]:
        if stale["name"] == name and stale["provider"] == "custom":
            api.call("DELETE", f"/api/clouds/{stale['id']}")
    values = {"host": "127.0.0.1", "port": PORT, "username": USER, "auth_method": "key", "private_key": env.client_pem}
    r = api.call("POST", "/api/clouds", json={"name": name, "provider": "custom", "values": values, "verify": True})
    ok = r.status_code == 200
    check("POST /api/clouds creates a custom connection", ok, f"{r.status_code} {r.text[:300]}")
    if not ok:
        return
    conn = r.json()
    cid = conn["id"]
    env.api_ids.append(cid)
    check("the new connection is unverified (key not pinned) and mentions the fingerprint", conn["status"] == "unverified" and fp in (conn["status_detail"] or ""),
          str(conn["status_detail"]))
    check("the connection response masks the private key", not any(ln.strip() in r.text for ln in env.client_pem.splitlines() if len(ln.strip()) >= 12))

    hosts = api.call("GET", "/api/remote/hosts")
    mine = next((h for h in hosts.json()["hosts"] if h["id"] == cid), None) if hosts.status_code == 200 else None
    check("GET /api/remote/hosts lists the host as key_unpinned", mine is not None and mine["state"] == "key_unpinned"
          and mine["address"] == "127.0.0.1" and mine["port"] == PORT and mine["user"] == USER and mine["host_key"] is None, hosts.text[:300])
    check("the host JSON carries no secrets", mine is not None and "private_key" not in json.dumps(mine) and "BEGIN" not in json.dumps(mine))
    check("capabilities say not ready while the key is unpinned", mine is not None and mine["capabilities"]["ready"] is False and bool(mine["capabilities"]["reason"]))

    r = api.call("POST", "/api/remote/hosts/scan", json={"host": "127.0.0.1", "port": PORT})
    keys = r.json().get("keys", []) if r.status_code == 200 else []
    check("POST /hosts/scan returns the target key", len(keys) == 1 and keys[0]["fingerprint"] == fp and keys[0]["role"] == "target"
          and keys[0]["pinned"] is None and keys[0]["type"] == "ssh-ed25519", r.text[:300])
    r = api.call("POST", f"/api/remote/hosts/{cid}/hostkey/scan")
    keys = r.json().get("keys", []) if r.status_code == 200 else []
    check("POST /hostkey/scan on a saved host: pinned null, matches null", len(keys) == 1 and keys[0]["fingerprint"] == fp and keys[0]["pinned"] is None
          and keys[0]["matches"] is None, r.text[:300])

    r = api.call("POST", f"/api/remote/hosts/{cid}/hostkey/pin", json={"role": "target", "fingerprint": "SHA256:" + "A" * 43})
    check("pin refuses a fingerprint the server did not present", r.status_code == 409, f"{r.status_code} {r.text[:200]}")
    r = api.call("POST", f"/api/remote/hosts/{cid}/hostkey/pin", json={"role": "target", "fingerprint": fp})
    host = r.json() if r.status_code == 200 else {}
    hk = host.get("host_key") or {}
    check("pin stores the key (mode manual) and returns the Host", hk.get("fingerprint") == fp and hk.get("mode") == "manual" and hk.get("key_type") == "ssh-ed25519"
          and host.get("state") != "key_unpinned", r.text[:300])
    keys = api.call("POST", f"/api/remote/hosts/{cid}/hostkey/scan").json()["keys"]
    check("hostkey/scan now reports matches=true", keys[0]["matches"] is True and keys[0]["pinned"]["fingerprint"] == fp)
    r = api.call("POST", f"/api/remote/hosts/{cid}/hostkey/pin", json={"role": "target", "fingerprint": fp})
    check("pinning the same key again is accepted", r.status_code == 200)

    r = api.call("POST", f"/api/remote/hosts/{cid}/test")
    t = r.json() if r.status_code == 200 else {}
    check("POST /test connects, runs uname and id", t.get("ok") is True and t.get("user") == USER and "Darwin" in (t.get("uname") or "")
          and isinstance(t.get("latency_ms"), int) and t.get("code") is None, r.text[:300])
    st = api.call("GET", f"/api/clouds/{cid}").json()
    check("test stores the connection status as valid", st["status"] == "valid", st["status"])
    host = api.call("GET", f"/api/remote/hosts/{cid}").json()
    check("host state is online after a successful test", host["state"] == "online" and host["capabilities"]["ready"] is True and host["capabilities"]["shell"] is True,
          json.dumps({k: host[k] for k in ("state", "state_detail", "capabilities")}))

    assert env.echo is not None
    r = api.call("POST", f"/api/remote/hosts/{cid}/tunnels", json={"remote_host": "127.0.0.1", "remote_port": env.echo.port})
    tun = r.json() if r.status_code == 200 else {}
    check("POST /tunnels returns TunnelInfo", tun.get("local_host") == "127.0.0.1" and tun.get("remote_port") == env.echo.port
          and tun.get("purpose") == "manual" and tun.get("connections") == 0 and isinstance(tun.get("id"), str), r.text[:300])
    if tun:
        check("a client can talk through the API-created tunnel", echo_roundtrip(tun["local_port"], b"api-tunnel"))
        lst = api.call("GET", f"/api/remote/hosts/{cid}/tunnels").json()["tunnels"]
        check("GET /tunnels lists it with its connection count", len(lst) == 1 and lst[0]["connections"] == 1, json.dumps(lst))
        r = api.call("DELETE", f"/api/remote/hosts/{cid}/tunnels/{tun['id']}")
        check("DELETE /tunnels/{id} closes it", r.status_code == 200 and r.json() == {"ok": True} and not port_open(tun["local_port"])
              and api.call("GET", f"/api/remote/hosts/{cid}/tunnels").json()["tunnels"] == [])
        check("deleting an unknown tunnel is a 404", api.call("DELETE", f"/api/remote/hosts/{cid}/tunnels/t_nope").status_code == 404)

    r = api.call("POST", f"/api/remote/hosts/{cid}/engine")
    check("POST /engine without a postgres worker is 409", r.status_code == 409, f"{r.status_code} {r.text[:200]}")
    r = api.call("DELETE", f"/api/remote/hosts/{cid}/engine")
    check("DELETE /engine returns the Host with no engine", r.status_code == 200 and r.json().get("engine") is None and r.json()["id"] == cid, r.text[:200])
    r = api.call("GET", f"/api/remote/hosts/{cid}/bootstrap")
    check("GET /bootstrap lists no runs yet", r.status_code == 200 and r.json() == {"runs": []}, r.text[:200])
    r = api.call("GET", "/api/remote/targets")
    targets = r.json().get("targets", []) if r.status_code == 200 else []
    check("GET /targets includes the shell-ready host", any(x["id"] == cid and x["name"] == name and x["capabilities"]["shell"] for x in targets), r.text[:300])
    check("unknown host is a 404", api.call("GET", "/api/remote/hosts/c_nope").status_code == 404)

    r = api.call("DELETE", f"/api/remote/hosts/{cid}/hostkey", params={"role": "target"})
    check("DELETE /hostkey unpins and returns the Host as key_unpinned", r.status_code == 200 and r.json()["host_key"] is None and r.json()["state"] == "key_unpinned", r.text[:200])
    r = api.call("POST", f"/api/remote/hosts/{cid}/test")
    t = r.json()
    check("test on an unpinned host is 200 with ok=false code key_unpinned and no connection",
          r.status_code == 200 and t["ok"] is False and t["code"] == "key_unpinned" and fp in t["detail"], r.text[:300])
    check("test records the connection as invalid", api.call("GET", f"/api/clouds/{cid}").json()["status"] == "invalid")
    check("the unpinned key was not auto-pinned by the test", api.call("GET", f"/api/remote/hosts/{cid}").json()["host_key"] is None)
    api.call("POST", f"/api/remote/hosts/{cid}/hostkey/pin", json={"role": "target", "fingerprint": fp})
    check("test succeeds again after re-pinning", api.call("POST", f"/api/remote/hosts/{cid}/test").json()["ok"] is True)

    # key replaced behind the API
    main.restart_with_new_key()
    new_fp = main.fingerprint()
    r = api.call("POST", f"/api/remote/hosts/{cid}/test")
    t = r.json()
    check("after a host key replacement /test is ok=false code key_changed naming both keys",
          r.status_code == 200 and t["ok"] is False and t["code"] == "key_changed" and fp in t["detail"] and new_fp in t["detail"], r.text[:400])
    host = api.call("GET", f"/api/remote/hosts/{cid}").json()
    check("the host shows key_changed and keeps the old pin", host["state"] == "key_changed" and host["host_key"]["fingerprint"] == fp, host["state"])
    keys = api.call("POST", f"/api/remote/hosts/{cid}/hostkey/scan").json()["keys"]
    check("hostkey/scan shows the mismatch (matches=false)", keys[0]["fingerprint"] == new_fp and keys[0]["matches"] is False)
    r = api.call("POST", f"/api/remote/hosts/{cid}/hostkey/pin", json={"role": "target", "fingerprint": new_fp})
    check("replacing a different pin requires replace=true (409)", r.status_code == 409, f"{r.status_code} {r.text[:200]}")
    r = api.call("POST", f"/api/remote/hosts/{cid}/hostkey/pin", json={"role": "target", "fingerprint": new_fp, "replace": True})
    check("pin with replace=true re-pins", r.status_code == 200 and r.json()["host_key"]["fingerprint"] == new_fp, r.text[:200])
    check("test works after the re-pin", api.call("POST", f"/api/remote/hosts/{cid}/test").json()["ok"] is True)

    # audit
    r = api.call("GET", "/api/settings/audit", params={"q": name, "limit": 200})
    items = r.json().get("items", []) if r.status_code == 200 else []
    actions = {i["action"] for i in items}
    wanted = {"connection.create", "host.pin", "host.repin", "host.unpin", "host.test", "host.engine.unregister"}
    check("audit rows exist for create, pin, repin, unpin, test and engine unregister", wanted <= actions, f"missing {sorted(wanted - actions)}")
    blob = json.dumps(items)
    check("audit details name the fingerprints", fp in blob and new_fp in blob)
    leaked = [ln.strip() for ln in env.client_pem.splitlines() if len(ln.strip()) >= 12 and ln.strip() in blob]
    check("audit rows contain no private key material", not leaked and "PRIVATE KEY" not in blob)

    r = api.call("DELETE", f"/api/clouds/{cid}")
    check("DELETE /api/clouds/{id} removes the host", r.status_code == 200 and api.call("GET", f"/api/remote/hosts/{cid}").status_code == 404)
    env.api_ids.remove(cid)

@guarded("api bastion")
def phase_api_bastion(env: Env) -> None:
    api = Api()
    bfp = next(s for s in env.sshds if s.port == BASTION_PORT).fingerprint()
    tfp = next(s for s in env.sshds if s.port == BEHIND_PORT).fingerprint()
    name = PREFIX + "api-jump"
    values = {"host": "127.0.0.1", "port": BEHIND_PORT, "username": USER, "auth_method": "key", "private_key": env.client_pem,
              "bastion_host": "127.0.0.1", "bastion_port": BASTION_PORT, "bastion_username": USER, "bastion_private_key": env.client_pem}
    r = api.call("POST", "/api/clouds", json={"name": name, "provider": "custom", "values": values, "verify": True})
    if not check("API: a custom connection with a bastion is created (validation scans the bastion only)",
                 r.status_code == 200 and r.json()["status"] == "unverified" and bfp in (r.json()["status_detail"] or ""), f"{r.status_code} {r.text[:300]}"):
        return
    cid = r.json()["id"]
    env.api_ids.append(cid)
    host = api.call("GET", f"/api/remote/hosts/{cid}").json()
    check("API: the host shows its bastion and is key_unpinned",
          host["bastion"] == {"host": "127.0.0.1", "port": BASTION_PORT, "user": USER} and host["state"] == "key_unpinned" and host["bastion_host_key"] is None)
    keys = api.call("POST", "/api/remote/hosts/scan", json={"host": "127.0.0.1", "port": BEHIND_PORT,
                                                          "bastion": {"host": "127.0.0.1", "port": BASTION_PORT, "user": USER}}).json()["keys"]
    check("API: pre-save scan with a bastion returns the bastion key only", [k["role"] for k in keys] == ["bastion"] and keys[0]["fingerprint"] == bfp)
    keys = api.call("POST", f"/api/remote/hosts/{cid}/hostkey/scan").json()["keys"]
    check("API: saved-host scan stops at an unpinned bastion", [k["role"] for k in keys] == ["bastion"] and keys[0]["pinned"] is None)
    r = api.call("POST", f"/api/remote/hosts/{cid}/hostkey/pin", json={"role": "target", "fingerprint": tfp})
    check("API: the target cannot be pinned before the bastion (409)", r.status_code == 409 and "bastion" in r.text.lower(), f"{r.status_code} {r.text[:200]}")
    r = api.call("POST", f"/api/remote/hosts/{cid}/hostkey/pin", json={"role": "bastion", "fingerprint": bfp})
    h = r.json() if r.status_code == 200 else {}
    check("API: pinning the bastion key works", (h.get("bastion_host_key") or {}).get("fingerprint") == bfp and h.get("host_key") is None, r.text[:300])
    keys = api.call("POST", f"/api/remote/hosts/{cid}/hostkey/scan").json()["keys"]
    check("API: with the bastion pinned the scan also returns the target key",
          [k["role"] for k in keys] == ["bastion", "target"] and keys[0]["matches"] is True and keys[1]["fingerprint"] == tfp and keys[1]["matches"] is None)
    r = api.call("POST", f"/api/remote/hosts/{cid}/hostkey/pin", json={"role": "target", "fingerprint": tfp})
    check("API: pinning the target behind the bastion works", r.status_code == 200 and r.json()["host_key"]["fingerprint"] == tfp, r.text[:200])
    t = api.call("POST", f"/api/remote/hosts/{cid}/test").json()
    check("API: test connects through the bastion", t["ok"] is True and t["user"] == USER, json.dumps(t))
    assert env.echo is not None
    tun = api.call("POST", f"/api/remote/hosts/{cid}/tunnels", json={"remote_host": "127.0.0.1", "remote_port": env.echo.port}).json()
    check("API: a tunnel through the bastion carries traffic", echo_roundtrip(tun["local_port"], b"api-jump"))
    r = api.call("DELETE", f"/api/remote/hosts/{cid}/hostkey", params={"role": "bastion"})
    check("API: unpinning the bastion leaves the target pin", r.status_code == 200 and r.json()["bastion_host_key"] is None and r.json()["host_key"] is not None)
    t = api.call("POST", f"/api/remote/hosts/{cid}/test").json()
    check("API: test with an unpinned bastion fails as key_unpinned and says bastion", t["ok"] is False and t["code"] == "key_unpinned" and "bastion" in t["detail"], json.dumps(t))
    r = api.call("DELETE", f"/api/clouds/{cid}")
    check("API: deleting the host closes its tunnels", r.status_code == 200 and not port_open(tun["local_port"]))
    env.api_ids.remove(cid)


@guarded("api tofu and address change")
def phase_api_tofu(env: Env) -> None:
    api = Api()
    name = PREFIX + "api-tofu"
    values = {"host": "127.0.0.1", "port": PORT, "username": USER, "auth_method": "key", "private_key": env.client_pem, "trust_on_first_use": True}
    r = api.call("POST", "/api/clouds", json={"name": name, "provider": "custom", "values": values, "verify": True})
    if not check("API: a trust-on-first-use host is created", r.status_code == 200, f"{r.status_code} {r.text[:300]}"):
        return
    cid = r.json()["id"]
    env.api_ids.append(cid)
    host = api.call("GET", f"/api/remote/hosts/{cid}").json()
    check("API: a tofu host without a pin is not reported as key_unpinned", host["state"] == "unknown" and host["trust_on_first_use"] is True and host["capabilities"]["ready"] is True,
          host["state"])
    t = api.call("POST", f"/api/remote/hosts/{cid}/test").json()
    host = api.call("GET", f"/api/remote/hosts/{cid}").json()
    check("API: the first test pins the key (mode tofu, pinned by system) and connects",
          t["ok"] is True and host["host_key"] is not None and host["host_key"]["mode"] == "tofu" and host["host_key"]["pinned_by"] == "system", json.dumps(t))
    r = api.call("PUT", f"/api/clouds/{cid}", json={"values": {"port": CLOSED_PORT}, "verify": False})
    host = api.call("GET", f"/api/remote/hosts/{cid}").json()
    check("API: changing the address clears the pinned key and the state", r.status_code == 200 and host["host_key"] is None and host["state"] == "unknown", f"{r.status_code} {r.text[:200]}")
    items = api.call("GET", "/api/settings/audit", params={"q": name, "limit": 200}).json()["items"]
    pins = [i for i in items if i["action"] == "host.pin" and (i["details"] or {}).get("mode") == "tofu"]
    unpins = [i for i in items if i["action"] == "host.unpin" and (i["details"] or {}).get("reason") == "address changed"]
    check("API: audit records the tofu pin and the address-change unpin", len(pins) == 1 and len(unpins) == 1, f"{len(pins)} pins, {len(unpins)} unpins")
    r = api.call("DELETE", f"/api/clouds/{cid}")
    check("API: the tofu host is deleted", r.status_code == 200)
    env.api_ids.remove(cid)



def main() -> int:
    env = Env()
    try:
        env.echo = Echo()
        main_sshd = env.sshd(PORT, "main")
        cid = phase_target(env, main_sshd)
        phase_failures(env, main_sshd)
        phase_bastion(env)
        phase_rogue(env)
        phase_api(env, main_sshd)
        phase_api_bastion(env)
        phase_api_tofu(env)
        if cid:
            phase_key_change(env, main_sshd, cid)
    finally:
        api = Api()
        for cid in list(env.api_ids):
            try:
                api.call("DELETE", f"/api/clouds/{cid}")
            except Exception:  # noqa: BLE001
                pass
        env.cleanup()
        leftovers = [p for p in (PORT, BASTION_PORT, BEHIND_PORT, ROGUE_PORT, NOFWD_PORT) if port_open(p)]
        check("cleanup: every test port is closed again", not leftovers, str(leftovers))
        check("cleanup: the temp dir is gone", not env.root.exists())
        remaining = [c["name"] for c in store.list_connections("custom") if c["name"].startswith(PREFIX)]
        check("cleanup: no test connections are left in the store", not remaining, str(remaining))
    failed = [n for ok, n in results if not ok]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed")
    for n in failed:
        print(f"  FAILED: {n}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
