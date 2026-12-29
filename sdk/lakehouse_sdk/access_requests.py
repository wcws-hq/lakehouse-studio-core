# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`Client.access_requests`: people who asked for access through the public request form (account admins only).

    with Client.from_config() as lh:
        for r in lh.access_requests.list(status="pending")["items"]:
            print(r["email"], r["company"])
        done = lh.access_requests.approve("a1b2c3d4e5f6")   # creates a real invitation
        print(done["emailed"], done["link"])

Every method returns the server's JSON as plain dicts (shapes: `/api/account/access-requests`, see docs/access-requests.md). The token
needs `access_requests.read` for `list` and `get` and `access_requests.manage` for `approve` and `decline`. Errors are the SDK's usual ones."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import quote

if TYPE_CHECKING:
    from .client import Client

BASE = "/api/account/access-requests"


def _seg(value: str) -> str:
    return quote(value, safe="")


class AccessRequests:
    def __init__(self, client: "Client") -> None:
        self._c = client

    def _call(self, method: str, path: str = "", **kwargs: Any) -> Any:
        return self._c.call(method, BASE + path, **kwargs)

    def list(self, *, status: str | None = None, q: str | None = None, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        """`{"items": [...], "total": n, "counts": {...}}`, newest first. `q` searches name, email and company."""
        return self._call("GET", params={"status": status, "q": q, "limit": limit, "offset": offset})

    def get(self, request_id: str) -> dict[str, Any]:
        """One request with its history."""
        return self._call("GET", f"/{_seg(request_id)}")

    def approve(self, request_id: str, *, message: str = "") -> dict[str, Any]:
        """Creates the invitation (a declined request may be approved too). Approving a request that is already invited changes nothing and returns the existing one."""
        return self._call("POST", f"/{_seg(request_id)}/approve", json={"message": message})

    def decline(self, request_id: str, *, message: str = "") -> dict[str, Any]:
        """Declines the request. A message is emailed only when given and the server can send mail. Declining twice is a no-op."""
        return self._call("POST", f"/{_seg(request_id)}/decline", json={"message": message})
