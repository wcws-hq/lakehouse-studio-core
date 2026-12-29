# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What a dropped object leaves behind, removed in one place.

Dropping a securable ends its owner, grants, tags, comments, masks, row filters, favorites, recents, quality and profiling configuration, contracts, maintenance policy,
Discover decisions and glossary links, as in Databricks: an object created later under the same name is a new securable and starts clean. `cleanup` does the removal and
audits one `catalog.drop.cleanup` row with the counts.

Two entry points call it:

* the governed engine, after a DROP typed as SQL succeeded (`GovernedEngine.execute`: the SQL editor, notebooks, jobs, dashboards, the Unity Catalog and catalog APIs all pass
  through it): `before` records which named objects exist, `after` cleans those that existed and are gone;
* the catalog and Unity Catalog routes that drop through the engine's own API rather than a statement (Delta tables, catalogs, shared metastores).

Code that replaces an object by dropping and recreating it (Visual Data Prep, the Document Intelligence results view) keeps owner and grants: it runs its statements inside
`keeping_metadata()`, and a script that drops and recreates the object in one call leaves nothing to clean because the object exists afterwards. Ingestion, dbt, Marketplace
installs and Delta conversions run on the raw engine and never reach this module; `CREATE OR REPLACE` is not a DROP.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator

from app.engines.base import EngineError, quote_string
from app.governance import rewrite
from app.governance.context import Identity
from app.stores import catalog as catalog_store
from app.stores import contracts as contracts_store
from app.stores import discover as discover_store
from app.stores import kg as kg_store
from app.stores import maintenance as maintenance_store
from app.stores import ml as ml_store
from app.stores import settings as settings_store

_keeping: ContextVar[bool] = ContextVar("drop_cleanup_keeping", default=False)

_PROBES = {
    "table": ("information_schema.tables", ("table_catalog", "table_schema", "table_name")),
    "view": ("information_schema.tables", ("table_catalog", "table_schema", "table_name")),
    "schema": ("information_schema.schemata", ("catalog_name", "schema_name")),
    "catalog": ("information_schema.schemata", ("catalog_name",)),
    "volume": ("information_schema.volumes", ("volume_catalog", "volume_schema", "volume_name")),
    "function": ("information_schema.routines", ("routine_catalog", "routine_schema", "routine_name")),
}
_ACL_KIND = {"table": "table", "view": "table", "schema": "schema", "catalog": "catalog"}


@contextmanager
def keeping_metadata() -> Iterator[None]:
    """Inside this block a DROP run through the governed engine keeps the owner, grants, tags and policies of the object: the caller drops it only to create it again."""
    token = _keeping.set(True)
    try:
        yield
    finally:
        _keeping.reset(token)


def _exists(inner: Any, drop: rewrite.Dropped) -> bool | None:
    """Whether the object is in the engine now; None when the engine cannot say (no such information view)."""
    view, columns = _PROBES[drop.kind]
    parts = drop.fqn.split(".")
    where = " and ".join(f"lower({c}) = {quote_string(p, inner.name)}" for c, p in zip(columns, parts))
    try:
        return bool(inner.execute(f"select 1 from {view} where {where} limit 1", 1).rows)
    except EngineError:
        return None


def before(inner: Any, sql: str) -> list[tuple[rewrite.Dropped, bool | None]]:
    """The objects `sql` drops and whether each exists now. Empty for a statement that drops nothing (the common case costs one substring test)."""
    if _keeping.get():
        return []
    return [(d, _exists(inner, d)) for d in dict.fromkeys(rewrite.dropped_objects(sql, inner, inner.name))]


def after(inner: Any, dropped: list[tuple[rewrite.Dropped, bool | None]], ident: Identity) -> None:
    """The statement succeeded. Clean every object that existed and is gone: DROP IF EXISTS of a missing object, a drop that was rolled back and an object the script created
    again change nothing."""
    for drop, existed in dropped:
        if not (existed if existed is not None else not drop.if_exists):
            continue
        if _exists(inner, drop) is True:
            continue
        cleanup(drop.fqn, drop.kind, ident.username, ident.principal_id)


def cleanup(fqn: str, kind: str, actor: str, actor_id: str | None = None) -> dict[str, int]:
    """Removes what is stored about the object `fqn` and about everything beneath it (the tables of a schema, the schemas of a catalog). Idempotent; writes one audit row with
    the counts when anything was removed, and none when there was nothing. Returns the counts."""
    removed = catalog_store.forget(fqn)
    counts = {
        "owners": removed["owners"], "grants": removed["grants"], "tags": removed["tags"], "comments": removed["comments"],
        "favorites": removed["favorites"], "recents": removed["recents"] + removed["seen"],
        "masks_and_filters": removed["policies"], "quality": removed["quality"], "anomalies": removed["anomalies"], "pii": removed["pii"], "profiling": removed["profiling"],
        "contracts": contracts_store.forget_object(fqn), "maintenance": maintenance_store.forget_object(fqn),
        "discover": discover_store.forget_object(fqn), "glossary_links": kg_store.forget_assets(fqn),
    }
    if kind in _ACL_KIND:
        ml_store.delete_acl(_ACL_KIND[kind], fqn)
    counts = {k: v for k, v in counts.items() if v}
    if counts:
        try:
            settings_store.record_audit(actor, "catalog.drop.cleanup", kind, fqn, fqn, {"removed": counts}, actor_id=actor_id)
        except settings_store.StoreError:
            pass
    return counts
