# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

from datetime import datetime
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException

from app import workers
from app.auth import data_access, rbac
from app.engines import EngineError, get_engine
from app.governance.context import current_principal
from app.routers import catalog as catalog_router
from app.pagination_routes import bounded
from app.stores import catalog as catalog_store
from app.stores import dashboards, workspace

router = APIRouter(prefix="/api/home", tags=["home"])

LIMIT = 5
RECENTS_LIMIT = 200
TABS = ("suggested", "favorites", "popular")
TYPE_LABELS = {
    "notebook": "Notebook", "query": "Query", "dashboard": "Dashboard",
    "catalog": "Catalog", "schema": "Schema", "table": "Table", "view": "View", "volume": "Volume", "function": "Function",
}
WITHIN_MS = {"anytime": None, "24h": 24 * 3600 * 1000, "7d": 7 * 24 * 3600 * 1000}


class _SnapshotEngine:
    """The two listings `_table_stats` asks an engine for, answered from the inventory snapshot the primary saved (app/routers/catalog.py `stored_inventory`): what DuckDB reports for
    `schemas()` and `tables(schema)`. The snapshot leaves out the engine-internal catalogs (`system` and `temp`); DuckDB always attaches them with one schema, `main`, and no tables
    that outlast a statement, so they are added back here: the counts of the live listing include the schema names they hold."""
    name = "duckdb"

    def __init__(self, inventory: dict[str, dict[str, list[dict[str, Any]]]]) -> None:
        self._inventory = inventory

    def schemas(self) -> list[dict[str, str]]:
        listed = [{"catalog": c, "schema": s} for c, schemas in self._inventory.items() for s in schemas if s not in ("information_schema", "pg_catalog")]
        return listed + [{"catalog": c, "schema": "main"} for c in sorted(catalog_router.HIDDEN_CATALOGS["duckdb"])]

    def tables(self, schema: str) -> list[dict[str, str]]:
        return sorted(({"name": t["name"], "type": t["type"]} for schemas in self._inventory.values() for t in schemas.get(schema, [])), key=lambda t: t["name"])


def _stats(engine: Any) -> dict[str, int]:
    schemas = sorted({s["schema"] for s in engine.schemas()})
    return {"schemas": len(schemas), "tables": sum(len(engine.tables(s)) for s in schemas)}


def _table_stats() -> dict[str, int]:
    if not workers.is_primary():  # a front cannot open the warehouse: the same counts, with the same per-person cut, over the primary's snapshot (421 when there is none)
        from app.governance.engine_hook import governed  # local: governance imports engine types from app.engines

        return _stats(governed(_SnapshotEngine(catalog_router.stored_inventory(get_engine())[0])))
    try:
        return _stats(get_engine())
    except EngineError:
        return {"schemas": 0, "tables": 0}


def _item_from_node(n: dict[str, Any]) -> dict[str, Any]:
    return {"id": n["id"], "kind": n["kind"], "type": TYPE_LABELS[n["kind"]], "name": n["name"], "subtitle": n["path"],
            "href": f"/sql?saved={n['id']}" if n["kind"] == "query" else f"/workspace/{n['kind']}/{n['id']}",
            "starred": n["starred"], "updated_at": n["updated_at"],
            "opened_at": n["opened_at"], "open_count": n["open_count"]}


def _item_from_dashboard(d: dict[str, Any]) -> dict[str, Any]:
    return {"id": d["id"], "kind": "dashboard", "type": TYPE_LABELS["dashboard"], "name": d["name"],
            "subtitle": "Published" if d["published"] else "Draft", "href": f"/dashboards/{d['id']}", "starred": d["starred"],
            "updated_at": d["updated_at"], "opened_at": d["opened_at"], "open_count": d["open_count"]}


def _ms(iso: str) -> int:
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() * 1000)


def _catalog_items(include_favorites: bool) -> list[dict[str, Any]]:
    """Catalog objects the user opened (plus favorited ones when asked) that still exist in the engine."""
    try:
        principal = current_principal()
        live = {i["fqn"]: i for i in catalog_router.recents_list(p=principal)}
        favs = {i["fqn"]: i for i in catalog_router.favorites_list(p=principal)}
    except HTTPException as e:
        if e.status_code == catalog_router.NEEDS_PRIMARY:  # a front without a snapshot: the page must not show an empty list as if nothing was opened
            raise
        return []
    except EngineError:
        return []
    opened = {r["fqn"]: r for r in catalog_store.recents(principal["username"], 100_000)}  # this person's own list
    totals = {r["fqn"]: r["open_count"] for r in catalog_store.open_totals()}  # what everyone opened, for Popular
    pid = principal.get("id")
    out = []
    for fqn, i in ({**live, **favs} if include_favorites else live).items():
        if not (pid and rbac.can_object(pid, data_access.kind_of(fqn), fqn, "CAN_VIEW")):
            continue
        parts = fqn.split(".")
        kind = i["kind"].lower()
        rec = opened.get(fqn)
        out.append({"id": fqn, "kind": kind, "type": TYPE_LABELS[kind], "name": parts[-1], "subtitle": ".".join(parts[:-1]),
                    "href": f"/catalog?obj={quote('/'.join(parts), safe='/')}", "starred": fqn in favs, "fqn": fqn, "updated_at": None,
                    "opened_at": _ms(rec["opened_at"]) if rec else None, "open_count": totals.get(fqn, 0)})
    return out


def _visible_dashboards(principal: dict[str, Any], starred_only: bool = False) -> list[dict[str, Any]]:
    """Dashboards the person may view, newest opened first, with their own stars and last opened. Call inside `rbac.bulk()`."""
    found = dashboards.resources("recent", 100_000, starred_only, user=principal["username"])
    ok = rbac.visible(principal["id"], "dashboard", [d["id"] for d in found])
    return [d for d in found if d["id"] in ok]


def _may_view(pid: str) -> workspace.Keep:
    return lambda kind, node_id: rbac.can_object(pid, kind, node_id, "CAN_VIEW")


def _counts() -> tuple[dict[str, int], dict[str, int]]:
    """Notebook, query and folder counts, and dashboard totals, of what the caller may view."""
    principal = current_principal()
    pid = principal["id"]
    with rbac.bulk():
        dash = _visible_dashboards(principal)
        return workspace.counts(_may_view(pid)), {"total": len(dash), "published": sum(1 for d in dash if d["published"])}


def _all_items(*, starred_only: bool = False) -> list[dict[str, Any]]:
    principal = current_principal()
    pid = principal["id"]
    with rbac.bulk():  # the resolver for every row, answered from four queries; `limit` applies after the filter
        items = [_item_from_node(n) for n in workspace.resources("recent", 100_000, starred_only, _may_view(pid), user=principal["username"])]
        items += [_item_from_dashboard(d) for d in _visible_dashboards(principal, starred_only)]
    catalog_items = _catalog_items(starred_only)
    items += [i for i in catalog_items if i["starred"]] if starred_only else catalog_items
    return items


def _viewed_key(i: dict[str, Any]) -> int:
    return i["opened_at"] or i["updated_at"] or 0


@router.get("", **bounded("stats plus at most LIMIT (5) resources, cut in the handler"))
def home(tab: str = "suggested"):
    if tab not in TABS:
        raise HTTPException(status_code=400, detail=f"tab must be one of {', '.join(TABS)}")
    ws, dash = _counts()
    if tab == "favorites":
        items = _all_items(starred_only=True)
        items.sort(key=_viewed_key, reverse=True)
    elif tab == "popular":
        items = [i for i in _all_items() if i["open_count"] > 0]
        items.sort(key=lambda i: (i["open_count"], _viewed_key(i)), reverse=True)
    else:
        items = _all_items()
        items.sort(key=_viewed_key, reverse=True)
    return {
        "stats": {
            "notebooks": ws["notebook"], "queries": ws["query"], "folders": ws["folder"],
            "dashboards": dash["total"], "published_dashboards": dash["published"], **_table_stats(),
        },
        "resources": items[:LIMIT],
    }


@router.get("/recents", **bounded("at most RECENTS_LIMIT (200) newest opened items, cut in the handler; total reports the full count"))
def recents(q: str = "", types: str = "", within: str = "anytime"):
    """Everything the user opened, newest first. `types` is a comma separated list of item kinds."""
    if within not in WITHIN_MS:
        raise HTTPException(status_code=400, detail=f"within must be one of {', '.join(WITHIN_MS)}")
    wanted = {t for t in types.split(",") if t}
    unknown = wanted - set(TYPE_LABELS)
    if unknown:
        raise HTTPException(status_code=400, detail=f"unknown types: {', '.join(sorted(unknown))}")
    items = [i for i in _all_items() if i["opened_at"]]
    if wanted:
        items = [i for i in items if i["kind"] in wanted]
    span = WITHIN_MS[within]
    if span is not None:
        cutoff = int(datetime.now().timestamp() * 1000) - span
        items = [i for i in items if i["opened_at"] >= cutoff]
    needle = q.strip().lower()
    if needle:
        items = [i for i in items if needle in i["name"].lower() or needle in i["subtitle"].lower()]
    items.sort(key=lambda i: i["opened_at"], reverse=True)
    return {"items": items[:RECENTS_LIMIT], "total": len(items)}
