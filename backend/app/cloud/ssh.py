# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SSH client for Lakehouse hosts: pinned host keys, jump hosts, streaming exec, SFTP, pooled sessions and port forwards.

Trust model
-----------
Every connection verifies the server's host key against the key pinned in the store (app.stores.cloud host_keys, one
pin for the target and one for the bastion) BEFORE any credential is sent: the key exchange finishes, the presented
key is compared by its blob, and only then does authentication start. An unpinned key raises HostKeyUnpinned (or is
pinned on first use when the connection has trust_on_first_use enabled), a different key raises HostKeyChanged and is
never written back to the store. `scan_host_key` performs the key exchange only and never authenticates.

Secrets (private keys, passphrases, passwords) live in memory only, never in logs, and are scrubbed from every error
message with app.cloud.vault.redact.
"""
import base64
import codecs
import fnmatch
import hashlib
import logging
import os
import posixpath
import re
import select
import secrets as pysecrets
import shlex
import socket
import stat as statmod
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

import paramiko

from app import netsafe
from app.cloud import keys as keymod
from app.cloud.vault import redact
from app.stores import cloud as store
from app.stores.settings import Invalid, NotFound

log = logging.getLogger("lakehouse.ssh")

CONNECT_TIMEOUT = 10.0
KEEPALIVE_SECONDS = 30
CANCEL_GRACE_SECONDS = 8.0
OUTPUT_CAP = 1 << 20
_POLL = 0.25
_ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


# ---------------------------------------------------------------- errors and data

class SSHError(Exception):
    """A failed SSH operation. `code`: unreachable | auth_failed | key_unpinned | key_changed | timeout | channel | bastion | key_invalid."""

    def __init__(self, message: str, code: str = "channel"):
        super().__init__(message)
        self.code = code


class HostKeyUnpinned(SSHError):
    def __init__(self, key_type: str, fingerprint: str, role: str = "target"):
        who = "the bastion" if role == "bastion" else "the host"
        super().__init__(f"The host key of {who} ({key_type} {fingerprint}) is not pinned. Verify this fingerprint with the host's owner or "
                         "provider console, pin it, then connect.", "key_unpinned")
        self.key_type, self.fingerprint, self.role = key_type, fingerprint, role


class HostKeyChanged(SSHError):
    def __init__(self, pinned: str, presented: str, role: str = "target"):
        who = "the bastion" if role == "bastion" else "the host"
        super().__init__(f"HOST KEY CHANGED for {who}: pinned {pinned} but the server presented {presented}. The connection was refused and "
                         "no credentials were sent. Either the machine was rebuilt or reinstalled, or someone is intercepting the connection. "
                         "If you know it was rebuilt, verify the new fingerprint out of band and re-pin it.", "key_changed")
        self.pinned, self.presented, self.role = pinned, presented, role


@dataclass(frozen=True)
class Endpoint:
    host: str
    port: int
    user: str
    password: str | None = field(default=None, repr=False)
    private_key: str | None = field(default=None, repr=False)
    passphrase: str | None = field(default=None, repr=False)

    @property
    def label(self) -> str:
        return f"{self.user}@{self.host}:{self.port}" if self.user else f"{self.host}:{self.port}"

    def secrets(self) -> dict[str, str]:
        return {k: v for k, v in (("password", self.password), ("private_key", self.private_key), ("passphrase", self.passphrase)) if v}


@dataclass(frozen=True)
class Target:
    connection_id: str
    name: str
    endpoint: Endpoint
    bastion: Endpoint | None
    tofu: bool

    def secrets(self) -> dict[str, str]:
        out = dict(self.endpoint.secrets())
        if self.bastion:
            out.update({"bastion_" + k: v for k, v in self.bastion.secrets().items()})
        return out


@dataclass
class HostKeyInfo:
    type: str
    fingerprint: str  # "SHA256:<unpadded base64>", what `ssh-keygen -lf` prints
    openssh: str  # "ssh-ed25519 AAAA..."


@dataclass
class ExecResult:
    code: int  # remote exit status; 130 cancelled, 124 timed out, -1 when the remote reported death by signal without a status
    output: str  # combined stdout+stderr, capped to the last 1 MiB


def fingerprint_of(key: paramiko.PKey) -> str:
    return "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")


def _info(key: paramiko.PKey) -> HostKeyInfo:
    return HostKeyInfo(key.get_name(), fingerprint_of(key), f"{key.get_name()} {key.get_base64()}")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- targets

def endpoints_from_values(values: dict[str, Any]) -> tuple[Endpoint, Endpoint | None, bool]:
    """(target, bastion, trust_on_first_use) from the flat custom-provider values (config + secrets). Structural checks only."""
    host = str(values.get("host") or "").strip()
    user = str(values.get("username") or "").strip()
    if not host:
        raise ValueError("Host is required")
    if not user:
        raise ValueError("Username is required")
    try:
        port = int(values.get("port") or 22)
    except (TypeError, ValueError) as e:
        raise ValueError("Port must be a number") from e
    if not 1 <= port <= 65535:
        raise ValueError("Port must be between 1 and 65535")
    method = values.get("auth_method") or "key"
    if method not in ("key", "password"):
        raise ValueError("Authentication method must be key or password")
    if method == "key":
        target = Endpoint(host, port, user, None, values.get("private_key") or None, values.get("passphrase") or None)
        if not target.private_key:
            raise ValueError("A private key is required for key authentication")
    else:
        target = Endpoint(host, port, user, values.get("password") or None, None, None)
        if not target.password:
            raise ValueError("A password is required for password authentication")
    bastion = None
    bhost = str(values.get("bastion_host") or "").strip()
    if bhost:
        buser = str(values.get("bastion_username") or "").strip()
        if not buser:
            raise ValueError("Bastion username is required when a bastion host is set")
        try:
            bport = int(values.get("bastion_port") or 22)
        except (TypeError, ValueError) as e:
            raise ValueError("Bastion port must be a number") from e
        if not 1 <= bport <= 65535:
            raise ValueError("Bastion port must be between 1 and 65535")
        bastion = Endpoint(bhost, bport, buser, values.get("bastion_password") or None, values.get("bastion_private_key") or None,
                           values.get("bastion_passphrase") or None)
        if not (bastion.private_key or bastion.password):
            raise ValueError("The bastion needs a private key or a password")
    elif any(values.get(k) for k in ("bastion_username", "bastion_private_key", "bastion_password", "bastion_passphrase")):
        raise ValueError("Bastion credentials are set but the bastion host is empty")
    tofu = values.get("trust_on_first_use") in (True, "true", "True", 1)
    return target, bastion, tofu


def target_for(connection_id: str) -> Target:
    conn = store.get_connection(connection_id)
    if conn["provider"] != "custom":
        raise Invalid(f"connection '{conn['name']}' is a cloud account, not an SSH host")
    try:
        target, bastion, tofu = endpoints_from_values({**conn["config"], **store.secret_values(connection_id)})
    except ValueError as e:
        raise Invalid(f"host '{conn['name']}' is not fully configured: {e}") from e
    return Target(connection_id, conn["name"], target, bastion, tofu)


# ---------------------------------------------------------------- connecting

def _stage(role: str, err: SSHError) -> SSHError:
    """Failures while reaching or logging in to the bastion are reported with code 'bastion'; host key outcomes keep their own code."""
    if role == "bastion" and err.code in ("unreachable", "timeout", "auth_failed", "key_invalid", "channel"):
        out = SSHError(f"Bastion: {err}", "bastion")
        out.__cause__ = err.__cause__
        return out
    return err


def _dial(ep: Endpoint, timeout: float, role: str) -> socket.socket:
    try:
        sock = netsafe.connect(ep.host, ep.port, timeout, allow_private=True)  # LAN hosts are the norm; metadata and link-local addresses are not
    except netsafe.Unresolvable as e:
        raise _stage(role, SSHError(f"Cannot resolve {ep.host}", "unreachable")) from e
    except netsafe.UnsafeTarget as e:
        raise _stage(role, SSHError(str(e), "unreachable")) from e
    except (TimeoutError, socket.timeout) as e:
        raise _stage(role, SSHError(f"Timed out after {timeout:g}s connecting to {ep.host}:{ep.port}. The host is down, a firewall drops the "
                                    "traffic, or the address is wrong.", "unreachable")) from e
    except ConnectionRefusedError as e:
        raise _stage(role, SSHError(f"Connection refused by {ep.host}:{ep.port}. Nothing is listening there: check that sshd is running "
                                    "and the port is right.", "unreachable")) from e
    except OSError as e:
        raise _stage(role, SSHError(f"Cannot reach {ep.host}:{ep.port}: {e.strerror or e}", "unreachable")) from e
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return sock


def _algorithms(key_type: str) -> list[str]:
    return ["rsa-sha2-512", "rsa-sha2-256", "ssh-rsa"] if key_type == "ssh-rsa" else [key_type]


def _handshake(sock: Any, ep: Endpoint, timeout: float, role: str, prefer_type: str | None = None) -> paramiko.Transport:
    """SSH transport after key exchange only: the server key is known, nothing has been authenticated."""
    t = paramiko.Transport(sock)
    t.banner_timeout = timeout
    t.set_keepalive(KEEPALIVE_SECONDS)
    if prefer_type:
        opts = t.get_security_options()
        current = list(opts.key_types)
        first = [a for a in _algorithms(prefer_type) if a in current]
        if first:
            opts.key_types = first + [a for a in current if a not in first]
    try:
        t.start_client(timeout=timeout)
    except (paramiko.SSHException, EOFError, OSError) as e:
        t.close()
        raise _stage(role, SSHError(f"Reached {ep.host}:{ep.port} but the SSH handshake failed: {e}. Is this really an SSH server?",
                                    "unreachable")) from e
    return t


def _pin_check(target: Target, role: str, tofu: bool) -> Callable[[paramiko.PKey], None]:
    def check(key: paramiko.PKey) -> None:
        info = _info(key)
        pin = store.get_host_key(target.connection_id, role)
        if pin is None:
            if not tofu:
                raise HostKeyUnpinned(info.type, info.fingerprint, role)
            store.pin_host_key(target.connection_id, role, info.type, info.fingerprint, info.openssh, "tofu", "system")
            log.info("pinned %s host key of %s on first use: %s", role, target.name, info.fingerprint)
            return
        pinned_blob = (pin["public_key"].split() + ["", ""])[1]
        if pinned_blob != key.get_base64():
            raise HostKeyChanged(pin["fingerprint"], info.fingerprint, role)
    return check


def _authenticate(t: paramiko.Transport, ep: Endpoint, role: str) -> None:
    methods: list[str] = []
    if ep.private_key:
        methods.append("key")
    if ep.password:
        methods.append("password")
    if not methods:
        raise _stage(role, SSHError(f"No credentials are configured for {ep.label}", "auth_failed"))
    last: SSHError | None = None
    for method in methods:
        if method == "key":
            try:
                pkey = keymod.load_private_key(ep.private_key or "", ep.passphrase)
            except keymod.InvalidKey as e:
                raise _stage(role, SSHError(f"The private key for {ep.label} cannot be used: {e}", "key_invalid")) from e
            how = f"a private key ({pkey.get_name()} {fingerprint_of(pkey)})"
        else:
            pkey = None
            how = "a password"
        try:
            if pkey is not None:
                t.auth_publickey(ep.user, pkey)
            else:
                _auth_password(t, ep)
            if t.is_authenticated():
                return
        except paramiko.BadAuthenticationType as e:
            last = SSHError(f"The server refused {how} for {ep.label}: it only accepts {', '.join(e.allowed_types) or 'nothing we offer'}.", "auth_failed")
        except paramiko.AuthenticationException:
            hint = ("Check that the matching public key is in the user's ~/.ssh/authorized_keys, the user name is right and the account is not locked."
                    if method == "key" else
                    "Check the password and that the server allows password login (sshd PasswordAuthentication yes).")
            last = SSHError(f"Authentication failed for {ep.label} using {how}. {hint}", "auth_failed")
        except (paramiko.SSHException, EOFError, OSError) as e:
            raise _stage(role, SSHError(f"The SSH session to {ep.label} broke during authentication: {e}", "channel")) from e
    raise _stage(role, last or SSHError(f"Authentication failed for {ep.label}", "auth_failed"))


def _auth_password(t: paramiko.Transport, ep: Endpoint) -> None:
    try:
        t.auth_password(ep.user, ep.password or "")
    except paramiko.BadAuthenticationType as e:
        if "keyboard-interactive" not in e.allowed_types:
            raise
        # Many VPS images only offer the password through keyboard-interactive.
        t.auth_interactive(ep.user, lambda title, instructions, prompts: [ep.password or "" for _ in prompts])


def _open_transport(ep: Endpoint, role: str, sock: Any, timeout: float, check: Callable[[paramiko.PKey], None],
                    prefer_type: str | None, authenticate: bool = True) -> paramiko.Transport:
    own_sock = sock is None
    if own_sock:
        sock = _dial(ep, timeout, role)
    try:
        t = _handshake(sock, ep, timeout, role, prefer_type)
    except BaseException:
        if own_sock:
            sock.close()
        raise
    try:
        key = t.get_remote_server_key()
        check(key)  # before any credential leaves this process
        if authenticate:
            _authenticate(t, ep, role)
    except BaseException:
        t.close()
        raise
    return t


def scan_host_key(endpoint: Endpoint, bastion: Endpoint | None = None, timeout: float = 10, bastion_pin: HostKeyInfo | None = None) -> HostKeyInfo:
    """The host key `endpoint` presents. Key exchange only: no credential is ever sent to an unverified host.

    With a bastion the target can only be reached by logging in to the bastion, so the bastion must be pinned:
    pass `bastion_pin` (its pinned key). Without it HostKeyUnpinned(role="bastion") is raised carrying the bastion's
    key so it can be pinned first; scan the bastion itself with `scan_host_key(bastion)`.
    """
    def scan(ep: Endpoint, sock: Any, role: str) -> HostKeyInfo:
        t = _handshake(sock, ep, timeout, role)
        try:
            return _info(t.get_remote_server_key())
        finally:
            t.close()

    try:
        if bastion is None:
            sock = _dial(endpoint, timeout, "target")
            try:
                return scan(endpoint, sock, "target")
            finally:
                sock.close()
        bsock = _dial(bastion, timeout, "bastion")
        try:
            if bastion_pin is None:
                seen = scan(bastion, bsock, "bastion")
                raise HostKeyUnpinned(seen.type, seen.fingerprint, "bastion")
        finally:
            if bastion_pin is None:
                bsock.close()

        def check(key: paramiko.PKey) -> None:
            seen = _info(key)
            if seen.openssh.split()[1] != bastion_pin.openssh.split()[1]:
                raise HostKeyChanged(bastion_pin.fingerprint, seen.fingerprint, "bastion")

        try:
            bt = _open_transport(bastion, "bastion", bsock, timeout, check, bastion_pin.type)
        except BaseException:
            bsock.close()
            raise
        try:
            chan = _forward_channel(bt, endpoint.host, endpoint.port, timeout, bastion)
            try:
                return scan(endpoint, chan, "target")
            finally:
                chan.close()
        finally:
            bt.close()
    except SSHError:
        raise
    except Exception as e:  # noqa: BLE001 - nothing may escape as a raw library error
        secrets = {**endpoint.secrets(), **(bastion.secrets() if bastion else {})}
        raise SSHError(redact(f"{type(e).__name__}: {e}", secrets), "unreachable") from e


def _forward_channel(bt: paramiko.Transport, host: str, port: int, timeout: float, bastion: Endpoint) -> paramiko.Channel:
    try:
        return bt.open_channel("direct-tcpip", (host, port), ("127.0.0.1", 0), timeout=timeout)
    except paramiko.ChannelException as e:
        reason = e.args[1] if len(e.args) > 1 else str(e)
        raise SSHError(f"Bastion {bastion.label} could not open a connection to {host}:{port}: {reason}. Check the target address, that it "
                       "listens there, and that the bastion sshd allows TCP forwarding.", "bastion") from e
    except (paramiko.SSHException, EOFError, OSError) as e:
        raise SSHError(f"Bastion {bastion.label} failed to open a forwarding channel to {host}:{port}: {e}", "bastion") from e


def connect(target: Target, tofu: bool | None = None, timeout: float = CONNECT_TIMEOUT) -> "Session":
    """A fresh, unpooled session (the caller closes it). Most callers want `session()`."""
    allow_tofu = target.tofu if tofu is None else tofu
    secrets = target.secrets()
    upstream: list[paramiko.Transport] = []
    try:
        sock: Any = None
        if target.bastion:
            bpin = store.get_host_key(target.connection_id, "bastion")
            bt = _open_transport(target.bastion, "bastion", None, timeout, _pin_check(target, "bastion", allow_tofu),
                                 bpin["key_type"] if bpin else None)
            upstream.append(bt)
            sock = _forward_channel(bt, target.endpoint.host, target.endpoint.port, timeout, target.bastion)
        pin = store.get_host_key(target.connection_id, "target")
        t = _open_transport(target.endpoint, "target", sock, timeout, _pin_check(target, "target", allow_tofu), pin["key_type"] if pin else None)
        return Session(target, t, upstream)
    except SSHError as e:
        for u in upstream:
            u.close()
        e.args = (redact(str(e), secrets),)
        raise
    except Exception as e:  # noqa: BLE001
        for u in upstream:
            u.close()
        raise SSHError(redact(f"{type(e).__name__}: {e}", secrets), "channel") from e


# ---------------------------------------------------------------- session

class Session:
    """One live SSH connection (optionally through a bastion) with 30 s keepalives. Safe to use from several threads."""

    def __init__(self, target: Target, transport: paramiko.Transport, upstream: list[paramiko.Transport]):
        self.target = target
        self.connection_id = target.connection_id
        self._t = transport
        self._upstream = upstream
        self._closed = False
        self._secrets = target.secrets()
        self.connected_at = _now()

    @property
    def alive(self) -> bool:
        return (not self._closed and self._t.is_active() and self._t.is_authenticated()
                and all(u.is_active() for u in self._upstream))

    def close(self) -> None:
        self._closed = True
        for t in (self._t, *self._upstream):
            try:
                t.close()
            except Exception:  # noqa: BLE001 - closing a dead transport must never raise
                pass

    def _fail(self, message: str, code: str = "channel") -> SSHError:
        return SSHError(redact(message, self._secrets), code)

    def _channel(self) -> paramiko.Channel:
        if not self.alive:
            raise self._fail(f"The SSH session to {self.target.endpoint.label} is closed")
        try:
            return self._t.open_session(timeout=CONNECT_TIMEOUT)
        except (paramiko.SSHException, EOFError, OSError) as e:
            raise self._fail(f"Could not open a channel on {self.target.endpoint.label}: {e}") from e

    def open_forward(self, remote_host: str, remote_port: int, origin: tuple[str, int] = ("127.0.0.1", 0)) -> paramiko.Channel:
        if not self.alive:
            raise self._fail(f"The SSH session to {self.target.endpoint.label} is closed")
        try:
            return self._t.open_channel("direct-tcpip", (remote_host, remote_port), origin, timeout=CONNECT_TIMEOUT)
        except paramiko.ChannelException as e:
            reason = e.args[1] if len(e.args) > 1 else str(e)
            raise self._fail(f"{self.target.endpoint.host} could not open a connection to {remote_host}:{remote_port}: {reason}") from e
        except (paramiko.SSHException, EOFError, OSError) as e:
            raise self._fail(f"Could not open a forwarding channel to {remote_host}:{remote_port}: {e}") from e

    # ------------------------------------------------------------ exec

    def run(self, command: str, timeout: float = 60) -> ExecResult:
        """Run a command, capture stdout+stderr, no pty. Code 124 when `timeout` elapses (the channel is closed)."""
        return self._exec(command, use_pty=False, on_line=None, cancel=None, timeout=timeout, env=None, stdin=None)

    def exec(self, command: str, *, on_line: Callable[[str], None] | None = None, cancel: threading.Event | None = None,
             timeout: float | None = None, env: dict[str, str] | None = None, stdin: bytes | None = None) -> ExecResult:
        """Run a command with streaming output.

        Runs under a pty (so remote tools line-buffer) unless `stdin` is given: stdin data is sent and then EOF, and
        a pty would echo it into the output, so that mode runs without a pty and `cancel` can only close the channel.
        `cancel.set()` sends ^C and, if the command is still running after 8 s, closes the channel; the result code is 130.
        A timeout does the same and returns 124. `env` values are exported in the command line and are therefore visible
        in the remote process list: pass secrets through `stdin`.
        """
        return self._exec(command, use_pty=stdin is None, on_line=on_line, cancel=cancel, timeout=timeout, env=env, stdin=stdin)

    def _exec(self, command: str, *, use_pty: bool, on_line: Callable[[str], None] | None, cancel: threading.Event | None,
              timeout: float | None, env: dict[str, str] | None, stdin: bytes | None) -> ExecResult:
        if env:
            exports = []
            for k, v in env.items():
                if not _ENV_KEY.match(k):
                    raise ValueError(f"invalid environment variable name: {k!r}")
                exports.append(f"export {k}={shlex.quote(str(v))}; ")
            command = "".join(exports) + command
        if cancel is not None and cancel.is_set():
            return ExecResult(130, "")
        chan = self._channel()
        collected: deque[str] = deque()
        size = 0
        reason: str | None = None
        try:
            try:
                if use_pty:
                    chan.get_pty(term="dumb", width=240, height=50)
                else:
                    chan.set_combine_stderr(True)
                chan.exec_command(command)
                if stdin is not None:
                    chan.sendall(stdin)
                    chan.shutdown_write()
            except (paramiko.SSHException, EOFError, OSError) as e:
                raise self._fail(f"Could not start the command on {self.target.endpoint.label}: {e}") from e
            chan.settimeout(_POLL)
            decoder = codecs.getincrementaldecoder("utf-8")("replace")
            pending = ""
            deadline = time.monotonic() + timeout if timeout else None
            signalled_at = 0.0

            def emit(raw: str) -> None:
                nonlocal size
                line = raw.rstrip("\r").rsplit("\r", 1)[-1]
                if len(line) > OUTPUT_CAP:
                    line = line[-OUTPUT_CAP:]
                collected.append(line)
                size += len(line) + 1
                while size > OUTPUT_CAP and len(collected) > 1:
                    size -= len(collected.popleft()) + 1
                if on_line is not None:
                    on_line(line)

            while True:
                now = time.monotonic()
                if reason is None:
                    if cancel is not None and cancel.is_set():
                        reason = "cancelled"
                    elif deadline is not None and now >= deadline:
                        reason = "timeout"
                    if reason:
                        if not use_pty:
                            break  # without a tty there is no ^C: closing the channel is the only stop
                        try:
                            chan.send(b"\x03")
                        except (paramiko.SSHException, OSError):
                            break
                        signalled_at = now
                elif now - signalled_at >= CANCEL_GRACE_SECONDS:
                    break
                try:
                    data = chan.recv(65536)
                except socket.timeout:
                    continue
                if not data:
                    break
                pending += decoder.decode(data)
                if "\n" in pending:
                    *lines, pending = pending.split("\n")
                    for line in lines:
                        emit(line)
            pending += decoder.decode(b"", final=True)
            if pending:
                emit(pending)

            if reason == "cancelled":
                code = 130
            elif reason == "timeout":
                code = 124
            else:
                chan.status_event.wait(10)
                code = chan.exit_status if chan.status_event.is_set() else -1
            return ExecResult(code, "\n".join(collected))
        finally:
            try:
                chan.close()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------ sftp

    @contextmanager
    def _sftp(self, what: str) -> Iterator[paramiko.SFTPClient]:
        if not self.alive:
            raise self._fail(f"The SSH session to {self.target.endpoint.label} is closed")
        try:
            sftp = paramiko.SFTPClient.from_transport(self._t)
        except (paramiko.SSHException, EOFError, OSError) as e:
            raise self._fail(f"Could not start SFTP on {self.target.endpoint.label}: {e}") from e
        if sftp is None:
            raise self._fail(f"The server at {self.target.endpoint.label} refused the SFTP subsystem (is sftp enabled in sshd_config?)")
        try:
            yield sftp
        except SSHError:
            raise
        except (OSError, EOFError, paramiko.SSHException) as e:
            raise self._fail(f"SFTP {what} failed: {e}") from e
        finally:
            try:
                sftp.close()
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _abs(sftp: paramiko.SFTPClient, path: str) -> str:
        if path == "~" or path.startswith("~/"):
            return posixpath.join(sftp.normalize("."), path[2:]) if path != "~" else sftp.normalize(".")
        return path

    @staticmethod
    def _mkdir_p(sftp: paramiko.SFTPClient, directory: str, known: set[str]) -> None:
        if directory in known or directory in ("", "/", "."):
            return
        try:
            st = sftp.stat(directory)
        except FileNotFoundError:
            Session._mkdir_p(sftp, posixpath.dirname(directory), known)
            try:
                sftp.mkdir(directory)
            except OSError:
                if not statmod.S_ISDIR(sftp.stat(directory).st_mode or 0):  # lost a race with another writer: fine if it is a directory now
                    raise
        else:
            if not statmod.S_ISDIR(st.st_mode or 0):
                raise OSError(f"{directory} exists and is not a directory")
        known.add(directory)

    @staticmethod
    def _write(sftp: paramiko.SFTPClient, source: bytes | Path, remote: str, mode: int, mtime: int | None, known: set[str]) -> None:
        """Atomic upload: write a private temp file next to the target, set mode and mtime, rename over the target."""
        Session._mkdir_p(sftp, posixpath.dirname(remote), known)
        tmp = f"{remote}.lh-{pysecrets.token_hex(4)}.tmp"
        try:
            with sftp.open(tmp, "wb") as f:
                f.chmod(0o600)  # owner only while the content is still arriving
                f.set_pipelined(True)
                if isinstance(source, bytes):
                    for i in range(0, len(source), 1 << 18):
                        f.write(source[i:i + (1 << 18)])
                else:
                    with source.open("rb") as src:
                        while chunk := src.read(1 << 18):
                            f.write(chunk)
            sftp.chmod(tmp, mode)
            if mtime is not None:
                sftp.utime(tmp, (mtime, mtime))
            try:
                sftp.posix_rename(tmp, remote)
            except OSError:
                try:
                    sftp.remove(remote)
                except OSError:
                    pass
                sftp.rename(tmp, remote)
        except BaseException:
            try:
                sftp.remove(tmp)
            except Exception:  # noqa: BLE001
                pass
            raise

    def put_bytes(self, data: bytes, remote_path: str, mode: int = 0o644) -> None:
        """Upload `data` to `remote_path` (`~/` expands to the login directory), creating parent directories."""
        with self._sftp(f"upload to {remote_path}") as sftp:
            self._write(sftp, data, self._abs(sftp, remote_path), mode, None, set())

    def put_file(self, local: Path, remote_path: str, mode: int | None = None) -> None:
        local = Path(local)
        st = local.stat()
        with self._sftp(f"upload of {local.name} to {remote_path}") as sftp:
            self._write(sftp, local, self._abs(sftp, remote_path), statmod.S_IMODE(st.st_mode) if mode is None else mode, int(st.st_mtime), set())

    def sync_dir(self, local: Path, remote_dir: str, exclude: Iterable[str] = (), on_line: Callable[[str], None] | None = None) -> int:
        """Upload files under `local` whose size or mtime differ from the remote copy; returns how many were uploaded.
        `exclude` holds directory/file names (fnmatch patterns allowed) skipped at any depth. Remote extras are kept."""
        local = Path(local)
        if not local.is_dir():
            raise ValueError(f"{local} is not a directory")
        patterns = list(exclude)
        known: set[str] = set()
        uploaded = unchanged = 0
        with self._sftp(f"sync of {local.name} to {remote_dir}") as sftp:
            base = self._abs(sftp, remote_dir).rstrip("/") or "/"
            for root, dirs, files in os.walk(local, topdown=True):
                dirs[:] = sorted(d for d in dirs if not any(fnmatch.fnmatch(d, p) for p in patterns))
                rel_root = Path(root).relative_to(local).as_posix()
                for name in sorted(files):
                    if any(fnmatch.fnmatch(name, p) for p in patterns):
                        continue
                    src = Path(root) / name
                    try:
                        st = src.stat()
                    except OSError:
                        continue  # dangling symlink or file removed during the walk
                    if not statmod.S_ISREG(st.st_mode):
                        continue
                    rel = name if rel_root == "." else f"{rel_root}/{name}"
                    remote = f"{base}/{rel}"
                    mtime = int(st.st_mtime)
                    try:
                        rst = sftp.stat(remote)
                        if rst.st_size == st.st_size and int(rst.st_mtime or 0) == mtime:
                            unchanged += 1
                            continue
                    except FileNotFoundError:
                        pass
                    self._write(sftp, src, remote, statmod.S_IMODE(st.st_mode), mtime, known)
                    uploaded += 1
                    if on_line:
                        on_line(f"uploaded {rel}")
        if on_line:
            on_line(f"sync complete: {uploaded} uploaded, {unchanged} unchanged")
        return uploaded

    # ------------------------------------------------------------ forwarding

    def forward(self, remote_host: str, remote_port: int, purpose: str = "manual") -> "Tunnel":
        return open_tunnel(self.connection_id, remote_host, remote_port, purpose)


# ---------------------------------------------------------------- tunnels

class Tunnel:
    """A local port forward: 127.0.0.1:<ephemeral> -> remote_host:remote_port through the host's SSH session.

    Each accepted connection opens its channel on the CURRENT pooled session, so the tunnel survives SSH reconnects.
    """

    def __init__(self, connection_id: str, remote_host: str, remote_port: int, purpose: str):
        self.id = "t_" + pysecrets.token_hex(3)
        self.connection_id = connection_id
        self.remote_host = remote_host
        self.remote_port = remote_port
        self.purpose = purpose
        self.opened_at = _now()
        self.connections = 0
        self.last_error: str | None = None
        self._closed = threading.Event()
        self._lock = threading.Lock()
        self._live: set[Any] = set()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(64)
        srv.settimeout(0.5)
        self._srv = srv
        self.local_port: int = srv.getsockname()[1]
        threading.Thread(target=self._accept_loop, name=f"tunnel-{self.id}", daemon=True).start()

    @property
    def open(self) -> bool:
        return not self._closed.is_set()

    def _accept_loop(self) -> None:
        while not self._closed.is_set():
            try:
                client, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._serve, args=(client,), name=f"tunnel-{self.id}-conn", daemon=True).start()

    def _serve(self, client: socket.socket) -> None:
        chan = None
        try:
            client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            chan = session(self.connection_id).open_forward(self.remote_host, self.remote_port)
            with self._lock:
                self.connections += 1
                self.last_error = None
                self._live.update((client, chan))
            self._pump(client, chan)
        except SSHError as e:
            self.last_error = str(e)
            log.warning("tunnel %s to %s:%s: %s", self.id, self.remote_host, self.remote_port, e.code)
        except Exception as e:  # noqa: BLE001 - a daemon thread must never die with a traceback; the reason is kept for health checks
            self.last_error = f"{type(e).__name__}: {e}"
        finally:
            for s in (client, chan):
                if s is not None:
                    with self._lock:
                        self._live.discard(s)
                    try:
                        s.close()
                    except Exception:  # noqa: BLE001
                        pass

    def _pump(self, client: socket.socket, chan: paramiko.Channel) -> None:
        client_open = True
        while not self._closed.is_set():
            readers: list[Any] = [chan] + ([client] if client_open else [])
            ready, _, _ = select.select(readers, [], [], 1.0)
            if chan in ready:
                data = chan.recv(65536)
                if not data:
                    try:
                        client.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    return
                client.sendall(data)
            if client_open and client in ready:
                data = client.recv(65536)
                if not data:
                    client_open = False
                    try:
                        chan.shutdown_write()
                    except (paramiko.SSHException, OSError):
                        return
                else:
                    chan.sendall(data)

    def close(self) -> None:
        self._closed.set()
        try:
            self._srv.close()
        except OSError:
            pass
        with self._lock:
            live = list(self._live)
            self._live.clear()
        for s in live:
            try:
                s.close()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------- pool and registry

_pool: dict[str, Session] = {}
_pool_lock = threading.Lock()
_conn_locks: dict[str, threading.Lock] = {}
_tunnels: dict[str, dict[str, Tunnel]] = {}
_tunnel_lock = threading.RLock()
_RETRY_CODES = ("unreachable", "timeout")
_BACKOFF = (0.5, 1.5)


def _lock_for(connection_id: str) -> threading.Lock:
    with _pool_lock:
        return _conn_locks.setdefault(connection_id, threading.Lock())


def pooled(connection_id: str) -> Session | None:
    """The live pooled session, or None. Never touches the network."""
    with _pool_lock:
        s = _pool.get(connection_id)
    return s if s is not None and s.alive else None


def session(connection_id: str, tofu: bool | None = None) -> Session:
    """The pooled session for a host, connecting if there is none or its transport died.

    A session that died is replaced with up to 3 connection attempts (0.5 s then 1.5 s backoff) for network-level
    failures; first connections, authentication and host key failures are reported immediately.
    """
    with _lock_for(connection_id):
        with _pool_lock:
            current = _pool.get(connection_id)
        if current is not None and current.alive:
            try:
                current._t.send_ignore()
                return current
            except (paramiko.SSHException, EOFError, OSError):
                pass
        if current is not None:
            current.close()
            with _pool_lock:
                _pool.pop(connection_id, None)
        target = target_for(connection_id)
        attempts = 3 if current is not None else 1
        for n in range(attempts):
            try:
                s = connect(target, tofu)
                break
            except SSHError as e:
                if e.code not in _RETRY_CODES or n == attempts - 1:
                    raise
                log.info("reconnect to %s failed (%s), retrying", target.name, e.code)
                time.sleep(_BACKOFF[n])
        with _pool_lock:
            _pool[connection_id] = s
        return s


def drop_sessions(connection_id: str | None = None) -> None:
    """Close pooled SSH sessions but keep tunnels: their next connection re-establishes the session."""
    with _pool_lock:
        ids = [connection_id] if connection_id else list(_pool)
        victims = [s for i in ids if (s := _pool.pop(i, None)) is not None]
    for s in victims:
        s.close()


def close_all(connection_id: str | None = None) -> None:
    """Close pooled sessions and tunnels of one host, or of every host."""
    with _tunnel_lock:
        ids = [connection_id] if connection_id else list(_tunnels)
        victims = [t for i in ids for t in _tunnels.pop(i, {}).values()]
    for t in victims:
        t.close()
    drop_sessions(connection_id)


def open_tunnel(connection_id: str, remote_host: str, remote_port: int, purpose: str = "manual") -> Tunnel:
    """Persistent local forward to remote_host:remote_port; reuses an identical open tunnel."""
    if not 1 <= int(remote_port) <= 65535:
        raise ValueError("remote port must be between 1 and 65535")
    session(connection_id)  # fail now with the real SSH reason instead of on the first client connection
    with _tunnel_lock:
        mine = _tunnels.setdefault(connection_id, {})
        for t in list(mine.values()):
            if not t.open:
                mine.pop(t.id, None)
            elif (t.remote_host, t.remote_port, t.purpose) == (remote_host, int(remote_port), purpose):
                return t
        t = Tunnel(connection_id, remote_host, int(remote_port), purpose)
        mine[t.id] = t
        return t


def tunnels(connection_id: str) -> list[Tunnel]:
    with _tunnel_lock:
        mine = _tunnels.get(connection_id, {})
        for t in [t for t in mine.values() if not t.open]:
            mine.pop(t.id, None)
        return list(mine.values())


def close_tunnel(connection_id: str, tunnel_id: str) -> None:
    with _tunnel_lock:
        t = _tunnels.get(connection_id, {}).pop(tunnel_id, None)
    if t is None:
        raise NotFound("tunnel not found")
    t.close()
