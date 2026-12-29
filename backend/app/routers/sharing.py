# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Delta Sharing provider, management side: shares, shared tables, recipients, tokens, activation links, grants, activity and the recipient test.

The open protocol that recipients call lives in app.sharing.server and is mounted here too (/api/sharing/delta). Everything below
/api/sharing except that prefix needs a signed-in user with catalog.read (lists) or catalog.write (changes, tokens, tests).
"""
import re
from contextlib import contextmanager
from typing import Any, Iterator, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app import pagination as pg
from app.auth import rbac
from app.engines.base import EngineError
from app.lake import delta
from app.sharing import access, activation, protocol, signing, tester
from app.sharing.errors import SharingError
from app.sharing.server import endpoint_for
from app.sharing.server import router as protocol_router
from app.pagination_routes import paged
from app.routers.ml_permissions import require_level
from app.routers.settings import require
from app.stores import lake as lake_registry
from app.stores import sharing as store
from app.stores.settings import record_audit

manage = APIRouter(prefix="/api/sharing", tags=["sharing"])
read = require("catalog.read")
write = require("catalog.write")

NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,127}$")
MAX_TOKEN_DAYS = 365  # Databricks: a recipient token is valid for at most one year
DEFAULT_TOKEN_DAYS = 365


# ---------- helpers ----------

@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except store.StoreError as e:
        raise HTTPException(e.status, str(e)) from e
    except (ValueError, EngineError) as e:
        raise HTTPException(400, str(e)) from e


def _audit(p: dict[str, Any], action: str, target_type: str, target_id: str, name: str, details: dict[str, Any] | None = None) -> None:
    record_audit(p["username"], action, target_type, target_id, name, details, actor_id=p["id"])


def _name(value: str, what: str) -> str:
    value = value.strip()
    if not NAME.match(value):
        raise HTTPException(400, f"{what} names use letters, digits, underscores and hyphens, and are at most 128 characters.")
    return value


def _issue(request: Request, recipient: dict[str, Any], days: int | None, p: dict[str, Any], action: str, link_days: int, previous_expire_seconds: int = 0) -> dict[str, Any]:
    """Issue a token and its activation link (or, for `sharing.activation.reissue`, a new link in place of one nobody used). The token is sealed under the link's secret, so the
    answer holds the link and no token. The secret is not stored, logged or audited: it is in the answer only."""
    activation.sweep_expired()
    token, secret = signing.new_token(), activation.new_secret()
    grant = {"secret_hash": activation.secret_hash(secret), "sealed": activation.seal(secret, token), "days": link_days, "by": p["username"]}
    with _errors():
        if action == "sharing.activation.reissue":
            issued = store.reissue_activation(recipient["id"], token, days, grant)
        else:
            issued = store.issue_token(recipient["id"], token, days, previous_expire_seconds=previous_expire_seconds, activation=grant)
    fresh = store.get_recipient(recipient["id"])
    link_expires = fresh["token"]["activation"]["expires_at"]
    details = {"expires_at": issued["expires_at"], "activation_expires_at": link_expires}
    if action == "sharing.activation.reissue":
        _audit(p, action, "recipient", recipient["id"], recipient["name"], details)
    else:
        _audit(p, action, "recipient", recipient["id"], recipient["name"], {"expires_at": issued["expires_at"], **({"previous_token_expires_in_seconds": previous_expire_seconds} if action.endswith("rotate") else {})})
        _audit(p, "sharing.activation.issue", "recipient", recipient["id"], recipient["name"], details)
    return {"recipient": fresh, "activation_url": activation.link_for(str(request.base_url), secret), "activation_expires_at": link_expires,
            "endpoint": endpoint_for(str(request.base_url)), "expires_at": issued["expires_at"]}


def _source(fqn: str, engine: str) -> dict[str, Any]:
    parts = fqn.strip().split(".")
    if len(parts) != 3 or not all(parts):
        raise HTTPException(400, "Name the table as catalog.schema.table.")
    return {"catalog": parts[0], "source_schema": parts[1], "source_table": parts[2], "engine": engine}


def _need(p: dict[str, Any], row: dict[str, Any], level: str) -> None:
    """403 unless `p` holds `level` on the table a share row points at (the resolver in auth/rbac.py)."""
    require_level(p, "table", f"{row['catalog']}.{row['source_schema']}.{row['source_table']}", level)


def _may(p: dict[str, Any], row: dict[str, Any]) -> bool:
    """Does `p` own this share or recipient (made it), or administer the workspace? Databricks lets only the owner and metastore admins act on a share or recipient;
    USE SHARE and USE RECIPIENT delegation is not modelled here."""
    return row["created_by"] == p["username"] or rbac.is_admin(p["id"])


def _mine(p: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The shares or recipients `p` may see: their own, or all for an administrator."""
    return [r for r in rows if _may(p, r)]


def _own_share(p: dict[str, Any], share_id: str) -> dict[str, Any]:
    """The share, or 404 when it does not exist, or 403 when someone else owns it."""
    with _errors():
        share = store.get_share(share_id)
    if not _may(p, share):
        raise HTTPException(403, f"Only the owner of this share ({share['created_by']}) or a workspace administrator can do this.")
    return share


def _own_recipient(p: dict[str, Any], recipient_id: str) -> dict[str, Any]:
    """The recipient, or 404 when it does not exist, or 403 when someone else owns it."""
    with _errors():
        recipient = store.get_recipient(recipient_id)
    if not _may(p, recipient):
        raise HTTPException(403, f"Only the owner of this recipient ({recipient['created_by']}) or a workspace administrator can do this.")
    return recipient


def _need_tables(p: dict[str, Any], share_id: str) -> None:
    """403 unless `p` may manage every table in the share: renaming or deleting a share changes or removes what those tables are shared as."""
    for table in store.share_tables(share_id):
        _need(p, table, "CAN_MANAGE")


def _need_share(p: dict[str, Any], share_id: str) -> None:
    """403 unless `p` owns the share and may manage every table in it."""
    _own_share(p, share_id)
    _need_tables(p, share_id)


def _need_reach(p: dict[str, Any], recipient_id: str) -> None:
    """403 unless `p` owns the recipient and may manage every table in every share granted to it. A token, a profile or a wider address list gives whoever
    holds it the raw files of those tables, so the bar is the one a grant already has."""
    _own_recipient(p, recipient_id)
    for share in store.recipient_shares(recipient_id):
        _need_tables(p, share["id"])


def _live(row: dict[str, Any]) -> dict[str, Any]:
    """What the shared table looks like right now, or why it cannot be served."""
    try:
        dt, _root = protocol.open_delta(row)
        protocol.check_readable(dt)
        meta = dt.metadata()
        blocked = access.policy_block(row) or access.adder_block(row)
        if blocked:
            return {"available": False, "version": None, "partition_columns": [], "change_data_feed": False, "error": blocked}
        return {"available": True, "version": dt.version(), "partition_columns": list(meta.partition_columns),
                "change_data_feed": protocol.cdf_enabled(meta.configuration), "error": None}
    except SharingError as e:
        return {"available": False, "version": None, "partition_columns": [], "change_data_feed": False, "error": e.message}


def _table_view(row: dict[str, Any]) -> dict[str, Any]:
    return {"id": row["id"], "schema": row["schema_name"], "name": row["name"], "shared_as": f"{row['schema_name']}.{row['name']}",
            "source": f"{row['catalog']}.{row['source_schema']}.{row['source_table']}", "engine": row["engine"], "history": row["history"],
            "added_at": row["added_at"], "added_by": row["added_by"], **_live(row)}


# ---------- overview ----------

@manage.get("/info")
def info(request: Request, p: dict[str, Any] = Depends(read)):
    return {"protocol": "Delta Sharing (open protocol)", "endpoint": endpoint_for(str(request.base_url)),
            "file_url_seconds": signing.FILE_URL_TTL_SECONDS, "activation_days": activation.DEFAULT_LINK_DAYS, "activation_max_days": activation.MAX_LINK_DAYS}


@manage.get("/tables", **paged(None))
def available_tables(p: dict[str, Any] = Depends(read)):
    """Delta tables of this workspace that can be added to a share: the DuckDB lake's, and Unity Catalog's on local storage."""
    out = [{"engine": "duckdb", "catalog": r["catalog"], "schema": r["schema"], "name": r["name"]} for r in lake_registry.all_tables()]
    try:
        from app.engines import uc_engine
        for (catalog, schema), tables in uc_engine.snapshot()["tables"].items():
            for t in tables:
                location = urlparse(t.get("storage_location") or "")
                if t.get("data_source_format") == "DELTA" and location.scheme in ("", "file"):
                    out.append({"engine": "uc", "catalog": catalog, "schema": schema, "name": t["name"]})
    except EngineError:
        pass  # the Unity Catalog server is not running: its tables are simply not offered
    out.sort(key=lambda t: (t["engine"], t["catalog"], t["schema"], t["name"]))  # the Unity Catalog snapshot has no fixed order: a page boundary must fall the same way twice
    return [t for t in out if rbac.can_object(p["id"], "table", f"{t['catalog']}.{t['schema']}.{t['name']}", "CAN_MANAGE")]  # only what the caller may share


# ---------- shares ----------

class ShareIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    comment: str = Field("", max_length=2000)


class SharePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=128)
    comment: str | None = Field(None, max_length=2000)


@manage.get("/shares", **paged(None))
def list_shares(p: dict[str, Any] = Depends(read)):
    return _mine(p, store.list_shares())


@manage.post("/shares", status_code=201)
def create_share(body: ShareIn, p: dict[str, Any] = Depends(write)):
    with _errors():
        share = store.create_share(_name(body.name, "Share"), body.comment.strip(), p["username"])
    _audit(p, "sharing.share.create", "share", share["id"], share["name"])
    return share


@manage.get("/shares/{share_id}", **paged("tables"))
def get_share(share_id: str, p: dict[str, Any] = Depends(read)):
    share = _own_share(p, share_id)
    tables = [t for t in store.share_tables(share_id) if rbac.can_object(p["id"], "table", f"{t['catalog']}.{t['source_schema']}.{t['source_table']}", "CAN_VIEW")]
    return {"share": share, "tables": [_table_view(t) for t in tables], "recipients": store.share_recipients(share_id)}


@manage.patch("/shares/{share_id}")
def update_share(share_id: str, body: SharePatch, p: dict[str, Any] = Depends(write)):
    _need_share(p, share_id)
    with _errors():
        share = store.update_share(share_id, _name(body.name, "Share") if body.name is not None else None, body.comment.strip() if body.comment is not None else None)
    _audit(p, "sharing.share.update", "share", share_id, share["name"])
    return share


@manage.delete("/shares/{share_id}", status_code=204)
def delete_share(share_id: str, p: dict[str, Any] = Depends(write)):
    _need_share(p, share_id)
    with _errors():
        share = store.delete_share(share_id)
    _audit(p, "sharing.share.delete", "share", share_id, share["name"])


class TableIn(BaseModel):
    table: str = Field(min_length=5, description="catalog.schema.table")
    engine: Literal["duckdb", "uc"] = "duckdb"
    schema_name: str | None = Field(None, max_length=128, description="schema name recipients see (default: the table's schema)")
    name: str | None = Field(None, max_length=128, description="table name recipients see (default: the table's name)")
    history: bool = False


@manage.post("/shares/{share_id}/tables", status_code=201)
def add_table(share_id: str, body: TableIn, p: dict[str, Any] = Depends(write)):
    _own_share(p, share_id)
    require_level(p, "table", body.table.strip(), "CAN_MANAGE")
    source = _source(body.table, body.engine)
    schema_name = _name(body.schema_name or source["source_schema"], "Schema")
    name = _name(body.name or source["source_table"], "Table")
    candidate = {**source, "schema_name": schema_name, "name": name}
    blocked = access.policy_block(candidate)
    if blocked:
        raise HTTPException(400, blocked)
    try:
        dt, _root = protocol.open_delta(candidate)
        protocol.check_readable(dt)
        table_uid = dt.metadata().id
    except SharingError as e:
        raise HTTPException(404 if e.status == 404 else 400, f"{body.table} cannot be shared: {e.message}") from e
    with _errors():
        row = store.add_share_table(share_id, schema_name=schema_name, name=name, history=body.history, by=p["username"], table_uid=table_uid, **source)
    _audit(p, "sharing.table.add", "share", share_id, store.get_share(share_id)["name"], {"table": body.table, "as": f"{schema_name}.{name}", "history": body.history})
    return _table_view(row)


class TablePatch(BaseModel):
    history: bool


@manage.patch("/shares/{share_id}/tables/{table_id}")
def set_table_history(share_id: str, table_id: str, body: TablePatch, p: dict[str, Any] = Depends(write)):
    _own_share(p, share_id)
    with _errors():
        _need(p, store.get_share_table(share_id, table_id), "CAN_MANAGE")
        row = store.set_history(share_id, table_id, body.history)
    _audit(p, "sharing.table.history", "share", share_id, store.get_share(share_id)["name"], {"table": f"{row['schema_name']}.{row['name']}", "history": body.history})
    return _table_view(row)


@manage.delete("/shares/{share_id}/tables/{table_id}", status_code=204)
def remove_table(share_id: str, table_id: str, p: dict[str, Any] = Depends(write)):
    _own_share(p, share_id)
    with _errors():
        _need(p, store.get_share_table(share_id, table_id), "CAN_MANAGE")
        row = store.remove_share_table(share_id, table_id)
    _audit(p, "sharing.table.remove", "share", share_id, store.get_share(share_id)["name"], {"table": f"{row['schema_name']}.{row['name']}"})


@manage.put("/shares/{share_id}/recipients/{recipient_id}", status_code=204)
def grant(share_id: str, recipient_id: str, p: dict[str, Any] = Depends(write)):
    _own_share(p, share_id)
    _own_recipient(p, recipient_id)
    with _errors():
        for table in store.share_tables(share_id):
            _need(p, table, "CAN_MANAGE")
        for table in store.share_tables(share_id):
            blocked = access.policy_block(table)
            if blocked:
                raise HTTPException(400, f"Cannot grant this share: {table['schema_name']}.{table['name']} cannot be shared now. {blocked}")
        added = store.grant(share_id, recipient_id, p["username"])
        share, recipient = store.get_share(share_id), store.get_recipient(recipient_id)
    if added:  # granting again changes nothing, so it leaves no second audit row
        _audit(p, "sharing.share.grant", "share", share_id, share["name"], {"recipient": recipient["name"]})


@manage.delete("/shares/{share_id}/recipients/{recipient_id}", status_code=204)
def revoke(share_id: str, recipient_id: str, p: dict[str, Any] = Depends(write)):
    with _errors():
        share, recipient = store.get_share(share_id), store.get_recipient(recipient_id)
    if not (_may(p, share) or _may(p, recipient)):  # either side may end an access; nobody else may cut a partner off
        raise HTTPException(403, f"Only the owner of the share ({share['created_by']}), the owner of the recipient ({recipient['created_by']}) or a workspace administrator can revoke this access.")
    with _errors():
        store.revoke(share_id, recipient_id)
    _audit(p, "sharing.share.revoke", "share", share_id, share["name"], {"recipient": recipient["name"]})


# ---------- recipients ----------

class RecipientIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    comment: str = Field("", max_length=2000)
    expiry_days: int = Field(DEFAULT_TOKEN_DAYS, ge=1, le=MAX_TOKEN_DAYS, description="lifetime of each token issued to this recipient, at most one year like Databricks")
    ip_allow: list[str] = Field(default_factory=list, max_length=100)
    activation_days: int = Field(activation.DEFAULT_LINK_DAYS, ge=1, le=activation.MAX_LINK_DAYS, description="how long the activation link can be opened")


class RecipientPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=128)
    comment: str | None = Field(None, max_length=2000)
    expiry_days: int | None = Field(None, ge=1, le=MAX_TOKEN_DAYS)
    ip_allow: list[str] | None = Field(None, max_length=100)


class TokenIn(BaseModel):
    expiry_days: int | None = Field(None, ge=1, le=MAX_TOKEN_DAYS)
    existing_token_expire_in_seconds: int = Field(0, ge=0, le=MAX_TOKEN_DAYS * 86400, description="how long the token being replaced keeps working; 0 ends it at once")
    activation_days: int = Field(activation.DEFAULT_LINK_DAYS, ge=1, le=activation.MAX_LINK_DAYS, description="how long the activation link can be opened")


@manage.get("/recipients", **paged(None))
def list_recipients(p: dict[str, Any] = Depends(read)):
    activation.sweep_expired()
    return _mine(p, store.list_recipients())


@manage.post("/recipients", status_code=201)
def create_recipient(body: RecipientIn, request: Request, p: dict[str, Any] = Depends(write)):
    """Create a recipient and issue its first token. The token is sealed: the answer carries the activation link, which the recipient opens once to download the credential file."""
    with _errors():
        recipient = store.create_recipient(_name(body.name, "Recipient"), body.comment.strip(), body.expiry_days, access.normalize_allow_list(body.ip_allow), p["username"])
    _audit(p, "sharing.recipient.create", "recipient", recipient["id"], recipient["name"], {"expiry_days": body.expiry_days, "ip_allow": recipient["ip_allow"]})
    return _issue(request, recipient, recipient["token_days"], p, "sharing.token.issue", body.activation_days)


@manage.get("/recipients/{recipient_id}", **paged("shares"))
def get_recipient(recipient_id: str, p: dict[str, Any] = Depends(read)):
    _own_recipient(p, recipient_id)
    activation.sweep_expired()
    with _errors():
        return {"recipient": store.get_recipient(recipient_id), "shares": store.recipient_shares(recipient_id)}


@manage.patch("/recipients/{recipient_id}")
def update_recipient(recipient_id: str, body: RecipientPatch, p: dict[str, Any] = Depends(write)):
    _need_reach(p, recipient_id)
    fields: dict[str, Any] = {}
    if body.name is not None:
        fields["name"] = _name(body.name, "Recipient")
    if body.comment is not None:
        fields["comment"] = body.comment.strip()
    if body.expiry_days is not None:
        fields["token_days"] = body.expiry_days
    with _errors():
        if body.ip_allow is not None:
            fields["ip_allow"] = access.normalize_allow_list(body.ip_allow)
        recipient = store.update_recipient(recipient_id, fields)
    _audit(p, "sharing.recipient.update", "recipient", recipient_id, recipient["name"], {k: v for k, v in fields.items()})
    return recipient


@manage.delete("/recipients/{recipient_id}", status_code=204)
def delete_recipient(recipient_id: str, p: dict[str, Any] = Depends(write)):
    _need_reach(p, recipient_id)
    with _errors():
        recipient = store.delete_recipient(recipient_id)
    _audit(p, "sharing.recipient.delete", "recipient", recipient_id, recipient["name"])


@manage.post("/recipients/{recipient_id}/token")
def rotate_token(recipient_id: str, request: Request, body: TokenIn | None = None, p: dict[str, Any] = Depends(write)):
    """Issue a token and its activation link. The recipient's earlier token stops working at once, or after `existing_token_expire_in_seconds` (rotation with a grace period, as in
    Databricks). An earlier token whose link was never opened ends at once, and so does its link."""
    _need_reach(p, recipient_id)
    with _errors():
        recipient = store.get_recipient(recipient_id)
    days = (body.expiry_days if body is not None else None) or recipient["token_days"] or DEFAULT_TOKEN_DAYS
    return _issue(request, recipient, days, p, "sharing.token.rotate" if recipient["token"]["status"] != "none" else "sharing.token.issue",
                  body.activation_days if body is not None else activation.DEFAULT_LINK_DAYS, body.existing_token_expire_in_seconds if body is not None else 0)


@manage.delete("/recipients/{recipient_id}/token", status_code=204)
def revoke_token(recipient_id: str, p: dict[str, Any] = Depends(write)):
    _own_recipient(p, recipient_id)
    with _errors():
        recipient = store.get_recipient(recipient_id)
        revoked = store.revoke_tokens(recipient_id)  # also ends an activation link nobody opened yet
    if revoked:  # revoking a recipient that has no working token changes nothing, so it leaves no second audit row
        _audit(p, "sharing.token.revoke", "recipient", recipient_id, recipient["name"])


class ReissueIn(BaseModel):
    activation_days: int = Field(activation.DEFAULT_LINK_DAYS, ge=1, le=activation.MAX_LINK_DAYS, description="how long the new activation link can be opened")


@manage.post("/recipients/{recipient_id}/activation")
def reissue_activation(recipient_id: str, request: Request, body: ReissueIn | None = None, p: dict[str, Any] = Depends(write)):
    """A new activation link for a credential nobody downloaded yet (the link is pending or expired). The old link stops working. The recipient's other tokens are not touched.
    409 once the credential was downloaded: rotate the token instead."""
    _need_reach(p, recipient_id)
    with _errors():
        recipient = store.get_recipient(recipient_id)
    return _issue(request, recipient, recipient["token_days"] or DEFAULT_TOKEN_DAYS, p, "sharing.activation.reissue", body.activation_days if body is not None else activation.DEFAULT_LINK_DAYS)


class RecipientTest(BaseModel):
    share: str | None = None
    schema_name: str | None = None
    table: str | None = None
    limit: int = Field(100, ge=1, le=10000)


@manage.post("/recipients/{recipient_id}/test")
def test_recipient(recipient_id: str, request: Request, body: RecipientTest | None = None, p: dict[str, Any] = Depends(write)):
    """Read the recipient's first shared table (or the one named) with the delta-sharing Python client, over HTTP, as the recipient would."""
    _own_recipient(p, recipient_id)
    for share in store.recipient_shares(recipient_id):  # the test reads the recipient's tables
        for table in store.share_tables(share["id"]):
            _need(p, table, "CAN_READ")
    body = body or RecipientTest()
    with _errors():
        recipient = store.get_recipient(recipient_id)
    target = {"share": body.share, "schema": body.schema_name, "name": body.table} if body.share and body.schema_name and body.table else None
    token = signing.new_token()
    store.issue_token(recipient_id, token, None, purpose="test")
    try:
        result = tester.run(tester.loopback_endpoint(str(request.base_url)), token, target, body.limit)
    finally:
        store.revoke_tokens(recipient_id, "test")
    _audit(p, "sharing.recipient.test", "recipient", recipient_id, recipient["name"], {"ok": result["ok"], "stage": result["stage"]})
    return result


# ---------- activity ----------

@manage.get("/activity", **paged("items", mode="native", default=100, maximum=500))
def activity(request: Request, recipient: str | None = None, share: str | None = None, table: str | None = None, operation: str | None = None,
             outcome: Literal["ok", "denied", "error"] | None = None, limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0),
             p: dict[str, Any] = Depends(read)):
    hidden = [(s["name"], t["schema_name"], t["name"]) for s in store.list_shares() for t in store.share_tables(s["id"])
              if not rbac.can_object(p["id"], "table", f"{t['catalog']}.{t['source_schema']}.{t['source_table']}", "CAN_VIEW")]
    owner = None if rbac.is_admin(p["id"]) else p["username"]  # what recipients did is for the owner of the recipient (and administrators)
    pager = pg.from_request(request, default=100, maximum=500, exclusive=("offset",))
    if pager.active:  # page_size / page_token: newest first by id, so requests logged while someone pages never shift a page; the hidden and owner filters run in SQL before the limit
        found = store.list_activity(recipient=recipient, share=share, table=table, operation=operation, outcome=outcome, limit=pager.size + 1, offset=0, hidden=hidden, owner=owner,
                                    after=pg.sql_after(["id"], pager))
        items, token = pg.keyset_finish(pager, found["items"], lambda r: [r["id"]])
        return {"total": found["total"], "items": items, **({pg.NEXT_TOKEN: token} if token else {})}
    return store.list_activity(recipient=recipient, share=share, table=table, operation=operation, outcome=outcome, limit=limit, offset=offset, hidden=hidden, owner=owner)


router = APIRouter()
router.include_router(manage)
router.include_router(protocol_router)
router.include_router(activation.router)
