# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The only way out for a package install: a small HTTP CONNECT proxy on a unix socket, run by the platform.

pip runs in a sandbox with no network (a private network namespace). A relay inside the sandbox (pip_runner.py) listens on 127.0.0.1 there and forwards every connection
to the socket this module serves. A request is allowed when its host is one the policy lists (the index, files.pythonhosted.org for pypi.org, the admin's extra hosts)
and its port is 443; the host is then resolved here, every address is judged by `app.netsafe` (loopback, private, link-local and cloud metadata addresses are refused,
so a package index name that resolves to the platform's own services gets nowhere) and the connection goes to an address that passed, never to the name. The tunnel carries
TLS end to end; the proxy sees host names and byte counts, never URLs or credentials, and that is all it logs.

Limits: connect and idle timeouts, a cap on the bytes sent back to pip over the life of the proxy (when it is passed the transfer is cut and `exceeded` is set, so the
caller can say 'download larger than N MB'), and a cap on open tunnels. `close()` shuts every tunnel and removes the socket.
"""
import logging
import os
import select
import socket
import socketserver
import threading
import time
from pathlib import Path

from app import netsafe
from app.sandbox import workspace

log = logging.getLogger("lakehouse.sandbox")

CONNECT_TIMEOUT = 10.0
IDLE_TIMEOUT = 60.0
MAX_TUNNELS = 32
MAX_HEADER_BYTES = 8192
CHUNK = 64 * 1024


class _Handler(socketserver.BaseRequestHandler):
    server: "_Server"

    def handle(self) -> None:
        proxy = self.server.proxy
        client: socket.socket = self.request
        client.settimeout(CONNECT_TIMEOUT)
        try:
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = client.recv(2048)
                if not chunk or len(head) > MAX_HEADER_BYTES:
                    return
                head += chunk
            line = head.split(b"\r\n", 1)[0].decode("latin-1")
            parts = line.split()
            if len(parts) != 3 or parts[0].upper() != "CONNECT":
                self._reply(client, 405, "Only CONNECT is allowed")
                return
            host, _, port_text = parts[1].rpartition(":")
            host = host.strip("[]").lower().rstrip(".")
            if not port_text.isdigit() or not host:
                self._reply(client, 400, "Bad request")
                return
            port = int(port_text)
            if proxy.offline or host not in proxy.hosts:
                proxy.refuse(host, "the host is not one of the package hosts your administrator allows" if not proxy.offline else "offline mode is on")
                self._reply(client, 403, "This host is not allowed by the package policy")
                return
            if port != 443:
                proxy.refuse(host, f"port {port} is not allowed (only 443)")
                self._reply(client, 403, "Only port 443 is allowed")
                return
            try:
                upstream = netsafe.connect(host, port, CONNECT_TIMEOUT)
            except netsafe.UnsafeTarget as e:
                proxy.refuse(host, str(e))
                self._reply(client, 403, "This host resolves to an address that is not allowed")
                return
            except OSError:
                proxy.refuse(host, "the host could not be reached")
                self._reply(client, 502, "The host could not be reached")
                return
            with upstream:
                client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                proxy.note(host)
                self._pipe(client, upstream, proxy)
        except OSError:
            return
        finally:
            proxy.release()

    @staticmethod
    def _reply(client: socket.socket, code: int, text: str) -> None:
        body = text.encode()
        try:
            client.sendall(f"HTTP/1.1 {code} {text}\r\nContent-Type: text/plain\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
        except OSError:
            pass

    @staticmethod
    def _pipe(client: socket.socket, upstream: socket.socket, proxy: "Proxy") -> None:
        sockets = [client, upstream]
        while not proxy.closed.is_set():
            ready, _, _ = select.select(sockets, [], [], 1.0)
            if not ready:
                if proxy.idle(IDLE_TIMEOUT):
                    return
                continue
            for s in ready:
                data = s.recv(CHUNK)
                if not data:
                    return
                if s is upstream:
                    if not proxy.count(len(data)):
                        return
                    client.sendall(data)
                else:
                    upstream.sendall(data)
            proxy.touch()


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    proxy: "Proxy"

    def verify_request(self, request, client_address) -> bool:  # noqa: ANN001
        return self.proxy.admit()

    def handle_error(self, request, client_address) -> None:  # noqa: ANN001
        pass


class Proxy:
    """`Proxy(sock_path, hosts, max_bytes).start()`; `.close()` when the install is over. `hosts` empty or `offline` refuses everything."""

    def __init__(self, sock_path: str | Path, hosts: list[str], max_bytes: int, *, offline: bool = False) -> None:
        self.sock_path = str(sock_path)
        self.hosts = {h.lower() for h in hosts}
        self.offline = offline
        self.max_bytes = max_bytes
        self.bytes = 0
        self.exceeded = False
        self.refused: list[tuple[str, str]] = []  # (host, plain reason), each pair once
        self.reached: dict[str, int] = {}  # host -> tunnels opened
        self.closed = threading.Event()
        self._lock = threading.Lock()
        self._open = 0
        self._last = 0.0
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> "Proxy":
        try:
            os.unlink(self.sock_path)
        except FileNotFoundError:
            pass
        server = _Server(self.sock_path, _Handler)
        server.proxy = self
        os.chmod(self.sock_path, 0o660)
        gid = workspace.group_id()  # the unit's user is only in this group: without it the relay inside the sandbox cannot connect (EACCES) and pip sees a reset
        if gid is not None:
            try:
                os.chown(self.sock_path, -1, gid)
            except PermissionError:  # not a member of the group (a test run as a user outside it): the relay is not used then
                pass
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True, name="pkgproxy")
        self._thread.start()
        return self

    def admit(self) -> bool:
        with self._lock:
            if self._open >= MAX_TUNNELS or self.closed.is_set():
                return False
            self._open += 1
        return True

    def refuse(self, host: str, why: str) -> None:
        with self._lock:
            if (host, why) not in self.refused and len(self.refused) < 20:
                self.refused.append((host[:100], why))
        log.info("package proxy refused %s: %s", host[:100], why)

    def note(self, host: str) -> None:
        with self._lock:
            self.reached[host] = self.reached.get(host, 0) + 1
        self.touch()

    def touch(self) -> None:
        self._last = time.monotonic()

    def idle(self, seconds: float) -> bool:
        return self._last > 0 and time.monotonic() - self._last > seconds

    def release(self) -> None:
        with self._lock:
            self._open -= 1

    def count(self, n: int) -> bool:
        """Add `n` bytes sent to pip; False once the cap is passed (the caller cuts the transfer)."""
        with self._lock:
            self.bytes += n
            if self.bytes > self.max_bytes:
                self.exceeded = True
        return not self.exceeded

    def close(self) -> None:
        self.closed.set()
        server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.server_close()
        try:
            os.unlink(self.sock_path)
        except OSError:
            pass
