# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Privileges on the objects of a shared metastore, enforced for the `uc` engine.

Unity Catalog OSS runs with authorization off, so a workspace attached to a shared metastore (Account console > Metastores) is
protected here instead: grants and owners live in the metastore's own store (`app/stores/metastores.py`, shared by every attached
workspace) and the engine checks them before it reads, writes or creates anything.

Rules (the privilege names are the ones in Catalog > Permissions; the decision is the workspace resolver's, `rbac.decide_object`, fed with the metastore's
own grants and owners, so a grant means here what it means for a workspace's own tables):
* Workspace admins (`admin.manage`) and data stewards (`catalog.admin`) are not restricted, and neither is the owner when authentication is off.
* Everyone else needs a grant or ownership: a shared metastore never reads as open. A grant on a catalog or schema applies to what it contains.
* A principal matches by user name and by the names of the groups the user belongs to (nested groups included), or the grant names `account users`.
* MANAGE on an object (or an ancestor) allows every action on it, so does owning it or an ancestor; ALL PRIVILEGES allows everything but MANAGE (reading, changing, creating), as in Databricks.
* Privileges map to the resolver's levels: SELECT reads, MODIFY and INSERT change data (and include reading), CREATE TABLE, CREATE SCHEMA and CREATE VOLUME let
  a person create inside the container (not read what is already there), MANAGE or ownership changes or drops an object and its permissions. Creating
  catalogs and changing credentials or external locations needs workspace admin.
* Whoever creates an object owns it.

Not enforced: reading or writing volume files, registered models, and anything done directly against the server's port (UC OSS itself has no authorization).
Listing names and the raw REST proxy's reads show a person only the catalogs, schemas and tables they may see (`routers/uc.py`).
"""
from typing import Any

from app.auth import config as auth_config
from app.auth import data_access, rbac
from app.engines.base import EngineError
from app.governance.context import Identity, current_identity
from app.lake import uc_server
from app.stores import metastores as store
from app.stores import settings as settings_store


class Denied(EngineError):
    """The caller lacks a privilege on the shared metastore's object (HTTP 403 where it surfaces)."""


def metastore() -> dict[str, str] | None:
    """{"id", "name"} of the shared metastore this workspace is attached to, else None (nothing is enforced without one)."""
    return uc_server.attached()


def identity() -> Identity:
    try:
        return current_identity()
    except settings_store.StoreError:
        return Identity(None, "anonymous", anonymous=True)  # no resolvable principal: the most restrictive view


def unrestricted(ident: Identity) -> bool:
    return ident.admin or (ident.anonymous and not auth_config.enabled())


def allowed(ident: Identity, metastore_id: str, fqn: str, privileges: tuple[str, ...]) -> bool:
    """Whether `ident` may act on `fqn`: the resolver's answer for the level the privileges stand for, from the metastore's grants and owners."""
    if unrestricted(ident):
        return True
    if not ident.principal_id:
        return False
    return rbac.decide_object(ident.principal_id, data_access.kind_of(fqn), fqn, data_access.level_for(privileges), source=data_access.MetastoreSource(metastore_id, fqn),
                              privilege=privileges[0] if privileges else None).allowed


def _deny(ident: Identity, meta: dict[str, str], fqn: str, needs: str, action: str) -> Denied:
    try:
        settings_store.record_audit(ident.username, "metastore.denied", "metastore", meta["id"], meta["name"],
                                    {"object": fqn, "privilege": needs, "action": action}, outcome="denied", actor_id=ident.principal_id)
    except settings_store.StoreError:
        pass
    return Denied(f"Permission denied: {ident.username} needs {needs} on {fqn or 'the metastore'} to {action} "
                       f"(shared metastore {meta['name']}). Ask the owner to grant it in Catalog > Permissions.")


def require(fqn: str, privileges: tuple[str, ...], action: str) -> None:
    """No-op unless this workspace is attached to a shared metastore; else raise EngineError when the caller lacks the privilege."""
    meta = metastore()
    if meta is None:
        return
    ident = identity()
    if not allowed(ident, meta["id"], fqn, privileges):
        raise _deny(ident, meta, fqn, " or ".join(privileges) or "MANAGE", action)


def require_admin(action: str) -> None:
    meta = metastore()
    if meta is None:
        return
    ident = identity()
    if not unrestricted(ident):
        raise _deny(ident, meta, "", "workspace admin rights", action)


def read_table(catalog: str, schema: str, name: str) -> None:
    require(f"{catalog}.{schema}.{name}", ("SELECT",), "read it")


def modify_table(fqn: str, action: str) -> None:
    require(fqn, ("MODIFY", "INSERT"), action)


def create_table(catalog: str, schema: str, name: str) -> None:
    require(f"{catalog}.{schema}", ("CREATE TABLE",), f"create table {name} in {catalog}.{schema}")


def create_schema(catalog: str, name: str) -> None:
    require(catalog, ("CREATE SCHEMA",), f"create schema {name} in {catalog}")


def create_volume(catalog: str, schema: str, name: str) -> None:
    require(f"{catalog}.{schema}", ("CREATE VOLUME",), f"create volume {name} in {catalog}.{schema}")


def manage(fqn: str, action: str) -> None:
    """Ownership or MANAGE: changing or dropping an object, changing its permissions."""
    require(fqn, (), action)


def can_manage(fqn: str) -> bool:
    meta = metastore()
    return meta is None or allowed(identity(), meta["id"], fqn, ())


def record_owner(fqn: str) -> None:
    """The caller owns what they just created (an existing owner is kept)."""
    meta = metastore()
    ident = identity()
    if meta is not None and not (ident.anonymous and auth_config.enabled()):
        store.set_owner_if_new(meta["id"], fqn, ident.username)


def forget(fqn: str) -> None:
    """The object (and what it contains) was dropped."""
    meta = metastore()
    if meta is not None:
        store.forget_object(meta["id"], fqn)


# ---- the raw REST proxy (`/api/uc/*`) ----

_CONTAINERS = ("catalogs", "schemas", "tables", "volumes", "functions")


def authorize_rest(method: str, resource: str, path: str, body: Any) -> str | None:
    """Check a mutation sent through the REST proxy; returns the fqn of a newly created object so the caller can record its owner."""
    if method == "GET":
        return None
    if resource == "models":
        return None  # registered models have no privileges of their own here
    if resource not in _CONTAINERS:
        require_admin(f"change {resource}")
        return None
    name = path.strip("/")
    if method == "POST" and not name and isinstance(body, dict):
        info = body["function_info"] if isinstance(body.get("function_info"), dict) else body
        catalog, schema, leaf = info.get("catalog_name"), info.get("schema_name"), info.get("name") or ""
        fqn = ".".join(p for p in (catalog, schema, leaf) if p)
        if resource == "catalogs":
            require_admin(f"create catalog {leaf}")
        elif resource == "schemas":
            create_schema(catalog or "", leaf)
        elif resource == "tables":
            create_table(catalog or "", schema or "", leaf)
        elif resource == "volumes":
            create_volume(catalog or "", schema or "", leaf)
        else:
            require(f"{catalog}.{schema}", ("CREATE FUNCTION",), f"create function {leaf}")
        return fqn
    manage(name, f"change {resource}/{name}")
    return None


def table(access: str, catalog: str, schema: str, name: str) -> None:
    """The check a Delta operation on a UC table needs: access is "read", "write" or "manage"."""
    fqn = f"{catalog}.{schema}.{name}"
    if access == "read":
        read_table(catalog, schema, name)
    elif access == "write":
        modify_table(fqn, f"change the data of {fqn}")
    else:
        manage(fqn, f"change {fqn}")
