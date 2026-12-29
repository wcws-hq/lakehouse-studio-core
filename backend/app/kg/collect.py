# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Collectors: one function per source, each returning the nodes and edges that source contributes.

Nodes are {"id", "kind", "name", "fqn", "owner", "description", "href", "updated_at", "source", "props"}; edges are {"source", "target", "kind", "weight",
"last_activity", "origin", "props"} read as "source <kind> target" (a dashboard `reads` a table, a table `derives_from` another). A collector raises when
its store is unreadable; `build.run` keeps what the previous build found for that source and reports the error.

Entity ids share one namespace with Discover: `table:<fqn>` (views too), `column:<fqn>.<column>`, `dbt_model:<unique id>`, `notebook:<id>`, `query:<id>`,
`dashboard:<id>`, `vyx:<id>`, `job:<id>`, `agent:<name>` ...
"""
import re
from dataclasses import dataclass, field
from typing import Any

from app import lineagegraph
from app.dbtsync import load_synced, nodes_with_status
from app.kg.kinds import column_id, table_id
from app.stores import agents as agent_store
from app.stores import catalog as catalog_store
from app.stores import jobs as jobs_store
from app.stores import ml as ml_store
from app.stores import settings as settings_store
from app.stores import vector as vector_store
from app.stores import docintel as docintel_store
from app.stores import vyx as vyx_store

MIN_MENTION_NAME = 4  # table names shorter than this ("t", "log") are common words and never match by text
MAX_COLUMN_PROP = 400
MAX_DBT_SELECT_NODES = 200
MAX_RUNS = 500


class Skipped(Exception):
    """A source that cannot be read right now for a known, non-error reason (MLflow not running); the previous rows are kept."""


@dataclass
class Ctx:
    model: lineagegraph.Model
    users: dict[str, dict[str, Any]] = field(default_factory=dict)  # username -> principal

    def owner_user(self, owner: str | None) -> str | None:
        """The username an owner string refers to (a username, the part before @, or a display name), else None."""
        if not owner:
            return None
        low = owner.strip().lower()
        for u in self.users.values():
            if u["username"].lower() == low or u["username"].split("@")[0].lower() == low or (u.get("display_name") or "").lower() == low:
                return u["username"]
        return None


Result = tuple[list[dict[str, Any]], list[dict[str, Any]]]


def node(nid: str, kind: str, name: str, source: str, *, fqn: str | None = None, owner: str | None = None, description: str = "", href: str | None = None,
         updated_at: int | None = None, props: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"id": nid, "kind": kind, "name": name, "fqn": fqn, "owner": owner, "description": description or "", "href": href, "updated_at": updated_at,
            "source": source, "props": props or {}}


def edge(source: str, target: str, kind: str, origin: str, *, weight: float = 1.0, last: int | None = None, props: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"source": source, "target": target, "kind": kind, "weight": weight, "last_activity": last, "origin": origin, "props": props or {}}


def _table_path(t: dict[str, Any]) -> str:
    return f"/catalog?obj={t['catalog']}/{t['schema']}/{t['name']}"


# ---------------------------------------------------------------- warehouse: tables, views, columns, lineage, joins, usage

def _column_nodes_wanted(ctx: Ctx, extra: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """Columns that get a node of their own: ends of column lineage, tagged columns, dbt test targets and term-linked ones (`extra`)."""
    model = ctx.model
    out: set[tuple[str, str]] = set(extra)
    for (src, tgt), pairs in model.col_edges.items():
        for sc, tc in pairs:
            out.add((src, sc))
            out.add((tgt, tc))
    for fqn, col, _k, _v in catalog_store.all_column_tags():
        out.add((fqn, col))
    return {(f, c) for f, c in out if f in model.tables and any(x["name"] == c for x in model.tables[f]["columns"])}


def warehouse(ctx: Ctx, extra_columns: set[tuple[str, str]]) -> Result:
    model = ctx.model
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    tags = catalog_store.all_tags()
    for fqn, t in model.tables.items():
        comments = catalog_store.comments_for(fqn)
        nodes.append(node(table_id(fqn), t["kind"], t["name"], "warehouse", fqn=fqn, owner=t["owner"], description=t["description"], href=_table_path(t),
                          updated_at=t["updated_at"],
                          props={"schema": f"{t['catalog']}.{t['schema']}", "column_count": len(t["columns"]), "dbt": t["dbt"],
                                 "columns": [{"name": c["name"], "type": c["type"], "comment": comments.get(c["name"], "")} for c in t["columns"]][:MAX_COLUMN_PROP],
                                 "catalog_tags": [f"{x['key']}: {x['value']}" if x["value"] else x["key"] for x in tags.get(fqn, [])]}))
    for fqn, col in sorted(_column_nodes_wanted(ctx, extra_columns)):
        t = model.tables[fqn]
        meta = next(c for c in t["columns"] if c["name"] == col)
        nodes.append(node(column_id(fqn, col), "column", col, "warehouse", fqn=f"{fqn}.{col}", owner=t["owner"], description=catalog_store.comments_for(fqn).get(col, ""),
                          href=_table_path(t), props={"table": table_id(fqn), "type": meta["type"]}))
        edges.append(edge(table_id(fqn), column_id(fqn, col), "has_column", "warehouse"))
    for (src, tgt), e in model.edges.items():
        if src.startswith("table:") and tgt.startswith("table:"):
            edges.append(edge(tgt, src, "derives_from", "warehouse", last=e["last_activity"], props={"via": sorted(e["kinds"])}))
    for (src, tgt), pairs in model.col_edges.items():
        for sc, tc in sorted(pairs):
            edges.append(edge(column_id(tgt, tc), column_id(src, sc), "derives_from", "warehouse", props={"via": ["column"]}))
    for (a, b), n in model.joins.items():
        edges.append(edge(table_id(a), table_id(b), "joins_with", "warehouse", weight=float(n)))
    for (user, fqn, kind), u in model.usage.items():
        username = ctx.owner_user(user)
        if username and fqn in model.tables:
            edges.append(edge(f"user:{username}", table_id(fqn), kind, "warehouse", weight=float(u["count"]), last=u["last"] or None))
    return nodes, edges


# ---------------------------------------------------------------- dbt

def dbt_test_columns(ctx: Ctx) -> set[tuple[str, str]]:
    """(table fqn, column) pairs dbt tests target; they get column nodes so a test edge has somewhere to land."""
    g, _ = load_synced(False)
    out: set[tuple[str, str]] = set()
    if not g:
        return out
    for e in g.edges:
        tgt, src = g.nodes.get(e["target"]), g.nodes.get(e["source"])
        if tgt and src and tgt["type"] == "test" and tgt.get("column") and src["fqn"] in ctx.model.tables:
            out.add((src["fqn"], tgt["column"]))
    return out


def dbt(ctx: Ctx) -> Result:
    g, _ = load_synced(False)
    if not g:
        raise Skipped("no dbt manifest yet, dbt resources kept from the last build")
    model = ctx.model
    status = {n["id"]: n for n in nodes_with_status(g)}
    nodes, edges = [], []
    for uid, n in g.nodes.items():
        if n["type"] not in ("model", "seed", "source", "snapshot", "test"):
            continue
        st = status.get(uid, {})
        kind = f"dbt_{n['type']}"
        props = {"resource_type": n["type"], "materialized": n["materialized"], "tags": n["tags"], "path": n["path"], "last_run": st.get("last_run"), "status": st.get("status")}
        if n["type"] == "test":
            props |= {"column": n.get("column"), "test_name": n.get("test_name"), "severity": n.get("severity")}
        nodes.append(node(f"{kind}:{uid}", kind, n["name"], "dbt", fqn=n["fqn"] or uid, owner="dbt", description=n["description"], href="/dbt",
                          updated_at=lineagegraph._ms(st.get("last_run")), props=props))
        if n["type"] != "test" and n["fqn"] in model.tables:
            edges.append(edge(f"{kind}:{uid}", table_id(n["fqn"]), "materializes", "dbt"))
    for e in g.edges:
        tgt, src = g.nodes.get(e["target"]), g.nodes.get(e["source"])
        if not tgt or not src or tgt["type"] != "test" or not src["fqn"] or src["fqn"] not in model.tables:
            continue
        col = tgt.get("column")
        has_col = bool(col) and any(c["name"] == col for c in model.tables[src["fqn"]]["columns"])
        edges.append(edge(f"dbt_test:{e['target']}", column_id(src["fqn"], col) if has_col else table_id(src["fqn"]), "tests", "dbt"))
    return nodes, edges


# ---------------------------------------------------------------- workspace, dashboards, Vyx

def _mentions(text: str, tables: dict[str, dict[str, Any]], already: set[str]) -> set[str]:
    """Tables whose name appears as a whole word in free text that does not read them in SQL."""
    low = text.lower()
    return {fqn for fqn, t in tables.items() if fqn not in already and len(t["name"]) >= MIN_MENTION_NAME
            and re.search(rf"(?<!\w){re.escape(t['name'].lower())}(?!\w)", low)}


def readers(ctx: Ctx) -> dict[str, Result]:
    """Notebooks and queries (source workspace), dashboards with their datasets (dashboards) and Vyx spaces (vyx)."""
    model = ctx.model
    out: dict[str, Result] = {"workspace": ([], []), "dashboards": ([], []), "vyx": ([], [])}
    for a in lineagegraph.reader_assets():
        e = a["entity"]
        kind, nid = e["kind"], e["id"]
        refs = model.references(a["texts"])
        if kind in ("notebook", "query"):
            nodes, edges = out["workspace"]
            nodes.append(node(nid, kind, e["name"], "workspace", fqn=e["path"], owner=e["owner"], href=e["href"], updated_at=e["updated_at"], props={"acl": {"kind": kind, "id": nid.split(":", 1)[1]}}))
            for fqn, (cols, star) in refs.items():
                edges.append(edge(nid, table_id(fqn), "reads", "workspace", last=e["updated_at"], props={"columns": sorted(cols)[:MAX_COLUMN_PROP], "star": star}))
            for fqn in _mentions(a["text"], model.tables, set(refs)):
                edges.append(edge(nid, table_id(fqn), "mentions", "workspace", last=e["updated_at"]))
        elif kind == "dashboard":
            nodes, edges = out["dashboards"]
            did = nid.split(":", 1)[1]
            acl = {"kind": "dashboard", "id": did}
            nodes.append(node(nid, kind, e["name"], "dashboards", fqn=e["path"], owner=e["owner"], href=e["href"], updated_at=e["updated_at"], props={"acl": acl}))
            for i, ds in enumerate(a["datasets"]):
                name = ds["name"] or f"dataset {i + 1}"
                dsid = f"dataset:{did}/{ds['id'] or i}"
                nodes.append(node(dsid, "dataset", name, "dashboards", fqn=f"{e['path']}/{name}", owner=e["owner"], href=e["href"], updated_at=e["updated_at"],
                                  props={"acl": acl, "sql": ds["sql"][:2000]}))
                edges.append(edge(nid, dsid, "uses", "dashboards", last=e["updated_at"]))
                for fqn, (cols, star) in model.references([ds["sql"]]).items():
                    edges.append(edge(dsid, table_id(fqn), "reads", "dashboards", last=e["updated_at"], props={"columns": sorted(cols)[:MAX_COLUMN_PROP], "star": star}))
        else:
            nodes, edges = out["vyx"]
            sid = nid.split(":", 1)[1]
            nodes.append(node(nid, kind, e["name"], "vyx", fqn=e["path"], owner=e["owner"], href=e["href"], updated_at=e["updated_at"], props={"acl": {"kind": "vyx-space", "id": sid}}))
            found: set[str] = set()
            for ref in a["tables"]:
                parts = ref.split(".")
                if len(parts) == 3 and ref in model.tables:
                    found.add(ref)
                elif len(parts) == 2:
                    found |= {f for f, v in model.tables.items() if v["schema"] == parts[0] and v["name"] == parts[1]}
            for fqn in sorted(found):
                edges.append(edge(nid, table_id(fqn), "reads", "vyx", last=e["updated_at"], props={"columns": [], "star": True}))
    return out


# ---------------------------------------------------------------- jobs

def _selected_models(select: str | None, names: dict[str, str]) -> set[str]:
    """dbt node ids a `dbt run --select` string names (plain names with optional graph operators); every model when there is no selector."""
    if not select or not select.strip():
        return set(names.values())
    return {names[tok.strip("+@").split(":", 1)[-1]] for tok in select.split() if tok.strip("+@").split(":", 1)[-1] in names}


def jobs(ctx: Ctx) -> Result:
    from app import job_tasks
    model = ctx.model
    g, _ = load_synced(False)
    models = {n["name"]: uid for uid, n in g.nodes.items() if n["type"] == "model"} if g else {}
    nodes, edges = [], []
    for j in jobs_store.list_jobs():
        jid = f"job:{j['id']}"
        sched = j.get("schedule") or {}
        nodes.append(node(jid, "job", j["name"], "jobs", fqn=f"Jobs/{j['name']}", owner=j["owner"], description=j.get("description") or "", href=f"/jobs/{j['id']}",
                          updated_at=j["updated_at"], props={"acl": {"kind": "job", "id": str(j["id"])}, "tasks": [{"key": t.get("task_key"), "type": t.get("type")} for t in j["tasks"]], "cron": sched.get("cron"),
                                                            "paused": bool(sched.get("paused")), "scheduled": bool(sched)}))
        for t in job_tasks.with_nested(j["tasks"]):  # a For each task's nested task reads and writes like any other
            cfg = t.get("config") or {}
            kind = t.get("type")
            if kind == "notebook" and cfg.get("notebook_id"):
                edges.append(edge(f"notebook:{cfg['notebook_id']}", jid, "scheduled_by", "jobs"))
            elif kind == "dashboard" and cfg.get("dashboard_id"):
                edges.append(edge(f"dashboard:{cfg['dashboard_id']}", jid, "scheduled_by", "jobs"))
            elif kind == "sql":
                if cfg.get("query_id"):
                    edges.append(edge(f"query:{cfg['query_id']}", jid, "scheduled_by", "jobs"))
                texts = [cfg["statement"]] if cfg.get("statement") else []
                for tree in (x for s in texts for x in lineagegraph.parse_sql(s)):
                    target, _select = lineagegraph.select_of(tree)
                    if target is not None and (written := model.resolve(target)):
                        edges.append(edge(jid, table_id(written), "writes", "jobs"))
                for fqn, (cols, star) in model.references(texts).items():
                    edges.append(edge(jid, table_id(fqn), "reads", "jobs", props={"columns": sorted(cols)[:MAX_COLUMN_PROP], "star": star}))
            elif kind == "dbt" and g:
                for uid in sorted(_selected_models(cfg.get("select"), models))[:MAX_DBT_SELECT_NODES]:
                    edges.append(edge(f"dbt_model:{uid}", jid, "scheduled_by", "jobs"))
    return nodes, edges


# ---------------------------------------------------------------- agents

def agents(ctx: Ctx) -> Result:
    spaces = {s["name"]: s["id"] for s in vyx_store.list_spaces()}
    indexes = {i["name"] for i in vector_store.list_indexes()}
    nodes, edges = [], []
    for a in agent_store.list_agents():
        aid = f"agent:{a['name']}"
        tools = a.get("tools") or {}
        nodes.append(node(aid, "agent", a["name"], "agents", fqn=f"Agents/{a['name']}", owner=a.get("updated_by"), description=a.get("description") or "",
                          href=f"/ai-gateway/agents/{a['name']}", props={"acl": {"kind": "agent", "id": a["name"]}, "deployed": bool(a.get("deployed")), "model": a.get("model"),
                                                                      "runs": a.get("run_count", 0)}))
        for ref in tools.get("vyx") or []:
            sid = spaces.get(ref) or (ref if ref in spaces.values() else None)
            if sid:
                edges.append(edge(aid, f"vyx:{sid}", "uses", "agents"))
        for ref in tools.get("vector") or []:
            if ref in indexes:
                edges.append(edge(aid, f"vector_index:{ref}", "uses", "agents"))
    return nodes, edges


# ---------------------------------------------------------------- ML: serving endpoints, feature views, models, experiments

def serving(ctx: Ctx) -> Result:
    model = ctx.model
    nodes, edges = [], []
    for ep in ml_store.list_endpoints():
        eid = f"endpoint:{ep['name']}"
        nodes.append(node(eid, "endpoint", ep["name"], "serving", fqn=f"Serving/{ep['name']}", owner=ep.get("created_by"), description=ep.get("description") or "",
                          href=f"/serving/{ep['name']}", updated_at=ep.get("updated_at"),
                          props={"acl": {"kind": "serving-endpoint", "id": ep["name"]}, "state": ep.get("desired_state"), "model_name": ep["model_name"],
                                 "ref_type": ep["ref_type"], "ref": ep["ref"]}))
        target = f"model_version:{ep['model_name']}/{ep['ref']}" if ep["ref_type"] == "version" else f"model:{ep['model_name']}"
        edges.append(edge(target, eid, "served_by", "serving", props={"ref": f"{ep['ref_type']} {ep['ref']}"}))
    for v in ml_store.list_views():
        vid = f"feature_view:{v['name']}"
        nodes.append(node(vid, "feature_view", v["name"], "serving", fqn=f"Features/{v['name']}", description=v.get("description") or "", href=f"/features/views/{v['name']}",
                          updated_at=v.get("updated_at"), props={"acl": {"kind": "feature-view", "id": v["name"]}, "features": v["feature_columns"], "entity": v["entity"],
                                                                 "online": v["online"]}))
        for fqn in [f for f, t in model.tables.items() if t["schema"] == v["schema_name"] and t["name"] == v["table_name"]]:
            edges.append(edge(vid, table_id(fqn), "reads", "serving", props={"columns": sorted({*v["feature_columns"], v["key_column"]}), "star": False}))
    return nodes, edges


def mlflow(ctx: Ctx) -> Result:
    """Registered models, their versions and experiments from the MLflow tracking server when it is already running (a refresh does not start it)."""
    from mlflow.entities import ViewType

    from app.ml import registry, tracking
    from app.ml.procs import http_ok
    if not http_ok(tracking.server().health_url, 2.0):
        raise Skipped("MLflow is not running, models and experiments kept from the last build")
    c = tracking.client()
    by_name: dict[str, list[str]] = {}
    for fqn, t in ctx.model.tables.items():
        for key in (t["name"], f"{t['schema']}.{t['name']}", fqn):
            by_name.setdefault(key, []).append(fqn)

    def tables_of(run: Any) -> set[str]:
        out: set[str] = set()
        for d in registry.run_datasets(run):
            out |= set(by_name.get(d.get("table") or d["name"], []))
        return out

    nodes, edges = [], []
    for m in c.search_registered_models(max_results=1000):
        mid = f"model:{m.name}"
        tags = dict(m.tags or {})
        nodes.append(node(mid, "model", m.name, "mlflow", fqn=m.name, owner=tags.get("lakehouse.owner"), description=m.description or "", href=f"/models/{m.name}",
                          updated_at=m.last_updated_timestamp, props={"acl": {"kind": "registered-model", "id": m.name}, "certification": tags.get("lakehouse.certification")}))
        for v in c.search_model_versions("name = '" + m.name.replace("'", "''") + "'", max_results=1000):
            vid = f"model_version:{m.name}/{v.version}"
            nodes.append(node(vid, "model_version", f"{m.name} v{v.version}", "mlflow", fqn=f"{m.name}/{v.version}",
                              owner=dict(v.tags or {}).get("lakehouse.created_by") or v.user_id, description=v.description or "",
                              href=f"/models/{m.name}/versions/{v.version}", updated_at=v.last_updated_timestamp,
                              props={"acl": {"kind": "registered-model", "id": m.name}, "stage": v.current_stage, "run_id": v.run_id}))
            edges.append(edge(vid, mid, "version_of", "mlflow"))
            if v.run_id:
                try:
                    edges += [edge(vid, table_id(fqn), "trained_on", "mlflow") for fqn in sorted(tables_of(c.get_run(v.run_id)))]
                except Exception:  # noqa: BLE001 - a deleted run only loses its training lineage
                    continue
    for e in c.search_experiments(view_type=ViewType.ACTIVE_ONLY, max_results=1000):
        if e.name.startswith(("agents/", "vyx/")):
            continue  # traces of agents and Vyx spaces, not experiments people train in
        eid = f"experiment:{e.experiment_id}"
        nodes.append(node(eid, "experiment", e.name, "mlflow", fqn=e.name, owner=dict(e.tags or {}).get("lakehouse.owner"), href=f"/experiments/{e.experiment_id}",
                          updated_at=e.last_update_time, props={"acl": {"kind": "experiment", "id": str(e.experiment_id)}}))
        seen: set[str] = set()
        for r in c.search_runs([e.experiment_id], max_results=MAX_RUNS):
            seen |= tables_of(r)
        edges += [edge(eid, table_id(fqn), "trained_on", "mlflow") for fqn in sorted(seen)]
    return nodes, edges


# ---------------------------------------------------------------- search indexes

def vector(ctx: Ctx) -> Result:
    model = ctx.model
    nodes, edges = [], []
    for i in vector_store.list_indexes():
        vid = f"vector_index:{i['name']}"
        src = i.get("source") or {}
        nodes.append(node(vid, "vector_index", i["name"], "vector", fqn=f"AI Search/{i['name']}", owner=i.get("created_by"), description=i.get("description") or "",
                          href=f"/compute/ai-search/{i['name']}", props={"status": i.get("status"), "source_kind": src.get("kind"), "documents": i.get("doc_count", 0)}))
        if src.get("kind") == "table" and src.get("table"):
            for fqn in [f for f, t in model.tables.items() if t["name"] == src["table"] and (not src.get("schema") or t["schema"] == src["schema"])]:
                edges.append(edge(vid, table_id(fqn), "indexes", "vector"))
    return nodes, edges


# ---------------------------------------------------------------- document intelligence

MAX_DOCINTEL_DOCUMENTS = 500  # documents listed per project; the project node carries the true count


def _iso_ms(text: str | None) -> int | None:
    from datetime import datetime

    try:
        return int(datetime.fromisoformat(text).timestamp() * 1000) if text else None
    except ValueError:
        return None


def docintel(ctx: Ctx) -> Result:
    """Projects, extraction schemas, taxonomies, policies and documents. A project `writes` its results table; every other object is `part_of` its project."""
    from app.docintel import results_table
    from app.docintel.models import ProjectSettings

    model = ctx.model
    nodes, edges = [], []
    for p in docintel_store.list_projects():
        pid = f"docintel_project:{p['id']}"
        acl = {"kind": "docintel-project", "id": p["id"]}
        counts = docintel_store.project_counts(p["id"])
        nodes.append(node(pid, "docintel_project", p["name"], "docintel", fqn=f"Document Intelligence/{p['name']}", owner=p.get("created_by"), description=p.get("description") or "",
                          href=f"/docintel/{p['id']}", updated_at=_iso_ms(p.get("updated_at")), props={"acl": acl, **counts}))
        settings = ProjectSettings.model_validate(p["settings"])
        try:
            fqn = results_table.table_fqn(p, settings)
        except Exception:  # noqa: BLE001 - a malformed table setting must not hide the project
            fqn = None
        if fqn and fqn in model.tables:
            edges.append(edge(pid, table_id(fqn), "writes", "docintel"))
        for d in docintel_store.list_documents(p["id"], limit=MAX_DOCINTEL_DOCUMENTS)[0]:
            did = f"docintel_document:{d['id']}"
            nodes.append(node(did, "docintel_document", d["filename"], "docintel", fqn=f"Document Intelligence/{p['name']}/{d['filename']}", owner=d.get("created_by"),
                              href=f"/docintel/{p['id']}/documents/{d['id']}", updated_at=_iso_ms(d.get("created_at")),
                              props={"acl": acl, "status": d["status"], "pages": d.get("pages"), "mime": d.get("mime"), "language": d.get("language")}))
            edges.append(edge(did, pid, "part_of", "docintel"))
    kinds = {"schema": ("docintel_schema", "docintel-schema", "schemas"), "taxonomy": ("docintel_taxonomy", "docintel-taxonomy", "taxonomies"), "policy": ("docintel_policy", "docintel-policy", "policies")}
    for kind, (node_kind, acl_kind, tab) in kinds.items():
        for c in docintel_store.list_configs(kind, None, None, False, 500, 0)[0]:
            cid = f"{node_kind}:{c['id']}"
            latest = c.get("latest") or {}
            nodes.append(node(cid, node_kind, c["name"], "docintel", fqn=f"Document Intelligence/{kind}/{c['name']}", owner=c.get("created_by"), description=c.get("description") or "",
                              href=f"/docintel/{c['project_id']}/{tab}/{c['id']}" if c.get("project_id") else "/docintel", updated_at=_iso_ms(c.get("updated_at")),
                              props={"acl": {"kind": acl_kind, "id": c["id"]}, "version": latest.get("version"), "versions": c.get("version_count", 0)}))
            if c.get("project_id"):
                edges.append(edge(cid, f"docintel_project:{c['project_id']}", "part_of", "docintel"))
    return nodes, edges


# ---------------------------------------------------------------- people

def people() -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Users and groups, membership edges, and the active users by username."""
    nodes, edges, users = [], [], {}
    for u in settings_store.list_principals("user"):
        if u["active"]:
            users[u["username"]] = u
            nodes.append(node(f"user:{u['username']}", "user", u["display_name"] or u["username"], "people", fqn=u["username"],
                              props={"username": u["username"], "principal_id": u["id"]}))
    for g in settings_store.list_groups():
        nodes.append(node(f"group:{g['name']}", "group", g["name"], "people", fqn=g["name"], description=g.get("description") or "", props={"principal_id": g["id"]}))
        edges += [edge(f"user:{m['username']}", f"group:{g['name']}", "member_of", "people") for m in g["members"] if m["kind"] == "user" and m["username"] in users]
    return nodes, edges, users


def owners(ctx: Ctx, nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`owned_by` from every asset whose owner string names a known user."""
    return [edge(n["id"], f"user:{u}", "owned_by", "people") for n in nodes
            if n["kind"] not in ("user", "group", "domain", "tag", "term", "column") and (u := ctx.owner_user(n.get("owner")))]
