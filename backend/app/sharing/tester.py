# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Recipient test: read a share the way an outside consumer does, with the open-source delta-sharing Python client over HTTP.

The endpoint is the address this workspace was started with (LAKEHOUSE_API_URL under the launcher, so it goes through the proxy and
the environment prefix like any external request). The request carries a short-lived token issued for the test and revoked afterwards.
"""
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from delta_sharing import SharingClient
from delta_sharing.protocol import Table
from delta_sharing.reader import DeltaSharingReader
from requests.adapters import HTTPAdapter

from app.routers.marketplace import _explain
from app.sharing.server import endpoint_for

TIMEOUT_SECONDS = 30


class _Timeout(HTTPAdapter):
    def send(self, request, **kwargs):  # noqa: ANN001 - requests' signature
        kwargs["timeout"] = kwargs.get("timeout") or TIMEOUT_SECONDS
        return super().send(request, **kwargs)


class _OwnClient(SharingClient):
    """delta_sharing.SharingClient minus the outbound-address guard of the Marketplace consumer: the endpoint here is this workspace's own API
    address (server configuration, never user input), which is loopback by design, so the guard would always refuse it."""

    def __init__(self, profile_file: str) -> None:
        super().__init__(profile_file)
        session = self._rest_client._session
        session.trust_env = False
        for scheme in ("http://", "https://"):
            session.mount(scheme, _Timeout())


def loopback_endpoint(fallback_base_url: str) -> str:
    return endpoint_for(os.environ.get("LAKEHOUSE_API_URL") or fallback_base_url)


def run(endpoint: str, token: str, target: dict[str, str] | None, limit: int) -> dict[str, Any]:
    """{ok, endpoint, tables, table, rows, columns, list_ms, read_ms} or {ok: false, stage, error}."""
    out: dict[str, Any] = {"ok": False, "endpoint": endpoint, "stage": "list", "tables": [], "table": None, "rows": None, "columns": [], "limit": limit}
    with tempfile.TemporaryDirectory() as d:
        profile = Path(d) / "recipient.share"
        profile.write_text(json.dumps({"shareCredentialsVersion": 1, "endpoint": endpoint, "bearerToken": token}))
        profile.chmod(0o600)
        client = _OwnClient(str(profile))
        started = time.perf_counter()
        try:
            tables = client.list_all_tables()
        except Exception as e:  # noqa: BLE001 - the client raises HTTP, DNS and parse errors of many types
            out["error"] = _explain(e, token)
            return out
        out["list_ms"] = round((time.perf_counter() - started) * 1000)
        out["tables"] = [{"share": t.share, "schema": t.schema, "name": t.name} for t in tables]
        if target:
            chosen = next((t for t in tables if (t.share, t.schema, t.name) == (target["share"], target["schema"], target["name"])), None)
        else:
            chosen = tables[0] if tables else None
        if chosen is None:
            out["error"] = "That table is not in the shares this recipient can read." if target else "No tables are shared with this recipient yet."
            return out
        out["stage"], out["table"] = "read", {"share": chosen.share, "schema": chosen.schema, "name": chosen.name}
        started = time.perf_counter()
        try:
            frame = DeltaSharingReader(table=Table(name=chosen.name, share=chosen.share, schema=chosen.schema), rest_client=client._rest_client, limit=limit).to_pandas()
        except Exception as e:  # noqa: BLE001
            out["error"] = _explain(e, token)
            return out
        out.update(ok=True, stage="done", rows=len(frame), columns=[{"name": str(c), "type": str(t)} for c, t in frame.dtypes.items()],
                   read_ms=round((time.perf_counter() - started) * 1000))
    return out
