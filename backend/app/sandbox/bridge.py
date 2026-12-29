# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The way a sandboxed kernel reaches the API: a unix socket inside its run directory that forwards a short list of calls.

A kernel in a sandbox has no loopback network, so `sql()`, `secrets.get()`, `dbutils.notebook.run` and the governed file helpers cannot connect to the API
on 127.0.0.1. The platform listens on `<run dir>/api.sock` (group read and write for the sandbox group, nobody else) and forwards each request to the API
over TCP. It is deliberately narrow, because the code on the other end is untrusted:

  * only `POST` to the paths in `app.auth.middleware.KERNEL_POSTS` (the calls a kernel's signed credential is accepted for anyway); an unknown path
    is a 404 and a known one with another method a 405
  * a body of at most 16 MiB with a Content-Length (no chunked uploads, no `Expect`), headers capped in number and size
  * only Content-Type and the kernel credential header go upstream; cookies, Authorization and everything else are dropped
  * one request per connection (`Connection: close`), a limit on concurrent connections, and a timeout on every read and on the upstream call

The bridge adds no credentials and decides nothing about who may do what: the API checks the kernel credential exactly as before.
"""
import http.client
import json
import logging
import os
import socket
import socketserver
import stat
import threading
import urllib.parse
from typing import Callable, Iterable

from app.sandbox import workspace
from app.sandbox.spec import SandboxError

log = logging.getLogger("lakehouse.sandbox")

MAX_BODY = 16 * 1024 * 1024
MAX_LINE = 8 * 1024
MAX_HEADERS = 64
MAX_HEADER_BYTES = 32 * 1024
MAX_SOCKET_PATH = 100  # sun_path is 104 bytes on macOS and 108 on Linux
READ_TIMEOUT = 30.0  # seconds to receive a request from the kernel
UPSTREAM_TIMEOUT = 1800.0  # a child notebook run can take as long as the cell that started it
FORWARDED = {"content-type": "Content-Type", "x-lakehouse-kernel": "X-Lakehouse-Kernel"}
RELAYED = ("content-type", "content-length")
MAX_CREDENTIAL = 4096


def kernel_paths() -> frozenset[str]:
    from app.auth import middleware  # imported late: the auth package is large and optional for this module's tests of the HTTP rules

    return frozenset(middleware.KERNEL_POSTS)


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 16
    bridge: "Bridge"

    def handle_error(self, request, client_address) -> None:  # a kernel that vanishes mid-request is not an event worth a traceback
        log.debug("sandbox bridge: connection ended abnormally", exc_info=True)


class _Handler(socketserver.StreamRequestHandler):
    timeout = READ_TIMEOUT

    def handle(self) -> None:
        bridge = self.server.bridge  # type: ignore[attr-defined]
        if not bridge._slots.acquire(blocking=False):
            return self._reply(503, {"detail": "Too many requests are in flight from this kernel"}, extra={"Retry-After": "1"})
        try:
            self._serve(bridge)
        except (socket.timeout, TimeoutError):
            self._reply(408, {"detail": "The request was not received in time"})
        except (ConnectionError, BrokenPipeError):
            pass
        finally:
            bridge._slots.release()

    def _reply(self, status: int, body: dict | bytes, *, extra: dict[str, str] | None = None, content_type: str = "application/json") -> None:
        payload = body if isinstance(body, bytes) else json.dumps(body).encode()
        reason = http.client.responses.get(status, "")
        lines = [f"HTTP/1.1 {status} {reason}", f"Content-Type: {content_type}", f"Content-Length: {len(payload)}", "Connection: close"]
        lines += [f"{k}: {v}" for k, v in (extra or {}).items()]
        try:
            self.wfile.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + payload)
            self.wfile.flush()
        except OSError:
            pass

    def _serve(self, bridge: "Bridge") -> None:
        request_line = self.rfile.readline(MAX_LINE + 1)
        if not request_line:
            return
        if len(request_line) > MAX_LINE:
            return self._reply(414, {"detail": "The request line is too long"})
        parts = request_line.decode("latin-1").strip().split(" ")
        if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
            return self._reply(400, {"detail": "Not an HTTP/1 request"})
        method, target = parts[0], parts[1]
        headers: dict[str, str] = {}
        size = 0
        for _ in range(MAX_HEADERS + 1):
            line = self.rfile.readline(MAX_LINE + 1)
            size += len(line)
            if len(line) > MAX_LINE or size > MAX_HEADER_BYTES:
                return self._reply(431, {"detail": "The request headers are too large"})
            if line in (b"\r\n", b"\n", b""):
                break
            name, sep, value = line.decode("latin-1").partition(":")
            if not sep:
                return self._reply(400, {"detail": "A header line is malformed"})
            name = name.strip().lower()
            if name in headers and name in ("content-length", "host", "transfer-encoding"):
                return self._reply(400, {"detail": f"Duplicate {name} header"})
            headers[name] = value.strip()
        else:
            return self._reply(431, {"detail": "Too many request headers"})
        if target not in bridge.allowed():
            return self._reply(404, {"detail": "Not found"})
        if method != "POST":
            return self._reply(405, {"detail": "Only POST is allowed here"}, extra={"Allow": "POST"})
        if "transfer-encoding" in headers or "expect" in headers:
            return self._reply(501, {"detail": "Send the body with a Content-Length"})
        length = headers.get("content-length", "")
        if not length:
            return self._reply(411, {"detail": "Content-Length is required"})
        if not length.isascii() or not length.isdigit():
            return self._reply(400, {"detail": "Content-Length is not a number"})
        if int(length) > MAX_BODY:
            return self._reply(413, {"detail": f"The body is over the {MAX_BODY // (1024 * 1024)} MB limit"})
        body = self.rfile.read(int(length))
        if len(body) != int(length):
            return self._reply(400, {"detail": "The body ended early"})
        credential = headers.get("x-lakehouse-kernel", "")
        if len(credential) > MAX_CREDENTIAL:
            return self._reply(400, {"detail": "The kernel credential header is too long"})
        self._forward(bridge, target, body, {FORWARDED[k]: v for k, v in headers.items() if k in FORWARDED and v})

    def _forward(self, bridge: "Bridge", target: str, body: bytes, headers: dict[str, str]) -> None:
        headers.setdefault("Content-Type", "application/json")
        headers["Connection"] = "close"
        conn = bridge._connect()
        try:
            conn.request("POST", bridge._prefix + target, body=body, headers=headers)
            response = conn.getresponse()
            out = [f"HTTP/1.1 {response.status} {response.reason}", "Connection: close"]
            for name in RELAYED:
                value = response.getheader(name)
                if value is not None and not (name == "content-length" and response.getheader("transfer-encoding")):
                    out.append(f"{name.title()}: {value}")
            self.wfile.write(("\r\n".join(out) + "\r\n\r\n").encode("latin-1"))
            while chunk := response.read(64 * 1024):
                self.wfile.write(chunk)
            self.wfile.flush()
        except (socket.timeout, TimeoutError):
            self._reply(504, {"detail": "The Lakehouse Studio API did not answer in time"})
        except (OSError, http.client.HTTPException):
            self._reply(502, {"detail": "The Lakehouse Studio API is not reachable"})
        finally:
            conn.close()


class Bridge:
    """The listener of one kernel. `start()` binds the socket, `close()` removes it; both can be called more than once."""

    def __init__(self, sock_path: str | os.PathLike, api_base: str, *, allowed: Callable[[], Iterable[str]] = kernel_paths,
                 upstream_timeout: float = UPSTREAM_TIMEOUT, max_connections: int = 8) -> None:
        parts = urllib.parse.urlsplit(api_base)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise SandboxError("The API address the sandbox forwards to is not valid.")
        self.path = os.fspath(sock_path)
        self._parts = parts
        self._prefix = parts.path.rstrip("/")
        self._upstream_timeout = upstream_timeout
        self._allowed = allowed
        self._slots = threading.BoundedSemaphore(max_connections)
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def allowed(self) -> frozenset[str]:
        return frozenset(self._allowed())

    def _connect(self) -> http.client.HTTPConnection:
        cls = http.client.HTTPSConnection if self._parts.scheme == "https" else http.client.HTTPConnection
        return cls(self._parts.hostname, self._parts.port, timeout=self._upstream_timeout)

    def start(self) -> "Bridge":
        with self._lock:
            if self._server is not None:
                return self
            if len(self.path) > MAX_SOCKET_PATH:
                raise SandboxError("The sandbox directory path is too long for a unix socket; set LAKEHOUSE_HOME to a shorter path.")
            try:
                mode = os.lstat(self.path).st_mode
            except FileNotFoundError:
                mode = None
            if mode is not None:
                if not stat.S_ISSOCK(mode):
                    raise SandboxError("Something other than a socket is in the way of the sandbox API socket.")
                os.unlink(self.path)  # left by a kernel that did not shut down cleanly
            server = _Server(self.path, _Handler)
            server.bridge = self
            try:
                os.chmod(self.path, 0o660)
                gid = workspace.group_id()
                if gid is not None:
                    os.chown(self.path, -1, gid)
            except OSError:
                server.server_close()
                os.unlink(self.path)
                raise
            self._server = server
            self._thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True, name="sandbox-bridge")
            self._thread.start()
        return self

    def close(self) -> None:
        with self._lock:
            server, self._server = self._server, None
        if server is None:
            return
        server.shutdown()
        server.server_close()
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
