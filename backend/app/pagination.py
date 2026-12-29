# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Page tokens for list endpoints: `page_size` in, `next_page_token` out (the Databricks convention).

One place owns the contract, so every list answers the same way:

* `page_size` is a positive whole number. Anything else is a 400; more than the route's maximum is clamped to it.
* `page_token` is what the previous page returned as `next_page_token`. It is opaque, URL-safe and signed (HMAC-SHA256 with a key derived from the
  installation's signing secret), it expires (one hour, `LAKEHOUSE_PAGE_TOKEN_TTL_SECONDS`) and it is bound to the person who received it, the route
  template and a hash of the path and every other query parameter. A token that was edited, has expired or is replayed by someone else or on another
  route or filter is a 400, never a different list.
* The last page has no `next_page_token` (the field is absent). A bare JSON array answers with the response header `X-Next-Page-Token` instead, so its
  shape never changes.

Lists are filtered and permission-checked first and paged after, so a page is never short because items were hidden and nothing counts what the caller
may not see. How a page is cut depends on where the rows live:

* `slice_list`: a list built in memory (already in its final order). The token carries the offset and the identity of the last item shown, so rows that
  appear or disappear between two requests do not repeat or skip items.
* `keyset_slice` / `sql_after`: a stable order with a unique tiebreaker (for example `(started_at, id)`). The token carries the last row's key and the next
  page starts strictly after it; this is the form for logs and other lists that grow while someone pages through them.
* an offset inside the token, for stores that can only skip rows.

`app/pagination_routes.py` applies all of this to routes without touching their handlers (the `paged(...)` marker on the route decorator).
"""
import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import time
from typing import Any, Callable, Iterable, Sequence

from fastapi import HTTPException, Request

from app.auth import config

PAGE_SIZE = "page_size"
PAGE_TOKEN = "page_token"
NEXT_TOKEN = "next_page_token"
NEXT_HEADER = "X-Next-Page-Token"

CEILING = 1000  # no list answers more than this many items in one response, whatever a route or a caller asks for
SAFETY_DEFAULT = 1000  # what a list without paging parameters returns at most
MAX_TOKEN_CHARS = 1024
_VERSION = "1"
_KEY_INFO = b"lakehouse page token v1"
_DIGITS = re.compile(r"[0-9]{1,18}")
_now: Callable[[], float] = time.time  # a test replaces this to age a token


class PageError(HTTPException):
    """A page_size or page_token the server refuses: always a 400."""

    def __init__(self, detail: str) -> None:
        super().__init__(status_code=400, detail=detail)


def ttl_seconds() -> int:
    try:
        return min(max(int(os.environ.get("LAKEHOUSE_PAGE_TOKEN_TTL_SECONDS", 3600)), 1), 7 * 86400)
    except ValueError:
        return 3600


def _key() -> bytes:
    return hmac.new(config.secret().encode(), _KEY_INFO, hashlib.sha256).digest()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]*", text):
        raise ValueError("not url-safe base64")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def fingerprint(path: str, query: Iterable[tuple[str, str]]) -> str:
    """What a token is bound to besides the person and the route: the concrete path and every query parameter that shapes the list (all but the paging pair)."""
    shaping = sorted((k, v) for k, v in query if k not in (PAGE_SIZE, PAGE_TOKEN))
    return hashlib.sha256(json.dumps([path, shaping], separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()[:32]


def _mac(payload: bytes, sub: str, route: str, fp: str) -> bytes:
    return hmac.new(_key(), b"\x00".join([payload, sub.encode(), route.encode(), fp.encode()]), hashlib.sha256).digest()[:16]


def encode(state: dict[str, Any], *, sub: str, route: str, fp: str) -> str:
    payload = json.dumps({"e": int(_now()) + ttl_seconds(), "s": state}, separators=(",", ":")).encode()
    return f"{_VERSION}.{_b64(payload)}.{_b64(_mac(payload, sub, route, fp))}"


def decode(token: str, *, sub: str, route: str, fp: str) -> dict[str, Any]:
    """The state a token carries, or a 400. The signature (which covers the person, the route and the filter hash) is checked before anything inside is read."""
    bad = PageError("page_token is not valid for this request: it was edited, belongs to another user, route or filter, or was not issued by this server. "
                    "Start again without it.")
    if not token or len(token) > MAX_TOKEN_CHARS or not token.isascii():
        raise bad
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != _VERSION:
        raise bad
    try:
        payload, mac = _unb64(parts[1]), _unb64(parts[2])
    except (ValueError, binascii.Error):
        raise bad from None
    if not hmac.compare_digest(mac, _mac(payload, sub, route, fp)):
        raise bad
    try:
        body = json.loads(payload)
        expires, state = body["e"], body["s"]
        if not isinstance(expires, int) or not isinstance(state, dict):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise bad from None
    if _now() > expires:
        raise PageError("page_token has expired. Start again without it.")
    return state


def parse_size(raw: str | None, default: int, maximum: int) -> int:
    """`page_size`: absent means the route's default, anything not a positive whole number is a 400, more than the maximum is the maximum."""
    if raw is None:
        return default
    if not _DIGITS.fullmatch(raw.strip()) or int(raw) < 1:
        raise PageError("page_size must be a positive whole number")
    return min(int(raw), maximum, CEILING)


def principal_id(request_or_scope: Any) -> str:
    """Who a token is issued to. With sign-in off there is one workspace owner and no principal on the request: every caller shares one identity."""
    state = request_or_scope.state if isinstance(request_or_scope, Request) else request_or_scope.get("state") or {}
    principal = getattr(state, "principal", None) if not isinstance(state, dict) else state.get("principal")
    if isinstance(principal, dict) and principal.get("id"):
        return str(principal["id"])
    return "open"


class Pager:
    """The paging request of one call: how many items, where to resume, and how to sign the token that continues the list."""

    def __init__(self, *, size: int, state: dict[str, Any] | None, active: bool, sub: str, route: str, fp: str) -> None:
        self.size, self.state, self.active = size, state, active
        self._bind = (sub, route, fp)

    def token(self, state: dict[str, Any]) -> str:
        sub, route, fp = self._bind
        return encode(state, sub=sub, route=route, fp=fp)


def pager_for(*, sub: str, route: str, path: str, query: Sequence[tuple[str, str]], default: int, maximum: int, exclusive: Sequence[str] = ()) -> Pager:
    """Read `page_size` and `page_token` from a query. `exclusive` names legacy parameters (offset, cursor) that mean the same thing as the token and
    may not be sent beside it (a 400)."""
    maximum = min(maximum, CEILING)
    raw_size = [v for k, v in query if k == PAGE_SIZE]
    raw_token = [v for k, v in query if k == PAGE_TOKEN]
    if len(raw_size) > 1 or len(raw_token) > 1:
        raise PageError("page_size and page_token may each be given once")
    size = parse_size(raw_size[0] if raw_size else None, min(default, maximum), maximum)
    fp = fingerprint(path, query)
    state = None
    if raw_size or raw_token:
        clash = [name for name in exclusive if name != PAGE_TOKEN and any(k == name for k, _ in query)]
        if clash:
            raise PageError(f"{clash[0]} cannot be combined with page_size or page_token")
    if raw_token:
        state = decode(raw_token[0], sub=sub, route=route, fp=fp)
    return Pager(size=size, state=state, active=bool(raw_size or raw_token), sub=sub, route=route, fp=fp)


def from_request(request: Request, *, default: int = SAFETY_DEFAULT, maximum: int = CEILING, exclusive: Sequence[str] = ()) -> Pager:
    """For a handler that pages natively (see `keyset_slice`, `sql_after`). Raises the 400 itself."""
    route = getattr(request.scope.get("route"), "path_format", None) or request.url.path
    return pager_for(sub=principal_id(request), route=route, path=request.url.path, query=request.query_params.multi_items(), default=default, maximum=maximum,
                     exclusive=exclusive)


# ---- cutting a page -------------------------------------------------------------------------------------------------------------------------------


def _identity(item: Any) -> str:
    if isinstance(item, dict):
        for key in ("id", "name", "key", "uid", "username", "path", "run_id", "job_id", "cluster_id", "table", "full_name"):
            if item.get(key) is not None and isinstance(item[key], (str, int)):
                return f"{key}:{item[key]}"
    return json.dumps(item, sort_keys=True, separators=(",", ":"), default=str)


def anchor(item: Any, identity: Callable[[Any], str] | None = None) -> str:
    return hashlib.sha1((identity or _identity)(item).encode(), usedforsecurity=False).hexdigest()[:12]


def slice_list(pager: Pager, items: Sequence[Any], identity: Callable[[Any], str] | None = None) -> tuple[list[Any], str | None]:
    """One page of a list that is already filtered and in its final order. The token remembers the offset and the last item shown: if the list changed
    in between, the next page continues after that item (found by identity), and only when it is gone does the offset decide."""
    start = 0
    st = pager.state
    if st:
        offset, last = st.get("o"), st.get("a")
        if not isinstance(offset, int) or not isinstance(last, str) or offset < 0:
            raise PageError("page_token is not valid for this request")
        if 0 < offset <= len(items) and anchor(items[offset - 1], identity) == last:
            start = offset
        else:
            at = next((i for i, it in enumerate(items) if anchor(it, identity) == last), None)
            start = at + 1 if at is not None else min(offset, len(items))
    page = list(items[start:start + pager.size])
    more = start + len(page) < len(items)
    return page, (pager.token({"o": start + len(page), "a": anchor(page[-1], identity)}) if more and page else None)


def keyset_slice(pager: Pager, items: Iterable[Any], key: Callable[[Any], Sequence[Any]], *, reverse: bool = False) -> tuple[list[Any], str | None]:
    """Sort a list by `key` (a tuple of strings and numbers that ends in something unique, such as the id) and cut the page strictly after the last key
    the token carries. Rows that appear or vanish between two requests never repeat or skip a neighbour."""
    ordered = sorted(items, key=lambda it: tuple(key(it)), reverse=reverse)
    after = (pager.state or {}).get("k")
    if pager.state is not None and not isinstance(after, list):
        raise PageError("page_token is not valid for this request")
    if after is not None:
        marker = tuple(after)
        try:
            ordered = [it for it in ordered if (tuple(key(it)) < marker if reverse else tuple(key(it)) > marker)]
        except TypeError:
            raise PageError("page_token is not valid for this request") from None
    page = ordered[:pager.size]
    return page, (pager.token({"k": list(key(page[-1]))}) if len(ordered) > pager.size else None)


def sql_after(columns: Sequence[str], pager: Pager, *, desc: bool = True) -> tuple[str, list[Any]]:
    """The `where` fragment that resumes an `order by <columns> desc|asc` (one direction for all, no NULLs, the last column unique): `(a, b) < (?, ?)`.
    Empty on the first page. Column names are the caller's own constants, never request input."""
    after = (pager.state or {}).get("k")
    if pager.state is None:
        return "", []
    if not isinstance(after, list) or len(after) != len(columns) or not all(isinstance(v, (str, int, float)) for v in after):
        raise PageError("page_token is not valid for this request")
    return f"({', '.join(columns)}) {'<' if desc else '>'} ({', '.join('?' * len(columns))})", list(after)


def keyset_finish(pager: Pager, rows: Sequence[Any], key_of: Callable[[Any], Sequence[Any]]) -> tuple[list[Any], str | None]:
    """`rows` were fetched with `limit pager.size + 1`: trim the extra one and sign the token that resumes after the last row shown."""
    page = list(rows[:pager.size])
    return page, (pager.token({"k": list(key_of(page[-1]))}) if len(rows) > pager.size and page else None)


def offset_of(pager: Pager) -> int:
    """For stores that can only skip rows: the offset a token carries (0 on the first page)."""
    if pager.state is None:
        return 0
    offset = pager.state.get("o")
    if not isinstance(offset, int) or offset < 0:
        raise PageError("page_token is not valid for this request")
    return offset


def offset_finish(pager: Pager, rows: Sequence[Any], offset: int) -> tuple[list[Any], str | None]:
    """`rows` were fetched with `limit pager.size + 1 offset <offset>`."""
    page = list(rows[:pager.size])
    return page, (pager.token({"o": offset + len(page)}) if len(rows) > pager.size else None)
