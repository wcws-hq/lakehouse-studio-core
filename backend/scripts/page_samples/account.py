# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Disposable identities, one-time account links, and a diagnostic issue for the page sweep."""
import time
import uuid

from app.account import metastore_server
from app.auth import invites, store
from app.diagnostics import ingest
from app.diagnostics.sink import sink
from app.sharing import example
from app.stores import marketplace, metastores, settings


def seed() -> dict[str, list[str]]:
    owner = settings.owner()
    viewer = next(r["id"] for r in settings.list_roles() if r["name"] == "Viewer")
    person = settings.create_principal("user", "reader@example.com", "Reader", [viewer], [])
    settings.create_principal("service_principal", "report-service", "Reports", [viewer], [])
    settings.create_group("report-readers", "Readers", [person["id"]], [])
    metastores.create(name="reports", region="local", comment="", owner=owner["username"], created_by=owner["username"],
                      free_port=metastore_server.pick_port)

    # Do not deliver mail. Only the sweep process needs the one-time path parameters.
    _, invite = invites.create("invited@example.com", [viewer], [], ["dev"], "", owner, invites.expiry_for(1))
    reset, reset_digest = invites.new_token()
    store.create_reset_token(person["id"], reset_digest, 900, None)
    change, change_digest = invites.new_token()
    store.create_email_change(person["id"], change_digest, "renamed@example.com", 900)

    events = [{"id": uuid.uuid4().hex, "ts": int(time.time() * 1000), "type": kind, "route": "/jobs", "level": "error",
               "message": "Report preview failed", "extra": {}} for kind in ("pageview", "error")]
    result, status = ingest.process({"session_id": "page-sample", "events": events}, user=person, ip=None)
    if status != 202 or result["accepted"] != len(events) or not sink().drain():
        raise RuntimeError(f"Diagnostic sample was not recorded: {result['reason']}")
    example.snapshot()
    marketplace.connect_example(owner["username"])
    # All remaining parameters must be discoverable from the running API, including both diagnostics pages.
    return {"/invite/[token]": [invite], "/reset-password/[token]": [reset], "/confirm-email/[token]": [change]}
