# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Visual Data Prep: saved flows, live schema analysis, previews, SQL generation, save as table or view, dbt export."""
import functools
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlglot import exp

from app.auth import prep_access
from app.pagination_routes import paged
from app.engines import EngineError, engine_names, get_engine
from app.governance import drop_cleanup
from app.governance.rewrite import DataPolicyDenied
from app.ingest import prep_dbt, prep_graph as pg
from app.ingest.errors import Conflict, IngestError, NotFound
from app.ingest.models import IDENT
from app.ingest.sink import catalog_of
from app.routers.settings import audit, current_principal, require
from app.routers.sql import run_and_log
from app.stores import catalog as catalog_store
from app.stores import prep as store
from app.stores import settings as settings_store
from app.stores import workspace

router = APIRouter(prefix="/api/prep", tags=["prep"])

SOURCE = "Visual Data Prep"
HIDDEN_CATALOGS = {"system", "temp"}


def _guard(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except NotFound as e:
            raise HTTPException(status_code=404, detail=str(e))
        except Conflict as e:
            raise HTTPException(status_code=409, detail=str(e))
        except DataPolicyDenied as e:
            raise HTTPException(status_code=403, detail=str(e))
        except (IngestError, EngineError) as e:
            raise HTTPException(status_code=400, detail=str(e))
    return wrapper


def _engine(name: str) -> str:
    if name not in pg.DIALECTS or name not in engine_names():
        raise IngestError(f"Visual Data Prep supports the engines {', '.join(sorted(pg.DIALECTS))}, not '{name}'")
    return name


# ---------- flows ----------

class FlowBody(BaseModel):
    name: str
    engine: str = "duckdb"
    graph: dict[str, Any] = {"nodes": [], "edges": []}


def _flow_name(name: str) -> str:
    n = name.strip()
    if not n or len(n) > 80:
        raise IngestError("Flow name must be 1 to 80 characters")
    return n


@router.get("/flows", **paged("items", ident=("id",)))
@_guard
def list_flows(who: dict[str, Any] = Depends(current_principal)):
    legacy = settings_store.owner()["username"]  # flows saved before the creator was recorded belong to the workspace owner
    places = workspace.placements()
    flows = sorted(store.list_flows(), key=lambda f: f["id"], reverse=True)
    flows.sort(key=lambda f: f["updated_at"], reverse=True)  # newest edit first; the id breaks a tie so two calls agree
    return {"items": [{**f, "owner": f["owner"] or legacy} for f in flows if prep_access.can(who, f, prep_access.VIEW, places)], "me": who["username"]}


@router.post("/flows", status_code=201, dependencies=[Depends(require("catalog.write"))])
@_guard
def create_flow(body: FlowBody, who: dict[str, Any] = Depends(current_principal)):
    pg.normalize_graph(body.graph)
    f = store.create_flow(_flow_name(body.name), _engine(body.engine), body.graph, who["username"])
    audit(who, "prep.create", "flow", str(f["id"]), f["name"])
    return f


@router.get("/flows/{flow_id}")
@_guard
def get_flow(flow_id: int, who: dict[str, Any] = Depends(current_principal)):
    return prep_access.require(who, store.get_flow(flow_id), prep_access.VIEW)


@router.put("/flows/{flow_id}", dependencies=[Depends(require("catalog.write"))])
@_guard
def update_flow(flow_id: int, body: FlowBody, who: dict[str, Any] = Depends(current_principal)):
    prep_access.require(who, store.get_flow(flow_id), prep_access.EDIT)
    pg.normalize_graph(body.graph)
    return store.update_flow(flow_id, _flow_name(body.name), _engine(body.engine), body.graph)



class FlowPatch(BaseModel):
    name: str | None = None
    favorite: bool | None = None


@router.patch("/flows/{flow_id}", dependencies=[Depends(require("catalog.write"))])
@_guard
def patch_flow(flow_id: int, body: FlowPatch, who: dict[str, Any] = Depends(current_principal)):
    """Rename or favorite a flow without sending its graph."""
    f = prep_access.require(who, store.get_flow(flow_id), prep_access.EDIT)
    if body.name is not None:
        f = store.rename_flow(flow_id, _flow_name(body.name))
    if body.favorite is not None:
        f = store.set_favorite(flow_id, body.favorite)
    return f


@router.post("/flows/{flow_id}/duplicate", status_code=201, dependencies=[Depends(require("catalog.write"))])
@_guard
def duplicate_flow(flow_id: int, who: dict[str, Any] = Depends(current_principal)):
    src = prep_access.require(who, store.get_flow(flow_id), prep_access.VIEW)
    taken = {f["name"] for f in store.list_flows()}
    name, n = f"{src['name']} (copy)", 2
    while name in taken:
        name, n = f"{src['name']} (copy {n})", n + 1
    f = store.create_flow(name, src["engine"], src["graph"], who["username"])
    audit(who, "prep.create", "flow", str(f["id"]), f["name"])
    return f


@router.delete("/flows/{flow_id}", dependencies=[Depends(require("catalog.write"))])
@_guard
def delete_flow(flow_id: int, who: dict[str, Any] = Depends(current_principal)):
    prep_access.require(who, store.get_flow(flow_id), prep_access.MANAGE)
    f = store.delete_flow(flow_id)
    audit(who, "prep.delete", "flow", str(flow_id), f["name"])
    return {"ok": True}


# ---------- catalog of source tables ----------

@router.get("/tables", **paged("tables", ident=("id",)))
@_guard
def source_tables(engine: str = "duckdb"):
    eng = get_engine(_engine(engine))
    seen: set[str] = set()
    out = []
    for s in eng.schemas():
        if s["catalog"] in HIDDEN_CATALOGS or s["schema"] in seen:
            continue
        seen.add(s["schema"])
        out += [{"schema": s["schema"], "name": t["name"], "type": "VIEW" if "VIEW" in t["type"].upper() else "TABLE", "id": f"{s['schema']}.{t['name']}"} for t in eng.tables(s["schema"])]  # `id`: what a page token follows (a table name alone repeats across schemas)
    return {"tables": sorted(out, key=lambda t: (t["schema"], t["name"]))}


# ---------- compile, preview, save ----------

class GraphBody(BaseModel):
    engine: str = "duckdb"
    graph: dict[str, Any]


class NodeBody(GraphBody):
    node_id: str


@router.post("/analyze")
@_guard
def analyze(body: GraphBody):
    compiled = pg.compile_graph(body.graph, _engine(body.engine))
    return {"nodes": pg.analysis(compiled)}


@router.post("/sql")
@_guard
def node_sql(body: NodeBody):
    engine = _engine(body.engine)
    compiled = pg.compile_graph(body.graph, engine, body.node_id)
    return {"sql": pg.render(compiled, body.node_id, engine)}


class PreviewBody(NodeBody):
    limit: int = 100


@router.post("/preview")
@_guard
def preview(body: PreviewBody):
    engine = _engine(body.engine)
    limit = max(1, min(body.limit, 1000))
    compiled = pg.compile_graph(body.graph, engine, body.node_id)
    sql = pg.render(compiled, body.node_id, engine, limit=limit)
    res = run_and_log(sql, engine=engine, schema_name=None, row_limit=limit, source=SOURCE)
    return {"sql": sql, "columns": res["columns"], "rows": res["rows"], "truncated": res["truncated"], "duration_ms": res["duration_ms"]}


class DistinctBody(NodeBody):
    column: str


@router.post("/distinct")
@_guard
def distinct_values(body: DistinctBody):
    """Up to 50 distinct values of a column of a node, for pivot values and filter hints."""
    engine = _engine(body.engine)
    compiled = pg.compile_graph(body.graph, engine, body.node_id)
    inner = pg.render(compiled, body.node_id, engine, pretty=False)  # an error on the node, or a refusal by table access (403), is reported before the column is looked up
    frame = compiled.frames[body.node_id]
    if body.column not in {c.name for c in frame.cols}:
        raise IngestError("That column is not in the node's output")
    col = exp.column(body.column, quoted=True).sql(dialect=pg.DIALECTS[engine])
    res = get_engine(engine).execute(f"SELECT DISTINCT {col} FROM ({inner}) AS _prep_distinct WHERE {col} IS NOT NULL ORDER BY 1 LIMIT 51", 51)
    values = [str(r[0]) for r in res.rows]
    return {"values": values[:50], "truncated": len(values) > 50}


class SaveBody(NodeBody):
    pass


def _prepare(engine: str, graph: dict[str, Any], node_id: str) -> dict[str, Any]:
    """Validate an Output node and build the statements that save it as a table or a view, replacing an existing object of the same name. Nothing runs here."""
    nodes, _ = pg.normalize_graph(graph)
    node = nodes.get(node_id)
    if node is None or node["type"] != "output":
        raise IngestError("Choose an Output node to save")
    cfg = node.get("config") or {}
    schema, table, kind = str(cfg.get("schema") or ""), str(cfg.get("table") or ""), cfg.get("materialization", "table")
    if not IDENT.fullmatch(schema) or not IDENT.fullmatch(table):
        raise IngestError("Set a schema and a table name on the Output node (letters, digits and underscores)")
    if kind not in ("table", "view"):
        raise IngestError("Materialization must be table or view")
    for n in nodes.values():
        c = n.get("config") or {}
        if n["type"] == "source" and str(c.get("schema") or "").lower() == schema.lower() and str(c.get("table") or "").lower() == table.lower():
            raise IngestError(f"The Output would replace its own source {schema}.{table}. Choose another table name.")
    compiled = pg.compile_graph(graph, engine, node_id)
    select = pg.render(compiled, node_id, engine)
    dialect = pg.DIALECTS[engine]
    qschema = exp.to_identifier(schema, quoted=True).sql(dialect=dialect)
    qname = f"{qschema}.{exp.to_identifier(table, quoted=True).sql(dialect=dialect)}"
    eng = get_engine(engine)
    existing = next((t for t in eng.tables(schema) if t["name"] == table), None)
    steps = [] if schema in {s["schema"] for s in eng.schemas()} else [f"CREATE SCHEMA IF NOT EXISTS {qschema}"]  # a statement that creates a schema asks for CREATE SCHEMA even when it exists
    if existing:
        steps.append(f"DROP {'VIEW' if 'VIEW' in existing['type'].upper() else 'TABLE'} {qname}")
    return {"schema": schema, "table": table, "kind": kind, "qname": qname, "steps": steps,
            "create": f"CREATE {'VIEW' if kind == 'view' else 'TABLE'} {qname} AS\n{select}"}


def _statements(engine: str, out: dict[str, Any]) -> list[str]:
    """What saving an output sends to the engine, one entry per call: Spark runs one statement per call, the others one transaction."""
    if engine == "spark":
        return [*out["steps"], out["create"]]
    return ["BEGIN;\n" + ";\n".join([*out["steps"], out["create"]]) + ";\nCOMMIT"]


def _require_access(engine: str, outs: list[dict[str, Any]]) -> None:
    """Raises DataPolicyDenied (403) when table access refuses any statement of any output for the caller, before one of them runs."""
    eng = get_engine(engine)
    for out in outs:
        for statement in _statements(engine, out):
            eng.governed_plan(statement)


def _materialize(engine: str, out: dict[str, Any], who: dict[str, Any]) -> dict[str, Any]:
    """Save a prepared Output node. The statements run on the governed engine as the caller: CREATE TABLE on the schema, and MANAGE on an object it replaces."""
    schema, table, kind = out["schema"], out["table"], out["kind"]
    eng = get_engine(engine)
    *before, script = _statements(engine, out)
    with drop_cleanup.keeping_metadata():  # the DROP of an existing output is half of a replace: owner, grants, tags and masks stay on the object
        for s in before:
            eng.execute(s)
        run_and_log(script, engine=engine, schema_name=None, row_limit=1, source=SOURCE)
    rows = eng.execute(f"SELECT count(*) FROM {out['qname']}", 1).rows[0][0]
    catalog = catalog_of(eng, schema)
    if catalog:
        catalog_store.add_event(f"{catalog}.{schema}.{table}", "visual data prep", "prep", f"saved as {kind}, {rows:,} rows", None, None, "success")
    audit(who, "prep.save", kind, f"{schema}.{table}", table, {"engine": engine, "rows": rows})
    return {"engine": engine, "schema": schema, "table": table, "kind": kind, "row_count": rows, "catalog": catalog,
            "sql": script}


@router.post("/save", dependencies=[Depends(require("catalog.write"))])
@_guard
def save_output(body: SaveBody, who: dict[str, Any] = Depends(current_principal)):
    engine = _engine(body.engine)
    return _materialize(engine, _prepare(engine, body.graph, body.node_id), who)


class RunBody(GraphBody):
    flow_id: int | None = None


@router.post("/run", dependencies=[Depends(require("catalog.write"))])
@_guard
def run_all(body: RunBody, who: dict[str, Any] = Depends(current_principal)):
    """Run the whole flow: materialize every Output node in turn. A failing output does not stop the others, but a refusal by table access does: every output is
    checked against the caller's privileges first and nothing is written when one is refused (403)."""
    if body.flow_id is not None:
        prep_access.require(who, store.get_flow(body.flow_id), prep_access.RUN)
    engine = _engine(body.engine)
    nodes, _ = pg.normalize_graph(body.graph)
    outputs = [(nid, n) for nid, n in nodes.items() if n["type"] == "output"]
    if not outputs:
        raise IngestError("Add an Output step to run this flow. Run all saves each Output as a table or a view.")
    started = int(time.time() * 1000)
    prepared: dict[str, dict[str, Any]] = {}
    unprepared: dict[str, str] = {}
    for nid, _n in outputs:
        try:
            prepared[nid] = _prepare(engine, body.graph, nid)
        except DataPolicyDenied:
            raise
        except (IngestError, EngineError, NotFound, Conflict) as e:
            unprepared[nid] = str(e)
    _require_access(engine, list(prepared.values()))
    results = []
    for nid, n in outputs:
        t0 = time.time()
        row: dict[str, Any] = {"node_id": nid, "label": n.get("label") or nid}
        try:
            if nid in unprepared:
                raise IngestError(unprepared[nid])
            saved = _materialize(engine, prepared[nid], who)
            row.update(status="success", schema=saved["schema"], table=saved["table"], kind=saved["kind"], row_count=saved["row_count"], catalog=saved["catalog"])
        except (IngestError, EngineError, NotFound, Conflict) as e:
            row.update(status="failed", error=str(e))
        row["duration_ms"] = int((time.time() - t0) * 1000)
        results.append(row)
    run = {"started_at": started, "engine": engine, "status": "success" if all(r["status"] == "success" for r in results) else "failed", "outputs": results}
    if body.flow_id is not None:
        store.set_last_run(body.flow_id, run)
    return run


class ExportBody(NodeBody):
    flow_id: int | None = None
    flow_name: str = "Untitled flow"


@router.post("/export-dbt", dependencies=[Depends(require("code.execute"))])
@_guard
def export_dbt(body: ExportBody, who: dict[str, Any] = Depends(current_principal)):
    if body.flow_id is not None:
        prep_access.require(who, store.get_flow(body.flow_id), prep_access.EDIT)
    engine = _engine(body.engine)
    result = prep_dbt.export(body.flow_id, body.flow_name, body.graph, engine, body.node_id)
    if body.flow_id is not None:
        store.set_dbt_export(body.flow_id, {"model": result["model"], "files": result["files"], "node_id": body.node_id})
    audit(who, "prep.export_dbt", "model", result["model"], result["model"], {"files": result["files"]})
    return result
