# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Outbound connections to hosts a user chose (MCP servers, webhook destinations, provider endpoints, REST and database sources, SSH hosts).

One rule set, used everywhere the server connects somewhere on a user's behalf:

* The host is resolved ONCE. Every returned address is judged, and the connection goes to an address that passed, never to the name again,
  so a DNS answer that changes between check and use (rebinding) cannot redirect the request.
* Judged by the address, not by how the host was written: decimal, hex and octal IPv4 forms, IPv4-mapped, 6to4, NAT64 and Teredo IPv6 forms are
  unwrapped to the IPv4 address they carry.
* Never allowed: link-local (cloud metadata services such as 169.254.169.254), unspecified, multicast, reserved, broadcast, and the other known
  metadata addresses (Alibaba 100.100.100.200, Azure 168.63.129.16, AWS IPv6 fd00:ec2::254, Oracle 192.0.0.192).
* Refused unless allowed on purpose: loopback, private, shared (CGNAT), unique-local and every other non-global address. Allow them
  with LAKEHOUSE_FETCH_ALLOW_HOSTS, a comma or space separated list of host names (`*.corp.example` matches a whole domain), IP addresses and CIDR
  ranges, for example `LAKEHOUSE_FETCH_ALLOW_HOSTS=localhost,10.20.0.0/16,mcp.corp.example`. Callers that talk to a LAN by design (SSH to
  your own machines) pass `allow_private=True` instead; the never-allowed set still applies to them.
* Redirects are followed by hand and every hop goes through the same checks; size and total time are capped.

Three ways in, from strongest to weakest:

* `fetch()`, `connect()` and the `PinnedTransport` classes connect to the validated address themselves.
* `requests_adapter()` does the same for `requests` sessions (the Delta Sharing REST client, dlt's REST sources) through urllib3 connection classes.
* `check_url()` / `check_host()` only judge a name for libraries that open their own sockets (Apprise, delta-sharing's file reads). A DNS answer
  that flips between the check and the library's own lookup is not caught there.
"""
import asyncio
import ipaddress
import logging
import os
import re
import socket
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from urllib.parse import urlsplit

import httpx
import urllib3
from requests.adapters import HTTPAdapter

log = logging.getLogger("lakehouse.netsafe")

ALLOW_ENV = "LAKEHOUSE_FETCH_ALLOW_HOSTS"
DEFAULT_MAX_BYTES = 10 * 1024 * 1024
DEFAULT_TOTAL_SECONDS = 30.0
MAX_REDIRECTS = 4

_IP = ipaddress.IPv4Address | ipaddress.IPv6Address
_NEVER_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    "100.100.100.200/32", "168.63.129.16/32", "192.0.0.192/32", "fd00:ec2::254/128", "255.255.255.255/32"))
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_V4_COMPATIBLE = ipaddress.ip_network("::/96")
_NUMERIC_HOST = re.compile(r"^(?:0[xX][0-9a-fA-F]+|\d+)(?:\.(?:0[xX][0-9a-fA-F]+|\d+)){0,3}$")


class UnsafeTarget(ValueError):
    """The address is not one the server connects to. The message is safe to show to the user."""


class Unresolvable(UnsafeTarget):
    """The name has no address. Callers that leave unresolvable names to the library (it reports them itself) catch this."""


# ---------------------------------------------------------------- judging addresses

@lru_cache(maxsize=8)
def _parse_allow(raw: str) -> tuple[tuple[str, ...], tuple[Any, ...]]:
    names: list[str] = []
    nets: list[Any] = []
    for entry in re.split(r"[\s,]+", raw.strip()):
        if not entry:
            continue
        try:
            nets.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            names.append(entry.lower().rstrip("."))
    return tuple(names), tuple(nets)


def _allowed_on_purpose(host: str, ips: list[_IP]) -> bool:
    names, nets = _parse_allow(os.environ.get(ALLOW_ENV, ""))
    host = host.lower().rstrip(".")
    if any(host == n or (n.startswith("*.") and host.endswith(n[1:])) for n in names):
        return True
    return bool(ips) and all(any(ip in net for net in nets) for ip in ips)


def _embedded(ip: _IP) -> list[_IP]:
    """The addresses `ip` stands for: an IPv4-mapped address is the IPv4 address it carries; other IPv6 forms (compatible, 6to4, NAT64, Teredo)
    are judged as themselves and as every IPv4 address they carry."""
    out: list[_IP] = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return [ip.ipv4_mapped]
        carried: list[Any] = [ip.sixtofour]
        if ip.teredo:
            carried.extend(ip.teredo)
        if ip in _NAT64 or (ip in _V4_COMPATIBLE and int(ip) > 1):
            carried.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        out.extend(c for c in carried if c is not None)
    return out


def _never(ip: _IP) -> bool:
    if ip.is_loopback:  # IPv6 ::1 sits inside the reserved ::/8 block but is an ordinary loopback address
        return False
    return ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved or any(ip in n for n in _NEVER_NETWORKS)


def _refusal(ip: _IP, host: str, allow_private: bool) -> str | None:
    """Why `ip` is refused, or None when it passes."""
    parts = _embedded(ip)
    if any(_never(p) for p in parts):
        return f"{host} resolves to {ip}, an address Lakehouse Studio never connects to (link-local or cloud metadata, unspecified, multicast or reserved)"
    if not allow_private and any(not p.is_global for p in parts):
        return (f"{host} resolves to {ip}, a private or loopback address. If this is deliberate, the server administrator can list the host "
                f"in {ALLOW_ENV}")
    return None


def _literal(host: str) -> _IP | None:
    """The address a host spelled as a number means: dotted, decimal, hex, octal and IPv6 forms alike."""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    if _NUMERIC_HOST.match(host):
        try:
            return ipaddress.IPv4Address(socket.inet_aton(host))
        except OSError:
            raise UnsafeTarget(f"{host} is not a valid IP address") from None
    return None


def resolve(host: str, port: int | None = None, *, allow_private: bool = False) -> list[str]:
    """The addresses to connect to for `host`, in the resolver's order, all of them acceptable. Raises UnsafeTarget when none is."""
    host = (host or "").strip().strip("[]").split("%")[0]
    if not host:
        raise UnsafeTarget("The address has no host")
    literal = _literal(host)
    if literal is not None:
        candidates = [literal]
    else:
        try:
            infos = socket.getaddrinfo(host, port or 0, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError):
            raise Unresolvable(f"The host {host} could not be resolved") from None
        candidates = [ipaddress.ip_address(i[4][0].split("%")[0]) for i in infos]
    if not candidates:
        raise Unresolvable(f"The host {host} could not be resolved")
    first_refusal = None
    allowed_here = allow_private or _allowed_on_purpose(host, candidates)
    out: list[str] = []
    for ip in candidates:
        refusal = _refusal(ip, host, allowed_here)
        if refusal is None:
            if str(ip) not in out:
                out.append(str(ip))
        elif first_refusal is None:
            first_refusal = refusal
    if not out:
        raise UnsafeTarget(first_refusal or f"The host {host} is not allowed")
    return out


def check_host(host: str, port: int | None = None, *, allow_private: bool = False) -> None:
    """Raise UnsafeTarget (or Unresolvable) unless `host` resolves to at least one address the server may connect to."""
    resolve(host, port, allow_private=allow_private)


def check_url(url: str, *, schemes: tuple[str, ...] = ("http", "https"), allow_private: bool = False, allow_credentials: bool = False) -> None:
    """Judge the host of a URL (see the module note on what this does not pin). Unresolvable names raise Unresolvable."""
    try:
        parts = urlsplit(url.strip())
        host, port = parts.hostname, parts.port
    except ValueError:
        raise UnsafeTarget("This is not a valid URL") from None
    if parts.scheme.lower() not in schemes:
        raise UnsafeTarget(f"Use a {' or '.join(s + '://' for s in schemes)} address")
    if not host:
        raise UnsafeTarget("The address has no host")
    if (parts.username or parts.password) and not allow_credentials:
        raise UnsafeTarget("The address must not contain a user name or password")
    check_host(host, port or (443 if parts.scheme.lower() == "https" else 80), allow_private=allow_private)


# ---------------------------------------------------------------- sockets

def connect(host: str, port: int, timeout: Any = 10.0, *, allow_private: bool = False,
            socket_options: list[tuple[int, int, int]] | None = None, source_address: tuple[str, int] | None = None) -> socket.socket:
    """A TCP connection to `host:port` made to an address that passed the checks, never to the name."""
    last: OSError | None = None
    for ip in resolve(host, port, allow_private=allow_private):
        try:
            sock = socket.create_connection((ip, port), timeout, source_address)
        except OSError as e:
            last = e
            continue
        for opt in socket_options or ():
            sock.setsockopt(*opt)
        return sock
    raise last or OSError(f"Cannot connect to {host}:{port}")


# ---------------------------------------------------------------- httpx

def transport_classes(lib: Any) -> tuple[type, type]:
    """(sync, async) transports for `lib`, `httpx` or its fork `httpx2` (the MCP SDK's client), that resolve and judge the host of every
    request they send, redirects included, and connect to the address that passed rather than to the name. The Host header is left
    alone and the TLS handshake still verifies the original name."""

    def target(request: Any, allow_private: bool) -> str:
        return resolve(request.url.host, request.url.port or (443 if request.url.scheme == "https" else 80), allow_private=allow_private)[0]

    def pinned(request: Any, ip: str) -> Any:
        return lib.Request(request.method, request.url.copy_with(host=ip), headers=request.headers, stream=request.stream,
                           extensions={**request.extensions, "sni_hostname": request.url.host})

    class Sync(lib.HTTPTransport):
        def __init__(self, *, allow_private: bool = False, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            self._allow_private = allow_private

        def handle_request(self, request: Any) -> Any:
            return super().handle_request(pinned(request, target(request, self._allow_private)))

    class Async(lib.AsyncHTTPTransport):
        def __init__(self, *, allow_private: bool = False, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            self._allow_private = allow_private

        async def handle_async_request(self, request: Any) -> Any:
            return await super().handle_async_request(pinned(request, await asyncio.to_thread(target, request, self._allow_private)))

    return Sync, Async


PinnedTransport, PinnedAsyncTransport = transport_classes(httpx)


@dataclass
class Fetched:
    url: str
    status: int
    headers: httpx.Headers
    body: bytes


def fetch(url: str, *, method: str = "GET", headers: dict[str, str] | None = None, timeout: float = 10.0, total_seconds: float = DEFAULT_TOTAL_SECONDS,
          max_bytes: int = DEFAULT_MAX_BYTES, max_redirects: int = MAX_REDIRECTS, schemes: tuple[str, ...] = ("https", "http"),
          allow_private: bool = False, body: bytes | None = None) -> Fetched:
    """Download a URL. Every hop (the first request and each redirect) is resolved, judged and connected to by address; the body is read
    in chunks and refused once it passes `max_bytes`; the whole exchange must finish within `total_seconds`. Never sends credentials
    embedded in the URL, and drops Authorization and Cookie headers when a redirect changes host. `body` is sent as the request content on every hop,
    so a caller that posts one should pass `max_redirects=0`."""
    deadline = time.monotonic() + total_seconds
    current = url.strip()
    sent = dict(headers or {})
    with httpx.Client(transport=PinnedTransport(allow_private=allow_private), timeout=timeout, follow_redirects=False, trust_env=False) as client:
        for _ in range(max_redirects + 1):
            parts = urlsplit(current)
            if parts.scheme.lower() not in schemes or not parts.hostname or parts.username or parts.password:
                raise UnsafeTarget(f"Use a {' or '.join(s + '://' for s in schemes)} address without a user name or password")
            with client.stream(method, current, headers=sent, content=body) as r:
                location = r.headers.get("location")
                if r.status_code in (301, 302, 303, 307, 308) and location:
                    nxt = str(r.url.join(location))
                    if urlsplit(nxt).hostname != parts.hostname:
                        sent = {k: v for k, v in sent.items() if k.lower() not in ("authorization", "cookie")}
                    current = nxt
                    continue
                declared = r.headers.get("content-length")
                if declared and declared.isdigit() and int(declared) > max_bytes:
                    raise UnsafeTarget(f"The response is larger than {max_bytes:,} bytes")
                body = bytearray()
                for chunk in r.iter_bytes():
                    body += chunk
                    if len(body) > max_bytes:
                        raise UnsafeTarget(f"The response is larger than {max_bytes:,} bytes")
                    if time.monotonic() > deadline:
                        raise UnsafeTarget(f"The download took longer than {total_seconds:g} seconds")
                return Fetched(str(r.url), r.status_code, r.headers, bytes(body))
    raise UnsafeTarget("The address redirected too many times")


# ---------------------------------------------------------------- requests (urllib3)

def _connection_classes(allow_private: bool) -> tuple[type, type]:
    def new_conn(self: Any) -> socket.socket:
        try:
            return connect(self._dns_host, self.port, self.timeout, allow_private=allow_private, socket_options=self.socket_options,
                           source_address=self.source_address)
        except Unresolvable as e:
            raise urllib3.exceptions.NameResolutionError(self._dns_host, self, socket.gaierror(str(e))) from e
        except OSError as e:
            raise urllib3.exceptions.NewConnectionError(self, f"Failed to establish a connection: {e}") from e

    http_conn = type("PinnedHTTPConnection", (urllib3.connection.HTTPConnection,), {"_new_conn": new_conn})
    https_conn = type("PinnedHTTPSConnection", (urllib3.connection.HTTPSConnection,), {"_new_conn": new_conn})
    http_pool = type("PinnedHTTPPool", (urllib3.HTTPConnectionPool,), {"ConnectionCls": http_conn})
    https_pool = type("PinnedHTTPSPool", (urllib3.HTTPSConnectionPool,), {"ConnectionCls": https_conn})
    return http_pool, https_pool


class SafeAdapter(HTTPAdapter):
    """requests adapter whose connections go to a validated address, on every hop of a redirect or pagination chain. Use it with a session
    that has `trust_env = False`: a configured proxy would receive the connection instead. A UnsafeTarget raised for a refused host propagates
    to the caller (it is not a requests exception)."""

    # Sessions are copied by libraries that take one as configuration (dlt deep-copies the REST source config): the dynamic pool classes cannot
    # be copied, so only these settings are, and __setstate__ builds the classes again.
    __attrs__ = [*HTTPAdapter.__attrs__, "_allow_private", "_default_timeout"]

    def __init__(self, *, allow_private: bool = False, timeout: float | tuple[float, float] | None = 20.0, **kwargs: Any) -> None:
        self._allow_private = allow_private
        self._pools = _connection_classes(allow_private)
        self._default_timeout = timeout
        super().__init__(**kwargs)

    def __setstate__(self, state: dict[str, Any]) -> None:
        self._pools = _connection_classes(state["_allow_private"])
        super().__setstate__(state)

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": self._pools[0], "https": self._pools[1]}

    def send(self, request: Any, **kwargs: Any) -> Any:
        kwargs["timeout"] = kwargs.get("timeout") or self._default_timeout
        return super().send(request, **kwargs)


def requests_session(*, allow_private: bool = False, timeout: float | tuple[float, float] | None = 20.0, retries: Any = None) -> Any:
    """A requests.Session that only connects to validated addresses."""
    import requests

    session = requests.Session()
    session.trust_env = False
    adapter = SafeAdapter(allow_private=allow_private, timeout=timeout, **({"max_retries": retries} if retries is not None else {}))
    for scheme in ("http://", "https://"):
        session.mount(scheme, adapter)
    return session
