# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared metastores: create, change, delete, start and stop them, and attach them to workspaces (account admins, control plane).

A metastore is a Unity Catalog OSS server owned by the account (`metastore_server.py`); a workspace uses at most one. The registry and the
attachments are in `control/metastores.sqlite` (`app/stores/metastores.py`). Workspace instances read the attachment on every UC call, so
attaching and detaching take effect within a couple of seconds without restarting anything.
"""
import logging
from typing import Any

from app.account import metastore_server
from app.stores import account as account_store
from app.stores import environments as control
from app.stores import metastores as store

log = logging.getLogger("lakehouse.metastores")


def _attached(metastore_id: str) -> list[dict[str, Any]]:
    out = []
    for a in store.attachments(metastore_id):
        env = control.find_env(a["env_slug"])
        if env is not None:
            out.append({"slug": a["env_slug"], "name": env["name"], "attached_at": a["attached_at"], "attached_by": a["attached_by"]})
    return out


def view(row: dict[str, Any], *, detail: bool = False) -> dict[str, Any]:
    st = metastore_server.state(row)
    out: dict[str, Any] = {
        "id": row["id"], "name": row["name"], "region": row["region"], "comment": row["comment"], "owner": row["owner"], "state": st["state"],
        "detail": st["detail"], "port": row["port"], "storage_root": st["data_dir"], "workspaces": _attached(row["id"]), "created_at": row["created_at"],
        "created_by": row["created_by"], "version": st["version"], "installed": st["installed"], "java_major": st["java_major"],
        "url": st["url"],
    }
    running = st["state"] == "running"
    out["catalog_count"] = metastore_server.catalog_count(row) if running else None
    if detail:
        attached_now = {w["slug"] for w in out["workspaces"]}
        attached_elsewhere = {a["env_slug"]: a["metastore_id"] for a in store.attachments() if a["metastore_id"] != row["id"]}
        names = {m["id"]: m["name"] for m in store.list_metastores()}
        out["catalogs"] = metastore_server.catalogs(row) if running else []
        out["log"] = metastore_server.log_tail(row)
        out["grants"] = store.grant_summary(row["id"])
        out["owners"] = store.owners(row["id"])
        out["available_workspaces"] = [{"slug": e["slug"], "name": e["name"], "attached": e["slug"] in attached_now,
                                        "other_metastore": names.get(attached_elsewhere.get(e["slug"], ""))} for e in control.list_envs()]
        out["notes"] = st["notes"]
    return out


def list_all() -> list[dict[str, Any]]:
    return [view(r) for r in store.list_metastores()]


def get(metastore_id: str) -> dict[str, Any]:
    return view(store.get(metastore_id), detail=True)


def create(actor: str, *, name: str, region: str, comment: str) -> dict[str, Any]:
    row = store.create(name=store.validate_name(name), region=store.validate_text(region, "region", 80) or "local",
                       comment=store.validate_text(comment, "comment", store.MAX_COMMENT), owner=actor, created_by=actor,
                       free_port=metastore_server.pick_port)
    account_store.audit(actor, "metastore.create", "metastore", row["name"], {"id": row["id"], "port": row["port"], "region": row["region"]})
    metastore_server.start_background(row)
    return view(row, detail=True)


def update(actor: str, metastore_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    row = store.update(metastore_id, patch)
    account_store.audit(actor, "metastore.update", "metastore", row["name"], {"id": row["id"], "fields": sorted(patch)})
    return view(row, detail=True)


def delete(actor: str, metastore_id: str, confirm: str) -> None:
    row = store.get(metastore_id)
    if confirm != row["name"]:
        raise store.Invalid(f"type the metastore name ({row['name']}) to confirm; this deletes its catalogs, tables and storage")
    if store.attachments(metastore_id):
        raise store.Conflict("detach every workspace from this metastore before deleting it")
    metastore_server.stop(row)
    store.delete(metastore_id)
    metastore_server.remove_files(row)
    account_store.audit(actor, "metastore.delete", "metastore", row["name"], {"id": row["id"]})


def start(actor: str, metastore_id: str) -> dict[str, Any]:
    row = store.get(metastore_id)
    metastore_server.start_background(row)
    account_store.audit(actor, "metastore.start", "metastore", row["name"], {"id": row["id"]})
    return view(row)


def stop(actor: str, metastore_id: str) -> dict[str, Any]:
    row = store.get(metastore_id)
    metastore_server.stop(row)
    account_store.audit(actor, "metastore.stop", "metastore", row["name"], {"id": row["id"], "attached": [w["slug"] for w in _attached(row["id"])]})
    return view(row)


def attach(actor: str, metastore_id: str, slug: str) -> dict[str, Any]:
    row = store.get(metastore_id)
    env = control.get_env(slug)
    store.attach(slug, metastore_id, actor)
    store.forget_attachment_cache()
    account_store.audit(actor, "metastore.attach", "metastore", row["name"], {"id": row["id"], "workspace": env["slug"]})
    metastore_server.start_background(row)
    return get(metastore_id)


def detach(actor: str, metastore_id: str, slug: str) -> dict[str, Any]:
    row = store.get(metastore_id)
    store.detach(slug, metastore_id)
    store.forget_attachment_cache()
    account_store.audit(actor, "metastore.detach", "metastore", row["name"], {"id": row["id"], "workspace": slug})
    return get(metastore_id)


def on_workspace_deleted(slug: str) -> None:
    """A workspace was deleted: it no longer uses a metastore."""
    store.detach_workspace(slug)
    store.forget_attachment_cache()


def boot() -> None:
    """Proxy start: bring up the servers of metastores that workspaces use (in the background; the proxy does not wait for them)."""
    for row in store.list_metastores():
        if store.attachments(row["id"]):
            metastore_server.start_background(row)
            log.info("starting metastore %s on port %s", row["name"], row["port"])
