# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Managed PostgreSQL logical replication: publish changes out of the managed instance (server settings with an explicit restart, publications, slots, the subscriber login) and
migrate an external PostgreSQL in while keeping it in sync until cutover (subscriptions, the cutover helper). Every route needs `engines.manage` (a subscription's source,
a slot and a login are administration, not data) and every change is audited without the source's password. Logic lives in `app/lakebase/replication.py` and
`app/lakebase/subscriptions.py`."""
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, SecretStr

from app.lakebase import deps, replication, subscriptions
from app.lakebase.errors import LakebaseError
from app.lakebase.instances import Instance
from app.pagination_routes import bounded

router = APIRouter(prefix="/api/lakebase", tags=["lakebase"])

DatabaseQuery = Query(default=None, max_length=63, description="Database to work in; the instance's own when omitted.")


class SettingsIn(BaseModel):
    publishing: bool | None = None
    max_wal_senders: int | None = None
    max_replication_slots: int | None = None
    max_slot_wal_keep_gb: int | None = None


class RestartIn(BaseModel):
    confirm: bool = False


class TableRef(BaseModel):
    schema_name: str = Field(alias="schema", min_length=1, max_length=63)
    name: str = Field(min_length=1, max_length=63)


class PublicationIn(BaseModel):
    name: str = Field(min_length=1, max_length=63)
    database: str | None = Field(default=None, max_length=63)
    mode: Literal["tables", "schemas", "all_tables"] = "tables"
    tables: list[TableRef] = Field(default_factory=list, max_length=replication.TABLE_LIMIT)
    schemas: list[str] = Field(default_factory=list, max_length=replication.LIST_LIMIT)
    publish: list[Literal["insert", "update", "delete", "truncate"]] = Field(default=["insert", "update", "delete", "truncate"])
    via_root: bool = False


class SourceIn(BaseModel):
    host: str = Field(min_length=1, max_length=253)
    port: int = Field(default=5432, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=63)
    user: str = Field(min_length=1, max_length=63)
    password: SecretStr = Field(min_length=1, max_length=1000)
    sslmode: Literal["disable", "prefer", "require", "verify-ca", "verify-full"] = "require"

    def resolve(self) -> subscriptions.Source:
        return subscriptions.source(self.host, self.port, self.database, self.user, self.password.get_secret_value(), self.sslmode)


class SourceTestIn(BaseModel):
    database: str | None = Field(default=None, max_length=63)
    source: SourceIn
    publications: list[str] = Field(default_factory=list, max_length=20)


class SubscriptionIn(BaseModel):
    name: str = Field(min_length=1, max_length=63)
    database: str | None = Field(default=None, max_length=63)
    source: SourceIn
    publications: list[str] = Field(min_length=1, max_length=20)
    copy_data: bool = True
    enabled: bool = True
    slot_name: str | None = Field(default=None, max_length=63)


class EnabledIn(BaseModel):
    database: str | None = Field(default=None, max_length=63)
    enabled: bool


class RefreshIn(BaseModel):
    database: str | None = Field(default=None, max_length=63)
    copy_data: bool = True


def _typed(confirm: str, expected: str, what: str) -> None:
    if confirm != expected:
        raise LakebaseError(f"Type the {what} ({expected}) to confirm.", code="confirmation_required")


# ------------------------------------------------------------------------------------------------------------- server settings

@router.get("/{instance}/replication")
def status(database: str | None = DatabaseQuery, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """The replication settings of the server, whether a restart is waiting, who can reach it as a subscriber and the state of the subscriber login. `available: false` with a reason while it is stopped."""
    return replication.status(inst, database)


@router.put("/{instance}/replication/settings")
def set_settings(body: SettingsIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Choose whether this instance publishes changes (`wal_level = logical`) and the limits. The settings are written and the server reloads; `wal_level` and the slot and
    sender counts apply after a restart, which is the separate `restart` call. Sending the values already set answers `changed: false`."""
    patch = body.model_dump()
    with deps.audited(p, "lakebase.replication.settings", inst, patch):
        out = replication.apply_settings(inst, patch)
    if out["changed"]:
        deps.audit(p, "lakebase.replication.settings", inst, patch)
    return {**out, **replication.status(inst)}


@router.post("/{instance}/replication/restart")
def restart(body: RestartIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Restart the server so the pending replication settings apply. Every connection is dropped. `confirm` must be true. Refused when no setting is waiting."""
    if not body.confirm:
        raise LakebaseError("Confirm the restart: every open connection to this instance is dropped.", code="confirmation_required")
    with deps.audited(p, "lakebase.replication.restart", inst, {}):
        out = replication.restart(inst)
    deps.audit(p, "lakebase.replication.restart", inst)
    return {**out, **replication.status(inst)}


@router.get("/{instance}/replication/connection")
def connection(database: str | None = DatabaseQuery, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """What a subscriber on this machine needs: address, database, login and a CREATE SUBSCRIPTION statement to start from. The password is never part of it."""
    return replication.connection(inst, database)


# ------------------------------------------------------------------------------------------------------------- the subscriber login

@router.post("/{instance}/replication/role")
def issue_role(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Create the replication login or give it a new password. The password is in the answer once and stored nowhere; open sessions of the login end."""
    with deps.audited(p, "lakebase.replication.role.issue", inst, {"role": replication.ROLE}):
        out = replication.issue_role(inst)
    deps.audit(p, "lakebase.replication.role.issue", inst, {"role": replication.ROLE, "created": out["created"]})
    return out


@router.delete("/{instance}/replication/role")
def drop_role(confirm: str = Query(default="", max_length=63), inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Drop the replication login; the typed name must equal `lakebase_replication`. A subscriber using it stops. Already absent answers `dropped: false`."""
    _typed(confirm, replication.ROLE, "login name")
    with deps.audited(p, "lakebase.replication.role.drop", inst, {"role": replication.ROLE}):
        out = replication.drop_role(inst)
    if out["dropped"]:
        deps.audit(p, "lakebase.replication.role.drop", inst, {"role": replication.ROLE})
    return out


# ------------------------------------------------------------------------------------------------------------- publications and slots

@router.get("/{instance}/replication/publications", **bounded("at most replication.LIST_LIMIT (200) publications of one database, cut in SQL; `truncated` says when more exist"))
def list_publications(database: str | None = DatabaseQuery, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """The publications of a database with their operations, owner, schemas and a sample of their tables."""
    return replication.list_publications(inst, database)


@router.get("/{instance}/replication/tables", **bounded("at most replication.TABLE_LIMIT (500) tables of one database, cut in SQL; `truncated` says when more exist"))
def list_tables(database: str | None = DatabaseQuery, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """The tables a publication can contain, with whether each has a primary key and which publications hold it."""
    return replication.tables(inst, database)


@router.post("/{instance}/replication/publications")
def create_publication(body: PublicationIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Create a publication as the administrator role: for chosen tables, every table of chosen schemas, or all tables. A name that exists answers `created: false`.
    `warnings` lists tables whose updates or deletes cannot be published."""
    details = {"publication": body.name, "database": body.database, "mode": body.mode, "tables": len(body.tables), "schemas": body.schemas, "publish": body.publish}
    with deps.audited(p, "lakebase.replication.publication.create", inst, details):
        out = replication.create_publication(inst, body.database, body.name, body.mode, [{"schema": t.schema_name, "name": t.name} for t in body.tables], body.schemas,
                                             body.publish, body.via_root)
    if out["created"]:
        deps.audit(p, "lakebase.replication.publication.create", inst, details)
    return out


@router.delete("/{instance}/replication/publications/{name}")
def drop_publication(name: str, confirm: str = Query(default="", max_length=63), database: str | None = DatabaseQuery,
                     inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Drop a publication; the typed name must equal `name`. Subscribers that still use it report an error. Already absent answers `dropped: false`."""
    _typed(confirm, name, "publication name")
    details = {"publication": name, "database": database}
    with deps.audited(p, "lakebase.replication.publication.drop", inst, details):
        out = replication.drop_publication(inst, database, name)
    if out["dropped"]:
        deps.audit(p, "lakebase.replication.publication.drop", inst, details)
    return out


@router.get("/{instance}/replication/slots", **bounded("at most replication.LIST_LIMIT (200) slots, cut in SQL (the server itself allows at most max_replication_slots, 100 here)"))
def list_slots(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Every replication slot with its reader's lag and the WAL it holds back."""
    return replication.list_slots(inst)


@router.delete("/{instance}/replication/slots/{name}")
def drop_slot(name: str, confirm: str = Query(default="", max_length=63), inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Drop an inactive slot; the typed name must equal `name`. A slot in use is refused. Already absent answers `dropped: false`."""
    _typed(confirm, name, "slot name")
    with deps.audited(p, "lakebase.replication.slot.drop", inst, {"slot": name}):
        out = replication.drop_slot(inst, name)
    if out["dropped"]:
        deps.audit(p, "lakebase.replication.slot.drop", inst, {"slot": name})
    return out


# ------------------------------------------------------------------------------------------------------------- subscriptions

@router.post("/{instance}/replication/source/test")
def test_source(body: SourceTestIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Read-only checks of an external PostgreSQL as a source: it answers, wal_level is logical, the role may replicate, the publications exist, and the published tables exist
    here. Nothing is created on the source. The host is judged like every outbound address (LAKEHOUSE_FETCH_ALLOW_HOSTS lists deliberate private ones)."""
    return subscriptions.inspect_source(inst, body.database, body.source.resolve(), body.publications)


@router.get("/{instance}/replication/subscriptions", **bounded("at most subscriptions.LIST_LIMIT (200) subscriptions of one database, cut in SQL; `truncated` says when more exist"))
def list_subscriptions(database: str | None = DatabaseQuery, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """The subscriptions of a database with their source, state, progress per table and apply worker."""
    return subscriptions.list_subscriptions(inst, database)


@router.post("/{instance}/replication/subscriptions")
def create_subscription(body: SubscriptionIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Create a subscription that copies the published tables of an external PostgreSQL and then follows its changes. The source's password is sealed in the vault and
    kept in a mode 0600 password file, never in the connection string PostgreSQL stores. The published tables must exist here already."""
    details = {"subscription": body.name, "database": body.database, "source_host": body.source.host, "source_port": body.source.port, "source_database": body.source.database,
               "source_user": body.source.user, "publications": body.publications, "copy_data": body.copy_data}
    with deps.audited(p, "lakebase.replication.subscription.create", inst, details):
        out = subscriptions.create(inst, body.database, body.name, body.source.resolve(), body.publications, copy_data=body.copy_data, enabled=body.enabled, slot_name=body.slot_name)
    deps.audit(p, "lakebase.replication.subscription.create", inst, details)
    return out


@router.patch("/{instance}/replication/subscriptions/{name}")
def set_subscription_enabled(name: str, body: EnabledIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Enable or disable a subscription. A disabled one keeps its slot on the source, which then holds WAL back until it is enabled or dropped."""
    details = {"subscription": name, "database": body.database, "enabled": body.enabled}
    with deps.audited(p, "lakebase.replication.subscription.enable", inst, details):
        out = subscriptions.set_enabled(inst, body.database, name, body.enabled)
    deps.audit(p, "lakebase.replication.subscription.enable", inst, details)
    return out


@router.post("/{instance}/replication/subscriptions/{name}/refresh")
def refresh_subscription(name: str, body: RefreshIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Pick up tables added to the source's publication (they must exist here first); copies their rows unless `copy_data` is false."""
    details = {"subscription": name, "database": body.database, "copy_data": body.copy_data}
    with deps.audited(p, "lakebase.replication.subscription.refresh", inst, details):
        out = subscriptions.refresh(inst, body.database, name, body.copy_data)
    deps.audit(p, "lakebase.replication.subscription.refresh", inst, details)
    return out


@router.get("/{instance}/replication/subscriptions/{name}/cutover")
def cutover(name: str, database: str | None = DatabaseQuery, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """The cutover helper: whether every table is ready and the apply worker runs, how far the source is ahead, and the statements that move the sequences. Informational:
    it changes nothing and never stops the source."""
    return subscriptions.cutover(inst, database, name)


@router.delete("/{instance}/replication/subscriptions/{name}")
def drop_subscription(name: str, confirm: str = Query(default="", max_length=63), force_local: bool = Query(default=False), database: str | None = DatabaseQuery,
                      inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Drop a subscription and its slot on the source; the typed name must equal `name`. With `force_local` the slot is left on the source (it is unreachable or gone) and the
    answer names it. Already absent answers `dropped: false`."""
    _typed(confirm, name, "subscription name")
    details = {"subscription": name, "database": database, "force_local": force_local}
    with deps.audited(p, "lakebase.replication.subscription.drop", inst, details):
        out = subscriptions.drop(inst, database, name, force_local)
    if out["dropped"]:
        deps.audit(p, "lakebase.replication.subscription.drop", inst, {**details, "slot_left_on_source": out["slot_left_on_source"]})
    return out
