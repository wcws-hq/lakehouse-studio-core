# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Discover: full-text search over every asset, domains, certification, popularity and trending.

The index (SQLite FTS5, see stores/discover.py) is rebuilt from the engine catalog, dbt manifest, workspace,
saved queries, dashboards and jobs. It is refreshed lazily when older than `MAX_AGE_MS` and on demand.
"""
import json
import math
import re
import threading
from datetime import datetime
from typing import Any

import sqlglot
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlglot import exp

from app import dbtmeta, workers
from app.engines import DEFAULT_ENGINE, get_engine
from app.auth import rbac
from app.auth.permissions import LEVELS
from app.governance import context as governance
from app.kg.access import ASSET_ACL, Gate, acl_for
from app.routers.catalog import HIDDEN_CATALOGS, INTERNAL_SCHEMAS, _inventory
from app.stores import catalog as catalog_store
from app.stores import dashboards, vyx, history, jobs, workspace
from app.stores import discover as store
from app.pagination_routes import bounded, paged
from app.routers.settings import audit, current_principal, require

router = APIRouter(prefix="/api/discover", tags=["discover"], dependencies=[Depends(require("catalog.read"))])


def _can_curate(p: dict[str, Any]) -> bool:
    """Databricks gives MANAGE DISCOVER to account and workspace admins and lets them grant it. Here the same people curate: workspace admins, and data stewards
    (`catalog.admin`, Manage all data access), who already decide what is certified and governed."""
    return rbac.has_any(p["id"], "admin.manage", "catalog.admin")


def _curator(p: dict[str, Any] = Depends(current_principal)) -> dict[str, Any]:
    if not _can_curate(p):
        raise HTTPException(status_code=403, detail="Curating Discover (domains and the page layout) needs a workspace admin or the data steward role (Manage all data access)")
    return p


MAX_AGE_MS = 10_000
CERTIFIABLE = {"table", "view", "dbt_model", "notebook", "query", "dashboard", "vyx", "job"}
TYPE_LABELS = {"table": "Table", "view": "View", "column": "Column", "dbt_model": "dbt model", "notebook": "Notebook",
               "query": "Query", "dashboard": "Dashboard", "vyx": "Vyx space", "job": "Job", "docintel_project": "Document project",
               "docintel_schema": "Extraction schema", "docintel_taxonomy": "Taxonomy", "docintel_policy": "Decision policy"}
BODY_LIMIT = 20_000

_index_lock = threading.Lock()
_last_errors: list[str] = []


# ---------------------------------------------------------------- collectors

def _ms(iso: str | None) -> int | None:
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() * 1000) if iso else None


def _within_7d(ms: int | None) -> int:
    return 1 if ms is not None and ms >= store.now_ms() - 7 * store.DAY_MS else 0


def _tag_strings(tags: list[dict]) -> list[str]:
    return [f"{t['key']}: {t['value']}" if t["value"] else t["key"] for t in tags]


def _collect_warehouse(eng_name: str) -> list[dict[str, Any]]:
    eng = get_engine(eng_name)
    hidden = HIDDEN_CATALOGS.get(eng.name, set())
    inv = {cat: schemas for cat, schemas in _inventory(eng).items() if cat not in hidden}  # the engine's own catalogs, `system` included, are no asset to index
    rows = eng.execute(
        "select table_catalog, table_schema, table_name, column_name, data_type from information_schema.columns "
        f"where table_schema not in {INTERNAL_SCHEMAS} order by 1, 2, 3, ordinal_position", 1_000_000).rows
    cols: dict[str, list[tuple[str, str]]] = {}
    for cat, sch, tbl, col, typ in rows:
        if cat not in hidden:
            cols.setdefault(f"{cat}.{sch}.{tbl}", []).append((col, typ))
    fqns = [f"{c}.{s}.{t['name']}" for c, schs in inv.items() for s, ts in schs.items() for t in ts]
    owners = catalog_store.owners_of(fqns)
    comments = catalog_store.comments_under(fqns)
    recents = {r["fqn"]: r for r in catalog_store.open_totals()}  # the index is shared: popularity counts everyone's opens
    try:
        graph = dbtmeta.load_graph()
    except dbtmeta.ManifestError:
        graph = None
    out: list[dict[str, Any]] = []
    for cat, schemas in inv.items():
        for sch, tables in schemas.items():
            for t in tables:
                fqn = f"{cat}.{sch}.{t['name']}"
                kind = t["type"].lower()
                dbt_node = graph.nodes.get(graph.by_fqn.get(fqn, "")) if graph else None
                description = comments.get(fqn) or (dbt_node["description"] if dbt_node else "")
                col_comments = catalog_store.comments_for(fqn)
                tags = _tag_strings(catalog_store.tags_for(fqn)) + (dbt_node["tags"] if dbt_node else [])
                rc = recents.get(fqn)
                table_cols = cols.get(fqn, [])
                path = f"{cat}/{sch}/{t['name']}"
                out.append({
                    "asset_id": f"{kind}:{fqn}", "type": kind, "name": t["name"], "fqn": fqn, "schema": sch, "owner": owners[fqn],
                    "description": description, "tags": tags, "href": f"/catalog?obj={path}",
                    "opens_total": rc["open_count"] if rc else 0, "opens_7d": _within_7d(_ms(rc["opened_at"]) if rc else None),
                    "opened_at": _ms(rc["opened_at"]) if rc else None,
                    "updated_at": _ms(catalog_store.last_modified([fqn]).get(fqn)),
                    "extra": {"columns": len(table_cols), "dbt": bool(dbt_node)},
                    "body": " ".join(f"{c} {col_comments.get(c, '')}" for c, _ in table_cols),
                })
                for c, typ in table_cols:
                    out.append({
                        "asset_id": f"column:{fqn}.{c}", "type": "column", "name": c, "fqn": f"{fqn}.{c}", "schema": sch, "parent": fqn,
                        "owner": owners[fqn], "description": col_comments.get(c, ""), "href": f"/catalog?obj={path}",
                        "extra": {"data_type": typ, "table": t["name"]}, "body": f"{typ} {t['name']}",
                    })
    if graph:
        for node in graph.nodes.values():
            if node["type"] != "model":
                continue
            code = graph.raw_code(node["id"]) or ""
            cols_meta = graph.columns_of(node["id"])
            out.append({
                "asset_id": f"dbt_model:{node['id']}", "type": "dbt_model", "name": node["name"], "fqn": node["fqn"] or node["id"],
                "schema": (node["fqn"] or "").split(".")[1] if node["fqn"] and node["fqn"].count(".") >= 2 else None,
                "owner": "dbt", "description": node["description"], "tags": node["tags"], "href": "/dbt",
                "extra": {"materialized": node["materialized"], "path": node["path"], "code": code[:4000]},
                "body": f"{code} " + " ".join(f"{k} {v.get('description', '')}" for k, v in cols_meta.items()),
            })
    return out


def _text_of_cells(content: dict[str, Any] | None) -> str:
    cells = (content or {}).get("cells") or []
    return "\n".join(c.get("source", "") for c in cells if isinstance(c, dict))


def _collect_workspace() -> list[dict[str, Any]]:
    out = []
    for n in workspace.resources("modified", 100_000):
        node = workspace.get_node(n["id"])
        content = node.get("content") or {}
        body = _text_of_cells(content) if n["kind"] == "notebook" else content.get("sql", "")
        is_query = n["kind"] == "query"
        out.append({
            "asset_id": f"query:{n['id']}" if is_query else f"{n['kind']}:{n['id']}", "type": "query" if is_query else n["kind"],
            "name": n["name"], "fqn": n["path"], "owner": n["owner"],
            "href": f"/sql?saved={n['id']}" if is_query else f"/workspace/{n['kind']}/{n['id']}",
            "updated_at": n["updated_at"], "opens_total": n["open_count"], "opens_7d": _within_7d(n["opened_at"]), "opened_at": n["opened_at"],
            "extra": {"language": n["language"], "path": n["path"], "engine": content.get("engine") if is_query else None,
                      "code": body[:4000] if is_query else ""}, "body": body[:BODY_LIMIT],
        })
    return out


def _collect_dashboards() -> list[dict[str, Any]]:
    out = []
    for d in dashboards.list_dashboards():
        draft = dashboards.get(d["id"])["draft"]
        parts = [f"{ds.get('name', '')} {ds.get('sql', '')}" for ds in draft.get("datasets", [])]
        parts += [str(w.get("title") or w.get("name") or "") for w in draft.get("widgets", [])]
        out.append({
            "asset_id": f"dashboard:{d['id']}", "type": "dashboard", "name": d["name"], "fqn": f"Dashboards/{d['name']}", "owner": d["owner"],
            "description": "Published dashboard" if d["published"] else "Draft dashboard", "href": f"/dashboards/{d['id']}",
            "updated_at": d["updated_at"], "opens_total": d["open_count"], "opens_7d": _within_7d(d["opened_at"]), "opened_at": d["opened_at"],
            "extra": {"published": d["published"], "widgets": len(draft.get("widgets", []))}, "body": "\n".join(parts)[:BODY_LIMIT],
        })
    return out


def _collect_vyx() -> list[dict[str, Any]]:
    out = []
    for s in vyx.list_spaces():
        tables = [".".join(t) if isinstance(t, list) else str(t) for t in s["tables"]]
        out.append({
            "asset_id": f"vyx:{s['id']}", "type": "vyx", "name": s["name"], "fqn": f"Vyx spaces/{s['name']}", "owner": s["owner"],
            "description": s["description"], "href": f"/vyx/{s['id']}", "updated_at": _ms(s["updated_at"]),
            "extra": {"tables": tables, "conversations": s["conversation_count"]},
            "body": " ".join([s["instructions"], *s["sample_questions"], *tables])[:BODY_LIMIT],
        })
    return out


def _collect_jobs() -> list[dict[str, Any]]:
    out = []
    for j in jobs.list_jobs():
        task_text = " ".join(f"{t.get('key', '')} {t.get('type', '')}" for t in j["tasks"])  # task configuration is the owner's: it stays out of the index
        out.append({
            "asset_id": f"job:{j['id']}", "type": "job", "name": j["name"], "fqn": f"Jobs/{j['name']}", "owner": j["owner"],
            "description": f"{len(j['tasks'])} task{'s' if len(j['tasks']) != 1 else ''}", "href": f"/jobs/{j['id']}",
            "updated_at": j["updated_at"], "tags": [f"{k}: {v}" if v else k for k, v in (j["tags"] or {}).items()],
            "extra": {"tasks": len(j["tasks"])}, "body": task_text[:BODY_LIMIT],
        })
    return out


def _collect_docintel() -> list[dict[str, Any]]:
    """Document Intelligence projects and their versioned schemas, taxonomies and policies. Documents are not indexed: they can be many and hold private text."""
    from app.docintel.configs import parse_body
    from app.stores import docintel as di

    out = []
    for p in di.list_projects():
        c = di.project_counts(p["id"])
        out.append({"asset_id": f"docintel_project:{p['id']}", "type": "docintel_project", "name": p["name"], "fqn": f"Document Intelligence/{p['name']}", "owner": p["created_by"],
                    "description": p["description"] or f"{c['documents']} documents", "href": f"/docintel/{p['id']}", "updated_at": _ms(p["updated_at"]),
                    "extra": {"documents": c["documents"], "schemas": c["schemas"], "taxonomies": c["taxonomies"], "policies": c["policies"]}, "body": p["description"] or ""})
    for kind, label in (("schema", "extraction schema"), ("taxonomy", "taxonomy"), ("policy", "decision policy")):
        for cfg, in ((c,) for c in di.list_configs(kind, None, None, False, 500, 0)[0]):
            latest = di.get_version(cfg["id"])
            words: list[str] = []
            if latest:
                body = parse_body(kind, latest["body"])
                if kind == "schema":
                    words = [f"{f.name} {f.description}" for f in body.fields]
                elif kind == "taxonomy":
                    words = [f"{lab.name} {lab.description}" for lab in body.labels]
                else:
                    words = [f"{r.id} {r.name} {r.description}" for r in body.rules]
            out.append({"asset_id": f"docintel_{kind}:{cfg['id']}", "type": f"docintel_{kind}", "name": cfg["name"], "fqn": f"Document Intelligence/{label}/{cfg['name']}", "owner": cfg["created_by"],
                        "description": cfg["description"] or f"{label.capitalize()} version {(cfg.get('latest') or {}).get('version', '')}",
                        "href": f"/docintel/{cfg['project_id']}/{ {'schema': 'schemas', 'taxonomy': 'taxonomies', 'policy': 'policies'}[kind] }/{cfg['id']}" if cfg.get("project_id") else "/docintel",
                        "updated_at": _ms(cfg["updated_at"]), "extra": {"versions": cfg.get("version_count", 0)}, "body": " ".join(words)[:BODY_LIMIT]})
    return out


# ---------------------------------------------------------------- usage from query history

def _referenced_tables(statement: str, context_schema: str | None) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    try:
        trees = sqlglot.parse(statement, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return found
    for tree in trees:
        if tree is None:
            continue
        ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
        for t in tree.find_all(exp.Table):
            name = t.name.lower()
            if not t.db and name in ctes:
                continue
            found.add(((t.db or context_schema or "main").lower(), name))
    return found


def _index_usage(tables: dict[tuple[str, str], str]) -> None:
    watermark = store.get_meta("history_watermark")
    newest = watermark
    offset = 0
    while True:
        items, _ = history.search(text=None, status="FINISHED", engine=DEFAULT_ENGINE, source=None, user=None, statement_id=None,
                                  min_duration_ms=None, max_duration_ms=None, since=watermark, limit=500, offset=offset)
        if not items:
            break
        rows = []
        for h in items:
            newest = max(newest or "", h["started_at"])
            for key in _referenced_tables(h["statement"], h["schema_name"]):
                asset = tables.get(key)
                if asset:
                    rows.append((h["id"], asset, _ms(h["started_at"]) or 0, h["user"]))
        store.add_usage(rows)
        offset += len(items)
    if newest:
        store.set_meta("history_watermark", newest)


def reindex() -> dict[str, Any]:
    global _last_errors
    with _index_lock, governance.as_workspace_owner():  # the index is shared, so it is built as the owner and each reader's view is applied when they read it
        at = store.indexed_at()
        if at is not None and store.now_ms() - at <= MAX_AGE_MS:
            return _status()
        errors: list[str] = []
        records: list[dict[str, Any]] = []
        warehouse_failed = False
        for label, fn in (("Warehouse catalog", lambda: _collect_warehouse(DEFAULT_ENGINE)), ("Workspace", _collect_workspace),
                          ("Dashboards", _collect_dashboards), ("Vyx spaces", _collect_vyx), ("Jobs", _collect_jobs),
                          ("Document Intelligence", _collect_docintel)):
            try:
                records += fn()
            except Exception as e:  # one broken source must not hide the others
                errors.append(f"{label}: {e}")
                warehouse_failed = warehouse_failed or label == "Warehouse catalog"
        if warehouse_failed and at is not None:
            # Keep the previous index rather than dropping every table because the engine hiccuped.
            _last_errors = errors
            return _status()
        store.replace_index(records)
        lookup = {(r["schema"].lower(), r["name"].lower()): r["asset_id"] for r in records if r["type"] in ("table", "view")}
        try:
            _index_usage(lookup)
        except Exception as e:
            errors.append(f"Query history: {e}")
        _last_errors = errors
        return _status()


def _status() -> dict[str, Any]:
    return {"indexed_at": store.indexed_at(), "errors": _last_errors}


def _ensure_fresh() -> None:
    if workers.is_primary():  # the index lives in SQLite and the primary rebuilds it; a front reads what is there
        reindex()


def _hidden(p: dict[str, Any] = Depends(current_principal)) -> frozenset[str]:
    """Ids of the assets the caller may not see, by the knowledge graph's rules (`kg.access.Gate`): notebooks, saved queries, dashboards and Vyx spaces the caller cannot view
    (workspace item visibility and access lists), tables, views, dbt models and columns of tables whose grants leave them out, and the columns a data mask hides from them.
    A hidden asset is not listed, counted, matched, opened, certified or tagged, and answers 404 like an unknown id."""
    _ensure_fresh()  # the ids are read from the index: one a rebuild in this very request adds must be known here too
    with rbac.bulk():
        return _hidden_ids(p)


def _hidden_ids(p: dict[str, Any]) -> frozenset[str]:
    gate = Gate(p)
    hidden: set[str] = set()
    if not gate.admin:
        hidden = {a for a in store.guarded_assets(tuple(ASSET_ACL)) if not gate.sees_asset(a)}
        rows = store.table_assets()
        gone = {fqn for _, kind, fqn in rows if kind != "dbt_model" and not gate.sees_table(fqn)}
        if gone:
            hidden |= {a for a, _, fqn in rows if fqn in gone} | {a for a, _, _ in store.columns_of(gone)}
    if gate.masked:
        hidden |= {a for a, table, name in store.columns_of(gate.masked) if name.lower() in gate.masked[table]}
    return frozenset(hidden)


# ---------------------------------------------------------------- search and home

SORTS = ("relevance", "popular", "recent", "name")


@router.get("/search", **paged("items", mode="offset", default=30, maximum=199))
def search(q: str = "", type: str | None = None, schema: str | None = None, owner: str | None = None, domain: str | None = None,
           certified: bool | None = None, tag: str | None = None, mine: bool = False, favorite: bool = False,
           modified_days: int | None = Query(None, ge=1, le=3650), sort: str = "relevance",
           limit: int = Query(30, ge=1, le=200), offset: int = Query(0, ge=0), hidden: frozenset[str] = Depends(_hidden),
           p: dict[str, Any] = Depends(current_principal)):
    if sort not in SORTS:
        raise HTTPException(status_code=400, detail=f"sort must be one of {', '.join(SORTS)}")
    _ensure_fresh()
    result = store.search(q=q, sort=sort, limit=limit, offset=offset, filters={
        "type": type, "schema": schema, "owner": owner, "domain": domain, "certified": certified, "tag": tag,
        "mine": p["username"] if mine else None, "favorite": favorite, "hidden": hidden,
        "modified_since": store.now_ms() - modified_days * store.DAY_MS if modified_days else None})
    result["facets"]["type_labels"] = TYPE_LABELS
    return {**result, "index": _status()}


def _brief(a: dict[str, Any], reason: str) -> dict[str, Any]:
    return {**a, "reason": reason}


def _recommend_score(a: dict[str, Any]) -> tuple[float, str]:
    score, reasons = 0.0, []
    if a["certification"]:
        score += 5
        reasons.append("Certified")
    if a["description"]:
        score += 1
    if a["domain"]:
        score += 1
    if a["popularity"]:
        score += 2 * math.log1p(a["popularity"])
        reasons.append(f"Used {a['popularity']} time{'s' if a['popularity'] != 1 else ''}")
    if a["updated_at"] and a["updated_at"] >= store.now_ms() - 7 * store.DAY_MS:
        score += 1
        reasons.append("Updated this week")
    return score, " | ".join(reasons[:2]) or "Documented asset"


# Starting points shown when nobody has created a domain yet. The keywords only decide which indexed assets
# count towards a suggestion; nothing is created until someone presses Create.
DOMAIN_SUGGESTIONS = [
    {"key": "finance", "name": "Finance", "icon": "landmark", "color": "#f472b6", "subtitle": "Revenue, forecasting, budgeting, and accounting",
     "description": "Organize revenue and expense reporting, budgets, forecasts, ledgers, invoices, payments, tax, and audit data.",
     "keywords": ["finance", "revenue", "budget", "invoice", "ledger", "payment", "tax", "expense"]},
    {"key": "people", "name": "People", "icon": "users", "color": "#a78bfa", "subtitle": "Headcount, hiring, and workforce planning",
     "description": "Organize employee records, hiring pipelines, headcount, attendance, time off, and workforce planning.",
     "keywords": ["employee", "hiring", "headcount", "workforce", "payroll", "timeoff", "agent"]},
    {"key": "sales", "name": "Sales", "icon": "chart-pie", "color": "#34d399", "subtitle": "Pipeline, bookings, renewals, and revenue",
     "description": "Organize pipeline, bookings, orders, customers, renewals, franchises, and sales performance.",
     "keywords": ["sales", "order", "customer", "franchise", "booking", "pipeline"]},
    {"key": "marketing", "name": "Marketing", "icon": "megaphone", "color": "#fbbf24", "subtitle": "Campaigns, demand generation, and channel performance",
     "description": "Organize campaigns, leads, attribution, web analytics, and channel performance.",
     "keywords": ["marketing", "campaign", "lead", "attribution", "channel", "reviews"]},
    {"key": "procurement", "name": "Procurement", "icon": "shopping-basket", "color": "#22d3ee", "subtitle": "Suppliers, purchasing, and spend analysis",
     "description": "Organize suppliers, purchase orders, contracts, and spend analysis.",
     "keywords": ["supplier", "procurement", "purchase", "vendor", "spend"]},
    {"key": "supply-chain", "name": "Supply Chain", "icon": "truck", "color": "#4f9dff", "subtitle": "Inventory, fulfillment, and logistics",
     "description": "Organize inventory, shipments, fulfillment, warehousing, and logistics data.",
     "keywords": ["inventory", "shipment", "fulfillment", "logistics", "stock"]},
    {"key": "operations", "name": "Operations", "icon": "gauge", "color": "#fb7185", "subtitle": "Service delivery, capacity, and process quality",
     "description": "Organize service delivery, capacity, scheduling, queues, and process quality metrics.",
     "keywords": ["operations", "capacity", "schedule", "queue", "service", "forecast"]},
    {"key": "legal", "name": "Legal and Compliance", "icon": "scale", "color": "#818cf8", "subtitle": "Contracts, obligations, and risk oversight",
     "description": "Organize contracts, obligations, policies, audits, and risk oversight.",
     "keywords": ["legal", "compliance", "contract", "policy", "audit", "risk"]},
    {"key": "it", "name": "IT and Technology", "icon": "server", "color": "#a3e635", "subtitle": "Applications, infrastructure, and service health",
     "description": "Organize applications, infrastructure, incidents, access logs, and service health.",
     "keywords": ["incident", "infrastructure", "access", "application", "service health", "uptime"]},
    {"key": "esg", "name": "Sustainability and ESG", "icon": "leaf", "color": "#2dd4bf", "subtitle": "Emissions, resources, and ESG reporting",
     "description": "Organize emissions, resource usage, and ESG reporting.",
     "keywords": ["emission", "sustainability", "esg", "energy", "carbon"]},
]
SUGGESTIONS_BY_KEY = {d["key"]: d for d in DOMAIN_SUGGESTIONS}


def _dismissed(username: str) -> set[str]:
    out: set[str] = set()
    for key in (f"dismissed_domains:user:{username}", "dismissed_domains:all"):
        out |= set(json.loads(store.get_meta(key) or "[]"))
    return out


def _suggestion(d: dict[str, Any], hidden: frozenset[str]) -> dict[str, Any]:
    return {**d, "asset_count": len(store.match_any(d["keywords"], 500, hidden))}


def _open_suggestions(username: str, hidden: frozenset[str]) -> list[dict[str, Any]]:
    taken = {x["name"].lower() for x in store.list_domains()}
    dismissed = _dismissed(username)
    return [_suggestion(d, hidden) for d in DOMAIN_SUGGESTIONS if d["name"].lower() not in taken and d["key"] not in dismissed]


@router.get("/suggested-domains", **bounded("the built-in suggestion catalogue (SUGGESTIONS), a fixed list of starter domains minus the dismissed ones"))
def suggested_domains(p: dict[str, Any] = Depends(current_principal), hidden: frozenset[str] = Depends(_hidden)):
    _ensure_fresh()
    return {"items": _open_suggestions(p["username"], hidden)}


@router.get("/suggested-domains/{key}", **bounded("`limit` is capped at 200 by the query parameter (`le=200`, default 60) and passed to store.match_any"))
def suggested_domain(key: str, limit: int = Query(60, ge=1, le=200), hidden: frozenset[str] = Depends(_hidden)):
    _ensure_fresh()
    d = SUGGESTIONS_BY_KEY.get(key)
    if d is None:
        raise HTTPException(status_code=404, detail="Unknown suggested domain")
    items = store.match_any(d["keywords"], limit, hidden)
    return {"domain": {**d, "asset_count": len(items)}, "items": items,
            "exists": any(x["name"].lower() == d["name"].lower() for x in store.list_domains())}


class DismissBody(BaseModel):
    key: str
    scope: str = "me"


@router.post("/suggested-domains/dismiss")
def dismiss_suggestion(body: DismissBody, p: dict[str, Any] = Depends(current_principal)):
    if body.key not in SUGGESTIONS_BY_KEY:
        raise HTTPException(status_code=404, detail="Unknown suggested domain")
    if body.scope not in ("me", "all"):
        raise HTTPException(status_code=400, detail="scope must be me or all")
    if body.scope == "all":
        _curator(p)
    meta_key = f"dismissed_domains:user:{p['username']}" if body.scope == "me" else "dismissed_domains:all"
    keys = set(json.loads(store.get_meta(meta_key) or "[]")) | {body.key}
    store.set_meta(meta_key, json.dumps(sorted(keys)))
    return {"dismissed": body.key, "scope": body.scope}


# ---------------------------------------------------------------- page layout (sections)

DEFAULT_SECTIONS = [
    {"id": "browse", "kind": "default", "key": "browse_by_domain", "title": "Browse by domain",
     "subtitle": "Explore data and insights organized by business area.", "required": True},
    {"id": "suggested_domains", "kind": "default", "key": "suggested_domains", "title": "Suggested domains",
     "subtitle": "Common business areas you can use to group assets, with the number of indexed assets that match."},
    {"id": "certified", "kind": "default", "key": "certified", "title": "Certified", "subtitle": "Assets reviewed and certified within your organization"},
    {"id": "popular", "kind": "default", "key": "popular", "title": "Popular across your organization", "subtitle": "Most frequently used assets"},
    {"id": "trending", "kind": "default", "key": "trending", "title": "Trending", "subtitle": "Most queried and opened in the last 7 days"},
    {"id": "suggested", "kind": "default", "key": "suggested_assets", "title": "Suggested assets",
     "subtitle": "Explore assets relevant to you, ranked by certification, documentation and use"},
]
DEFAULT_KEYS = {s["key"] for s in DEFAULT_SECTIONS}


class SectionSelection(BaseModel):
    mode: str = "query"
    filters: dict[str, Any] = {}
    asset_ids: list[str] = []


class Section(BaseModel):
    id: str
    kind: str
    key: str | None = None
    title: str
    subtitle: str = ""
    hidden: bool = False
    required: bool = False
    selection: SectionSelection | None = None


class Layout(BaseModel):
    sections: list[Section]


def _default_layout() -> dict[str, Any]:
    return {"sections": [{**s, "hidden": False, "selection": None} for s in DEFAULT_SECTIONS]}


def _validated(layout: Layout) -> dict[str, Any]:
    seen: set[str] = set()
    ids: set[str] = set()
    out = []
    for sec in layout.sections:
        if sec.id in ids:
            raise HTTPException(status_code=400, detail="Section ids must be unique")
        ids.add(sec.id)
        if sec.kind == "default":
            if sec.key not in DEFAULT_KEYS or sec.key in seen:
                raise HTTPException(status_code=400, detail=f"Unknown or repeated default section: {sec.key}")
            seen.add(sec.key)
            base = next(d for d in DEFAULT_SECTIONS if d["key"] == sec.key)
            if base.get("required") and sec.hidden:
                raise HTTPException(status_code=400, detail=f"{base['title']} is required and cannot be hidden")
            out.append({**base, "hidden": sec.hidden, "selection": None})
        elif sec.kind == "custom":
            if not sec.title.strip():
                raise HTTPException(status_code=400, detail="A custom section needs a title")
            if sec.selection is None or sec.selection.mode not in ("query", "manual"):
                raise HTTPException(status_code=400, detail="A custom section needs an asset selection")
            if sec.selection.mode == "manual" and not sec.selection.asset_ids:
                raise HTTPException(status_code=400, detail="Select at least one asset")
            if sec.selection.mode == "query" and not any(v for v in sec.selection.filters.values()):
                raise HTTPException(status_code=400, detail="Add at least one search filter")
            out.append({"id": sec.id, "kind": "custom", "key": None, "title": sec.title.strip(), "subtitle": sec.subtitle.strip(),
                        "hidden": sec.hidden, "required": False, "selection": sec.selection.model_dump()})
        else:
            raise HTTPException(status_code=400, detail="kind must be default or custom")
    if seen != DEFAULT_KEYS:
        raise HTTPException(status_code=400, detail="Every default section must be present")
    return {"sections": out}


def _published_layout() -> dict[str, Any]:
    raw = store.get_meta("layout_published")
    return json.loads(raw) if raw else _default_layout()


@router.get("/layout")
def get_layout(p: dict[str, Any] = Depends(current_principal)):
    curator = _can_curate(p)
    draft = store.get_meta("layout_draft") if curator else None  # an unpublished draft is the curators' working copy
    return {"published": _published_layout(), "draft": json.loads(draft) if draft else None, "can_curate": curator}


@router.put("/layout/draft")
def save_layout_draft(body: Layout, p: dict[str, Any] = Depends(_curator)):
    layout = _validated(body)
    store.set_meta("layout_draft", json.dumps(layout))
    return layout


@router.post("/layout/publish")
def publish_layout(body: Layout, p: dict[str, Any] = Depends(_curator)):
    layout = _validated(body)
    store.set_meta("layout_published", json.dumps(layout))
    store.delete_meta("layout_draft")
    audit(p, "discover.layout.publish", "discover", "layout", None, {"sections": len(layout["sections"])})
    return layout


def _custom_assets(sec: dict[str, Any], hidden: frozenset[str], username: str, limit: int = 8) -> list[dict[str, Any]]:
    sel = sec["selection"]
    if sel["mode"] == "manual":
        found = [store.get_asset(a, hidden) for a in sel["asset_ids"]]
        return [a for a in found if a][:limit]
    f = sel["filters"]
    days = f.get("modified_days")
    return store.search(q=f.get("q") or "", sort="popular", limit=limit, offset=0, filters={
        "type": f.get("type") or None, "domain": f.get("domain") or None, "certified": True if f.get("certified") else None,
        "tag": f.get("tag") or None, "mine": username if f.get("mine") else None, "hidden": hidden,
        "modified_since": store.now_ms() - int(days) * store.DAY_MS if days else None})["items"]


@router.get("/home")
def home(p: dict[str, Any] = Depends(current_principal), hidden: frozenset[str] = Depends(_hidden)):
    _ensure_fresh()
    assets = [a for a in store.list_assets(tuple(t for t in TYPE_LABELS if t != "column"), hidden=hidden)]
    scored = sorted(((_recommend_score(a), a) for a in assets), key=lambda x: (-x[0][0], x[1]["name"].lower()))
    recommended = [_brief(a, reason) for (score, reason), a in scored if score > 0][:8]
    trending = sorted((a for a in assets if a["trending"] > 0), key=lambda a: (-a["trending"], a["name"].lower()))[:8]
    popular = sorted((a for a in assets if a["popularity"] > 0), key=lambda a: (-a["popularity"], a["name"].lower()))[:8]
    certified = [a for a in assets if a["certification"]]
    certified.sort(key=lambda a: -a["certification"]["at"])
    total = store.search(q="", filters={"hidden": hidden}, sort="name", limit=1, offset=0)
    layout = _published_layout()
    domains = store.list_domains(hidden)
    return {
        "stats": {"assets": total["total"], "certified": len(certified), "domains": len(domains)},
        "recommended": recommended,
        "trending": [_brief(a, f"{a['q7']} quer{'ies' if a['q7'] != 1 else 'y'} in 7 days") for a in trending],
        "popular": [_brief(a, f"{a['popularity']} uses") for a in popular],
        "certified": certified[:8],
        "domains": domains,
        "suggested_domains": _open_suggestions(p["username"], hidden),
        "layout": layout,
        "custom": {s["id"]: _custom_assets(s, hidden, p["username"]) for s in layout["sections"] if s["kind"] == "custom" and not s["hidden"]},
        "type_labels": TYPE_LABELS,
        "index": _status(),
    }


# ---------------------------------------------------------------- asset detail

def _require(asset_id: str, hidden: frozenset[str]) -> dict[str, Any]:
    asset = store.get_asset(asset_id, hidden)
    if asset is None:
        raise HTTPException(status_code=404, detail="Asset not found. Refresh the index if it was just created.")
    return asset


def _edit_denial(p: dict[str, Any], asset: dict[str, Any]) -> str | None:
    """Why the person may not change an asset's certification, tags or domain, or None when they may. It needs the right to change the asset itself, on top of seeing it:
    CAN_EDIT on a notebook, saved query, dashboard, Vyx space or Document Intelligence object, CAN_MANAGE on a job, and MANAGE on a table, view or column (the Catalog's own
    tag editor asks the same). A dbt model has no owner of its own here, so it needs `catalog.write`."""
    kind, _, ident = asset["asset_id"].partition(":")
    acl = acl_for(kind, ident)
    if acl is not None:
        need = "CAN_EDIT" if "CAN_EDIT" in LEVELS[acl["kind"]] else "CAN_MANAGE"
        return None if rbac.can_object(p["id"], acl["kind"], acl["id"], need) else f"You need {'Can edit' if need == 'CAN_EDIT' else 'Can manage'} on this item"
    if kind in ("table", "view", "column"):
        fqn = ident.rpartition(".")[0] if kind == "column" else ident
        held = rbac.can_object(p["id"], "table", fqn, "CAN_MANAGE") or rbac.holds_privilege(p["id"], "table", fqn, "APPLY TAG")
        return None if held else f"You need APPLY TAG or MANAGE on {fqn}"
    return None if rbac.has_any(p["id"], "catalog.write", "catalog.admin", "admin.manage") else "You need permission to change catalog objects"


def _require_edit(p: dict[str, Any], asset: dict[str, Any]) -> None:
    denied = _edit_denial(p, asset)
    if denied:
        raise HTTPException(status_code=403, detail=denied)


@router.get("/asset")
def asset_detail(asset_id: str, hidden: frozenset[str] = Depends(_hidden), p: dict[str, Any] = Depends(current_principal)):
    _ensure_fresh()
    a = _require(asset_id, hidden)
    denied = _edit_denial(p, a)
    detail = {**a, "usage": store.usage_for(asset_id), "certification_log": store.certification_log(asset_id),
              "related": store.related(a, hidden=hidden), "can_edit": denied is None, "edit_denied": denied}
    if a["type"] in ("table", "view"):
        detail["columns"] = store.list_assets(("column",), parent=a["fqn"], hidden=hidden)
        detail["grants"] = catalog_store.grants_for(a["fqn"])
    return detail


class FavoriteBody(BaseModel):
    asset_id: str
    favorite: bool


@router.put("/favorite")
def set_favorite(body: FavoriteBody, p: dict[str, Any] = Depends(current_principal), hidden: frozenset[str] = Depends(_hidden)):
    a = _require(body.asset_id, hidden)
    if a["type"] in ("table", "view"):
        # Tables and views share the catalog's favorites, so the star matches the Catalog explorer. Stars are one person's.
        if body.favorite:
            catalog_store.add_favorite(a["fqn"], a["type"], p["username"])
        else:
            catalog_store.remove_favorite(a["fqn"], p["username"])
    else:
        store.set_favorite(body.asset_id, p["username"], body.favorite)
    return store.get_asset(body.asset_id)


class OpenBody(BaseModel):
    asset_id: str


@router.post("/open")
def record_open(body: OpenBody, hidden: frozenset[str] = Depends(_hidden)):
    a = _require(body.asset_id, hidden)
    # Tables, notebooks and dashboards already count opens in their own stores; the rest are counted here.
    if a["type"] not in ("table", "view", "notebook", "dashboard"):
        store.record_open(body.asset_id)
    return {"ok": True}


# ---------------------------------------------------------------- domains

DOMAIN_ICONS = {"briefcase", "landmark", "users", "chart-pie", "megaphone", "shopping-basket", "truck", "gauge", "scale", "server", "leaf",
                "database", "book-open", "shield-check", "heart-pulse", "graduation-cap", "factory", "globe"}


class DomainBody(BaseModel):
    name: str
    description: str = ""
    subtitle: str = ""
    color: str = "#4f9dff"
    icon: str = "briefcase"
    tag: str | None = None
    technical_contacts: list[str] = []
    business_contacts: list[str] = []
    assign_keywords: list[str] = []


class DomainPatch(BaseModel):
    name: str | None = None
    description: str | None = None
    subtitle: str | None = None
    color: str | None = None
    icon: str | None = None
    technical_contacts: list[str] | None = None
    business_contacts: list[str] | None = None


_COLOR = re.compile(r"#[0-9a-fA-F]{6}")


def _guard(fn):
    try:
        return fn()
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e.args[0]) if e.args else "not found")
    except FileExistsError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _check_domain_fields(color: str | None, icon: str | None, name: str | None = None) -> None:
    # Domain names are written into search queries as domain:"name", so a double quote could not be read back.
    if name is not None and ('"' in name or len(name.strip()) > 80):
        raise HTTPException(status_code=400, detail="Domain names are limited to 80 characters and cannot contain double quotes")
    if color is not None and not _COLOR.fullmatch(color):
        raise HTTPException(status_code=400, detail="color must look like #4f9dff")
    if icon is not None and icon not in DOMAIN_ICONS:
        raise HTTPException(status_code=400, detail=f"icon must be one of {', '.join(sorted(DOMAIN_ICONS))}")


@router.get("/domains", **paged("items", ident=("id",)))
def list_domains(hidden: frozenset[str] = Depends(_hidden), p: dict[str, Any] = Depends(current_principal)):
    return {"items": store.list_domains(hidden), "can_curate": _can_curate(p)}


@router.post("/domains")
def create_domain(body: DomainBody, p: dict[str, Any] = Depends(_curator), hidden: frozenset[str] = Depends(_hidden)):
    _check_domain_fields(body.color, body.icon, body.name)
    _ensure_fresh()
    d = _guard(lambda: store.create_domain(body.model_dump(), p["username"]))
    # A domain defined by a tag, or created from a suggestion, starts with the assets that already match. Every matching asset joins, whoever creates the
    # domain: membership does not depend on what its creator may see (the response and every list count only what the reader may see).
    ids: set[str] = set()
    if body.tag:
        ids |= {a["asset_id"] for a in store.search(q="", filters={"tag": body.tag}, sort="name", limit=500, offset=0)["items"] if a["type"] != "column"}
    if body.assign_keywords:
        ids |= {a["asset_id"] for a in store.match_any(body.assign_keywords, 500)}
    if ids:
        store.assign_domain(sorted(ids), d["id"])
    d = store.get_domain(d["id"], hidden) or d
    audit(p, "discover.domain.create", "domain", d["id"], d["name"])
    return d


@router.patch("/domains/{domain_id}")
def update_domain(domain_id: str, body: DomainPatch, p: dict[str, Any] = Depends(_curator), hidden: frozenset[str] = Depends(_hidden)):
    _check_domain_fields(body.color, body.icon, body.name)
    _guard(lambda: store.update_domain(domain_id, body.model_dump()))
    d = store.get_domain(domain_id, hidden)
    audit(p, "discover.domain.update", "domain", domain_id, d["name"])
    return d


@router.delete("/domains/{domain_id}")
def delete_domain(domain_id: str, p: dict[str, Any] = Depends(_curator)):
    d = store.get_domain(domain_id)
    _guard(lambda: store.delete_domain(domain_id))
    audit(p, "discover.domain.delete", "domain", domain_id, d["name"] if d else None)
    return {"deleted": domain_id}


class AssignBody(BaseModel):
    asset_ids: list[str]
    domain_id: str | None = None


@router.put("/domain")
def assign_domain(body: AssignBody, p: dict[str, Any] = Depends(current_principal), hidden: frozenset[str] = Depends(_hidden)):
    if not body.asset_ids:
        raise HTTPException(status_code=400, detail="asset_ids is empty")
    for a in body.asset_ids:
        _require_edit(p, _require(a, hidden))
    _guard(lambda: store.assign_domain(body.asset_ids, body.domain_id))
    audit(p, "discover.domain.assign", "domain", body.domain_id, None, {"assets": body.asset_ids})
    return {"assigned": len(body.asset_ids), "domain_id": body.domain_id}


# ---------------------------------------------------------------- certification and tags

class CertBody(BaseModel):
    asset_id: str
    note: str = ""


@router.post("/certify")
def certify(body: CertBody, p: dict[str, Any] = Depends(current_principal), hidden: frozenset[str] = Depends(_hidden)):
    a = _require(body.asset_id, hidden)
    _require_edit(p, a)
    if a["type"] not in CERTIFIABLE:
        raise HTTPException(status_code=400, detail="Columns cannot be certified. Certify the table instead.")
    store.certify(body.asset_id, p["username"], body.note)
    audit(p, "discover.certify", "asset", body.asset_id, a["name"], {"note": body.note})
    return store.get_asset(body.asset_id)


@router.post("/uncertify")
def uncertify(body: CertBody, p: dict[str, Any] = Depends(current_principal), hidden: frozenset[str] = Depends(_hidden)):
    a = _require(body.asset_id, hidden)
    _require_edit(p, a)
    if not store.uncertify(body.asset_id, p["username"], body.note):
        raise HTTPException(status_code=409, detail="This asset is not certified")
    audit(p, "discover.uncertify", "asset", body.asset_id, a["name"], {"note": body.note})
    return store.get_asset(body.asset_id)


class TagsBody(BaseModel):
    asset_id: str
    tags: list[str]


@router.put("/tags")
def set_tags(body: TagsBody, p: dict[str, Any] = Depends(current_principal), hidden: frozenset[str] = Depends(_hidden)):
    _require_edit(p, _require(body.asset_id, hidden))
    clean = sorted({t.strip() for t in body.tags if t.strip()})
    if any(len(t) > 82 for t in clean):  # a 40 character key, ": " and a 40 character value, as the tag dialog allows
        raise HTTPException(status_code=400, detail="Tags are limited to 40 characters for the key and 40 for the value")
    store.set_extra_tags(body.asset_id, clean)
    return store.get_asset(body.asset_id)
