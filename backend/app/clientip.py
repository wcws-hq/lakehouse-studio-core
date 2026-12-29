# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The address of the person behind a request, decided in one place.

Every per-address control reads `scope["client"]`: the sign-in throttles, first-run setup, password recovery, invitations, passkey sign-in, the API rate limits, the
account IP access lists, API token address lists and Delta Sharing recipient lists. Behind a reverse proxy the TCP peer is the proxy, so the proxy has to say who the
caller is, and the application must believe it only when the proxy itself is the peer. This module replaces uvicorn's own forwarded-header handling (the launcher
starts uvicorn with `proxy_headers=False`) and sets `scope["client"]` once, at the edge of the control-plane proxy; environment instances receive that address in the
signed claim of the proxy, so they never resolve it again.

* `LAKEHOUSE_TRUSTED_PROXIES`: the addresses or networks (comma separated) whose requests may name another client. Default: loopback (`127.0.0.1,::1`), which is
  where a reverse proxy on the same machine connects from.
* `LAKEHOUSE_TRUSTED_PROXY_HEADER`: which header a trusted proxy puts the caller in. `X-Forwarded-For` (default: the address list a proxy builds; the last entry
  that is not itself a trusted proxy is the caller) or `CF-Connecting-IP` (Cloudflare's single address; use it only when nothing but Cloudflare can reach the proxy).
A header from any other peer is ignored, so a caller cannot choose its own address. An unparseable header leaves the TCP peer in place.
"""
import ipaddress
import os
from functools import lru_cache
from typing import Any, Iterable, NamedTuple

HEADER_ENV = "LAKEHOUSE_TRUSTED_PROXY_HEADER"
PROXIES_ENV = "LAKEHOUSE_TRUSTED_PROXIES"
HEADERS = ("x-forwarded-for", "cf-connecting-ip")
DEFAULT_PROXIES = "127.0.0.1,::1"

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
Network = ipaddress.IPv4Network | ipaddress.IPv6Network


class Config(NamedTuple):
    header: str
    proxies: tuple[Network, ...]


@lru_cache(maxsize=8)
def _parse(header: str, proxies: str) -> Config:
    name = (header.strip() or HEADERS[0]).lower()
    if name not in HEADERS:
        raise ValueError(f"{HEADER_ENV} must be X-Forwarded-For or CF-Connecting-IP, not {header!r}")
    try:
        networks = tuple(ipaddress.ip_network(item.strip(), strict=False) for item in (proxies.strip() or DEFAULT_PROXIES).split(",") if item.strip())
    except ValueError as e:
        raise ValueError(f"{PROXIES_ENV} must list IP addresses or networks: {e}") from e
    return Config(name, networks)


def config() -> Config:
    """The trusted-proxy settings of this process. Raises ValueError for a bad value (the launcher calls it at start, so a typo stops the platform instead of
    silently trusting nothing or everything)."""
    return _parse(os.environ.get(HEADER_ENV, ""), os.environ.get(PROXIES_ENV, ""))


def _address(text: str) -> Address | None:
    """One address from a header entry (a bare address, `[v6]:port` or `v4:port`), IPv4-mapped IPv6 reduced to IPv4; None when it is not an address."""
    text = text.strip()
    if text.startswith("["):
        text = text[1:text.find("]")] if "]" in text else text
    elif text.count(":") == 1:
        text = text.partition(":")[0]
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    return ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped else ip


def is_trusted_proxy(peer: str | None) -> bool:
    ip = _address(peer) if peer else None
    return ip is not None and any(ip in network for network in config().proxies)


def resolve(peer: str | None, headers: Iterable[tuple[bytes, bytes]]) -> str | None:
    """The caller's address: the TCP `peer`, unless that peer is a trusted proxy that names the caller in the configured header (`headers`: raw ASGI header pairs)."""
    if not is_trusted_proxy(peer):
        return peer
    cfg = config()
    values = [value.decode("latin-1") for name, value in headers if name == cfg.header.encode()]
    if not values:
        return peer
    if cfg.header == "cf-connecting-ip":
        named = _address(values[0]) if len(values) == 1 else None
        return str(named) if named else peer
    chain = [_address(entry) for entry in ",".join(values).split(",")]
    if not chain or any(ip is None for ip in chain):  # a malformed entry cannot be told apart from a forged one
        return peer
    untrusted = [ip for ip in chain if ip is not None and not any(ip in network for network in cfg.proxies)]
    return str(untrusted[-1] if untrusted else chain[0])


class ClientIPMiddleware:
    """Pure ASGI, outermost: sets `scope["client"]` to `resolve(...)` and, from a trusted proxy, the scheme from `X-Forwarded-Proto` (what uvicorn's own handling did)."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] in ("http", "websocket"):
            client = scope.get("client")
            peer = client[0] if client else None
            host = resolve(peer, scope["headers"])
            scope = {**scope, **({"client": (host, 0)} if host and host != peer else {})}
            if is_trusted_proxy(peer):
                proto = next((value.decode("latin-1").strip() for name, value in scope["headers"] if name == b"x-forwarded-proto"), "")
                if proto in ("http", "https", "ws", "wss"):
                    scope["scheme"] = proto.replace("http", "ws") if scope["type"] == "websocket" else proto
        await self.app(scope, receive, send)
