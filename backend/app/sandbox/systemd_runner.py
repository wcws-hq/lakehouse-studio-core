# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Client of the privileged sandbox helper (deploy/sandbox/lakehouse-sandbox-helper), the runner used on a Linux server where the helper is installed.

One connection to the helper's unix socket carries one request: a JSON line, then for `run` a stream of binary frames (1 byte tag, 4 byte big-endian length,
payload of at most 64 KiB). Server to client: 1 stdout, 2 stderr, 3 exit (JSON of `spec.Exit`, always last). Client to server: 1 stdin data, 2 stdin end,
3 kill (SIGKILL to the whole unit), 4 terminate (SIGTERM). The helper decides every unit property, user and path; this module only sends the `Spec`.

A `run` returns a `Handle` whose `stdin` and `stdout` are real file objects (pipes), fed and drained by two small threads, so callers read a kernel's output
with `readline()` exactly as they would from a child process. With `stderr="merge"` the helper's stderr frames land in the same `stdout` pipe.
"""
from __future__ import annotations

import json
import os
import signal
import socket
import struct
import subprocess
import threading
from typing import BinaryIO

from app.sandbox.spec import Exit, SandboxError, Spec

SOCKET_ENV = "LAKEHOUSE_SANDBOX_SOCKET"
DEFAULT_SOCKET = "/run/lakehouse-sandbox/helper.sock"
MAX_FRAME = 65536
MAX_REPLY = 1 << 20
CONNECT_TIMEOUT = 5.0
PING_TIMEOUT = 30.0  # the helper probes the host when its cached answer is older than 30 s
REQUEST_TIMEOUT = 20.0

T_STDOUT, T_STDERR, T_EXIT = 1, 2, 3
C_STDIN, C_STDIN_EOF, C_KILL, C_TERMINATE = 1, 2, 3, 4


class HelperError(SandboxError):
    """The helper answered with an error. `code` is invalid, forbidden, unavailable, busy or failed; `str(e)` is its plain sentence."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class FrameError(SandboxError):
    pass


def socket_path() -> str:
    return os.environ.get(SOCKET_ENV) or DEFAULT_SOCKET


def encode_frame(tag: int, payload: bytes = b"") -> bytes:
    if len(payload) > MAX_FRAME:
        raise FrameError(f"a frame payload is at most {MAX_FRAME} bytes")
    return struct.pack(">BI", tag, len(payload)) + payload


class FrameReader:
    """Incremental decoder: feed bytes, take whole frames out. An announced length above MAX_FRAME is refused before any payload is buffered, and
    `pending()` is non-zero when the stream ended in the middle of a frame."""

    def __init__(self, initial: bytes = b"") -> None:
        self._buf = bytearray(initial)

    def feed(self, data: bytes) -> None:
        self._buf += data

    def next(self) -> tuple[int, bytes] | None:
        if len(self._buf) < 5:
            return None
        tag, length = struct.unpack(">BI", bytes(self._buf[:5]))
        if length > MAX_FRAME:
            raise FrameError(f"a frame announces {length} bytes; the limit is {MAX_FRAME}")
        if len(self._buf) < 5 + length:
            return None
        payload = bytes(self._buf[5:5 + length])
        del self._buf[:5 + length]
        return tag, payload

    def pending(self) -> int:
        return len(self._buf)


def _connect(timeout: float) -> socket.socket:
    path = socket_path()
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(path)
    except FileNotFoundError:
        sock.close()
        raise SandboxError("The sandbox helper is not installed on this machine (its socket does not exist).") from None
    except (ConnectionRefusedError, PermissionError) as e:
        sock.close()
        raise SandboxError(f"The sandbox helper does not accept connections ({e.strerror}). Check `systemctl status lakehouse-sandbox.socket` and that the "
                           "platform's service account is the owner of the socket.") from None
    except OSError as e:
        sock.close()
        raise SandboxError(f"The sandbox helper could not be reached: {e.strerror or type(e).__name__}.") from None
    return sock


def _read_line(sock: socket.socket) -> tuple[bytes, bytes]:
    buf = b""
    while b"\n" not in buf:
        if len(buf) > MAX_REPLY:
            raise SandboxError("The sandbox helper sent an answer that is too large.")
        try:
            chunk = sock.recv(MAX_FRAME)
        except socket.timeout:
            raise SandboxError("The sandbox helper did not answer in time.") from None
        except OSError as e:
            raise SandboxError(f"The sandbox helper connection failed: {e.strerror or type(e).__name__}.") from None
        if not chunk:
            raise SandboxError("The sandbox helper closed the connection without answering.")
        buf += chunk
    line, _, rest = buf.partition(b"\n")
    return line, rest


def _request(payload: dict, timeout: float) -> tuple[dict, bytes, socket.socket]:
    """Send one request line, return the decoded reply, any bytes read after it, and the still-open socket. Raises HelperError for `ok: false`."""
    sock = _connect(CONNECT_TIMEOUT)
    try:
        sock.settimeout(timeout)
        sock.sendall((json.dumps(payload, separators=(",", ":")) + "\n").encode())
        line, rest = _read_line(sock)
        try:
            reply = json.loads(line)
        except ValueError:
            raise SandboxError("The sandbox helper's answer was not understood.") from None
        if not isinstance(reply, dict):
            raise SandboxError("The sandbox helper's answer was not understood.")
        if reply.get("ok") is not True:
            raise HelperError(str(reply.get("code") or "failed"), str(reply.get("error") or "The sandbox helper refused the request."))
        return reply, rest, sock
    except BaseException:
        sock.close()
        raise


def ping() -> dict:
    """The helper's capabilities, ceilings and warnings (`{"ok": true, "v": 1, "helper": ..., "capabilities": {...}, "max": {...}, ...}`)."""
    reply, _rest, sock = _request({"v": 1, "op": "ping"}, PING_TIMEOUT)
    sock.close()
    return reply


def remove(path: str) -> None:
    """Delete a directory under a sandbox folder as root. The helper applies the same path rules as for a run; use it for trees the sandbox made unreadable."""
    _reply, _rest, sock = _request({"v": 1, "op": "remove", "path": str(path)}, 130.0)
    sock.close()


def run(spec: Spec) -> "SystemdHandle":
    """Start `spec` in a sandbox. Raises SandboxError (HelperError when the helper refused it, with its sentence) when it cannot be started."""
    reply, rest, sock = _request(spec.to_wire(), REQUEST_TIMEOUT)
    sock.settimeout(None)
    return SystemdHandle(sock, rest, str(reply.get("unit") or ""), spec)


def _exit_from(payload: bytes) -> Exit:
    try:
        data = json.loads(payload)
        code, sig = data.get("code"), data.get("signal")
        return Exit(code if isinstance(code, int) and not isinstance(code, bool) else None, sig if isinstance(sig, str) else None,
                    str(data.get("result") or "success"), str(data.get("message") or ""))
    except (ValueError, AttributeError):
        return Exit(None, None, "killed", "The sandbox helper sent an exit status that could not be read.")


class SystemdHandle:
    """A run in a transient systemd unit. `stdin`/`stdout` are pipes in this process; the threads behind them speak the frame protocol."""

    def __init__(self, sock: socket.socket, leftover: bytes, unit: str, spec: Spec) -> None:
        self.unit: str | None = unit or None
        self.exit: Exit | None = None
        self._sock = sock
        self._send_lock = threading.Lock()
        self._done = threading.Event()
        self._closed = False
        out_r, self._out_w = os.pipe()
        self.stdout: BinaryIO | None = os.fdopen(out_r, "rb")
        self.stdin: BinaryIO | None = None
        self._in_r: int | None = None
        self._threads = [threading.Thread(target=self._read_loop, args=(leftover,), name=f"sandbox-out-{unit}", daemon=True)]
        if spec.stdin:
            self._in_r, in_w = os.pipe()
            self.stdin = os.fdopen(in_w, "wb")
            self._threads.append(threading.Thread(target=self._write_loop, name=f"sandbox-in-{unit}", daemon=True))
        for thread in self._threads:
            thread.start()

    # ------------------------------------------------------------ threads

    def _read_loop(self, leftover: bytes) -> None:
        frames = FrameReader(leftover)
        out_gone = False
        try:
            while self.exit is None:
                frame = frames.next()
                if frame is None:
                    data = self._sock.recv(MAX_FRAME)
                    if not data:
                        break
                    frames.feed(data)
                    continue
                tag, payload = frame
                if tag in (T_STDOUT, T_STDERR):
                    if not out_gone:
                        try:
                            view = memoryview(payload)
                            while view:
                                view = view[os.write(self._out_w, view):]
                        except OSError:  # the reader closed its end: keep draining the helper so the unit is not held up
                            out_gone = True
                elif tag == T_EXIT:
                    self.exit = _exit_from(payload)
                else:
                    raise FrameError(f"unknown frame tag {tag}")
        except (OSError, FrameError):
            pass
        finally:
            if self.exit is None:
                self.exit = Exit(None, None, "killed", "The sandbox helper stopped answering, so the run was ended.")
            try:
                os.close(self._out_w)
            except OSError:
                pass
            self._done.set()

    def _write_loop(self) -> None:
        assert self._in_r is not None
        try:
            while True:
                data = os.read(self._in_r, MAX_FRAME)
                if not data:
                    self._send(C_STDIN_EOF)
                    break
                self._send(C_STDIN, data)
        except OSError:
            pass
        finally:
            try:
                os.close(self._in_r)  # later writes by the caller fail with BrokenPipeError, like a child that closed its stdin
            except OSError:
                pass

    def _send(self, tag: int, payload: bytes = b"") -> None:
        with self._send_lock:
            self._sock.sendall(encode_frame(tag, payload))

    # ------------------------------------------------------------ Handle

    @property
    def pid(self) -> int | None:
        return None  # the processes live in the helper's unit, not under this process

    def _code(self) -> int:
        exit = self.exit
        assert exit is not None
        if exit.code is not None:
            return exit.code
        if exit.signal:
            try:
                return -int(signal.Signals[f"SIG{exit.signal}"])
            except KeyError:
                pass
        return -1

    def poll(self) -> int | None:
        return self._code() if self._done.is_set() else None

    def wait(self, timeout: float | None = None) -> int:
        """The exit code (negative when a signal ended it); raises subprocess.TimeoutExpired when the run is still going after `timeout` seconds."""
        if not self._done.wait(timeout):
            raise subprocess.TimeoutExpired(self.unit or "sandbox", timeout or 0)
        return self._code()

    def _signal(self, tag: int) -> None:
        if self._done.is_set():
            return
        try:
            self._send(tag)
        except OSError:
            pass  # the connection is gone: the helper kills the unit when it sees that

    def terminate(self) -> None:
        self._signal(C_TERMINATE)

    def kill(self) -> None:
        self._signal(C_KILL)

    def close(self) -> None:
        """Kill what is still running, wait for the helper's last word (up to 10 s), then release the pipes, the socket and the threads. Safe to repeat."""
        if self._closed:
            return
        self._closed = True
        if not self._done.is_set():
            self.kill()
            self._done.wait(10.0)
        for stream in (self.stdin, self.stdout):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass  # buffered bytes for a process that has already ended
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()
        for thread in self._threads:
            thread.join(2.0)
