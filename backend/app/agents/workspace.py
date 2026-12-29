# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Workspace tools shared by the hosted MCP server and by agents: SQL, catalog browsing, query history, dbt models, Vyx, vector search, Document Intelligence and the knowledge graph.

Every function takes the calling principal's context so permissions apply the same way no matter how a tool is reached. SQL is read-only unless
the caller asks for writes AND holds `catalog.write`.
"""
import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterator

from pydantic import BaseModel, ValidationError

from app import dbtmeta
from app.ai.governance import datarules, enforce
from app.ai.governance.scope import ai_scope
from app.ai import context, vyx_pipeline, sqlkit
from app.auth import rbac
from app.engines import DEFAULT_ENGINE, EngineError, engine_names
from app.governance import context as governance
from app.kg import ai as kg_ai
from app.routers.sql import run_and_log
from app.stores import vyx as vyx_store
from app.stores import history
from app.vector import index as vindex

MAX_ROWS = 200
MAX_CELL = 500


class ToolError(Exception):
    """A failure the model or MCP client should see as the tool's error text."""


@dataclass
class Ctx:
    principal: dict[str, Any]
    source: str  # label written to query history, e.g. "MCP" or "Agent: sales-bot"

    def holds(self, permission: str) -> bool:
        return rbac.has_permission(self.principal["id"], permission)

    def require(self, permission: str) -> None:
        if not self.holds(permission):
            raise ToolError(f"Your account lacks the '{permission}' permission needed for this tool")


def _engine(name: str | None) -> str:
    names = engine_names()
    if name:
        if name not in names:
            raise ToolError(f"Unknown engine '{name}'. Available: {', '.join(names)}")
        return name
    return DEFAULT_ENGINE if DEFAULT_ENGINE in names else names[0]


def _cell(v: Any) -> Any:
    return v[:MAX_CELL] + "..." if isinstance(v, str) and len(v) > MAX_CELL else v


async def run_sql(ctx: Ctx, sql: str, engine: str | None = None, read_only: bool = True, limit: int = 100) -> dict[str, Any]:
    ctx.require("sql.execute")
    eng = _engine(engine)
    if not read_only:
        ctx.require("catalog.write")
    checked = sqlkit.validate(sql, eng, allowed=None, allow_writes=not read_only)
    if not checked.ok:
        raise ToolError(checked.error or "The statement was rejected")
    if not read_only and sqlkit.classify(checked.sql, eng).write:
        gate = enforce.write_gate(interactive=False, who="agents and MCP clients")  # nobody is there to confirm a statement a model chose to write
        if gate.refused:
            raise ToolError(gate.message or "The AI governance policy refuses this statement")
    limit = max(1, min(int(limit), MAX_ROWS))
    try:
        res = await asyncio.to_thread(run_and_log, checked.sql, engine=eng, schema_name=None, row_limit=limit, source=ctx.source)
    except EngineError as e:
        raise ToolError(str(e)) from e
    columns, rows, report = datarules.prepare([c["name"] for c in res["columns"]], res["rows"], checked.tables)  # what the model may read; see ai/governance/datarules.py
    out = {"engine": eng, "columns": columns, "rows": [[_cell(v) for v in r] for r in rows],
           "row_count": res["row_count"], "truncated": res["truncated"], "duration_ms": res["duration_ms"]}
    if report["dropped_columns"] or report["truncated_rows"]:
        out["policy"] = report
    return out


def list_catalogs(ctx: Ctx, engine: str | None = None) -> dict[str, Any]:
    ctx.require("catalog.read")
    eng = _engine(engine)
    return {"engine": eng, "catalogs": sorted({s["catalog"] for s in context.visible_schemas(eng) if s.get("catalog")})}


def list_schemas(ctx: Ctx, engine: str | None = None, catalog: str | None = None) -> dict[str, Any]:
    ctx.require("catalog.read")
    eng = _engine(engine)
    return {"engine": eng, "schemas": sorted({s["schema"] for s in context.visible_schemas(eng) if not catalog or s.get("catalog") == catalog})}


def list_tables(ctx: Ctx, engine: str | None = None, schema: str | None = None) -> dict[str, Any]:
    ctx.require("catalog.read")
    eng = _engine(engine)
    tables = [t for t in context.list_tables(eng) if not schema or t["schema"] == schema]
    return {"engine": eng, "tables": tables[:300], "truncated": len(tables) > 300}


def list_columns(ctx: Ctx, schema: str, table: str, engine: str | None = None) -> dict[str, Any]:
    ctx.require("catalog.read")
    eng = _engine(engine)
    cols = context.visible_columns(eng, schema, table)
    if not cols:
        raise ToolError(f"{schema}.{table} does not exist or has no columns")
    cols, _ = datarules.schema_columns(schema, table, cols)  # columns the AI governance policy keeps out of prompts
    return {"engine": eng, "table": f"{schema}.{table}", "columns": cols}


def describe_table(ctx: Ctx, schema: str, table: str, engine: str | None = None) -> dict[str, Any]:
    """Columns with types, dbt descriptions and sample values, as the text a model can read."""
    ctx.require("catalog.read")
    eng = _engine(engine)
    try:
        return {"engine": eng, "table": f"{schema}.{table}", "description": context.table_block(eng, schema, table)}
    except EngineError as e:
        raise ToolError(str(e)) from e


def query_history(ctx: Ctx, limit: int = 20, search: str | None = None, status: str | None = None) -> dict[str, Any]:
    ctx.require("sql.execute")
    items, total = history.search(text=search, status=status, engine=None, source=None, user=None, statement_id=None, min_duration_ms=None, max_duration_ms=None,
                                  since=None, until=None, statement_type=None, limit=max(1, min(int(limit), 100)), offset=0, only_user=history.visible_user(ctx.principal))
    return {"total": total, "items": [{"id": i["id"], "statement": i["statement"][:1000], "status": i["status"], "error": i["error"], "duration_ms": i["duration_ms"],
                                       "row_count": i["row_count"], "engine": i["engine"], "source": i["source"], "user": i["user"], "started_at": i["started_at"]} for i in items]}


def list_dbt_models(ctx: Ctx, search: str | None = None) -> dict[str, Any]:
    ctx.require("catalog.read")
    try:
        g = dbtmeta.load_graph()
    except dbtmeta.ManifestError as e:
        raise ToolError(f"The dbt project could not be read: {e}") from e
    needle = (search or "").lower()
    models = []
    for n in g.nodes.values():
        if n["type"] != "model" or (needle and needle not in n["name"].lower() and needle not in n["description"].lower()):
            continue
        models.append({"name": n["name"], "relation": n["fqn"], "materialized": n["materialized"], "description": n["description"], "tags": n["tags"], "path": n["path"]})
    return {"models": sorted(models, key=lambda m: m["name"])}


# ---------- vyx ----------

def find_space(ref: str) -> dict[str, Any]:
    ref = (ref or "").strip()
    spaces = vyx_store.list_spaces()
    for s in spaces:
        if s["id"] == ref:
            return s
    matches = [s for s in spaces if s["name"].lower() == ref.lower()]
    if len(matches) == 1:
        return matches[0]
    names = ", ".join(s["name"] for s in spaces) or "none"
    if len(matches) > 1:
        raise ToolError(f"Several Vyx spaces are called '{ref}'. Use the space id instead. Available: {names}")
    raise ToolError(f"No Vyx space '{ref}'. Available: {names}")


def _space_allowed(space: dict[str, Any], principal: dict[str, Any]) -> bool:
    from app.routers import vyx as vyx_router
    return vyx_router._allowed(space, principal, "CAN_RUN")


MAX_QUESTION = 4000


async def ask_vyx(ctx: Ctx, space: str, question: str, conversation_id: str | None = None) -> dict[str, Any]:
    """Ask a Vyx space as the calling principal. Each call is one traced, audited answer. A clarifying question comes back with
    `needs_clarification` and a `conversation_id`; pass that id with the reply to continue the same thread."""
    from app.routers.settings import audit
    listed = find_space(space)
    sp = vyx_store.get_space(listed["id"])
    if sp is None:
        raise ToolError(f"No Vyx space '{space}'")
    if not _space_allowed(sp, ctx.principal):
        audit(ctx.principal, "vyx.access.denied", "vyx_space", sp["id"], sp["name"], {"needed": "CAN_RUN", "via": ctx.source}, outcome="denied")
        raise ToolError(f"Your account may not run questions in the Vyx space '{sp['name']}'")
    question = (question or "").strip()
    if not question:
        raise ToolError("Ask a question")
    if len(question) > MAX_QUESTION:
        raise ToolError(f"The question is longer than {MAX_QUESTION} characters")
    username = ctx.principal["username"]
    if conversation_id:
        conv = vyx_store.get_conversation(conversation_id)
        if conv is None or conv["space_id"] != sp["id"] or conv["kind"] != "api" or conv["username"] != username:
            raise ToolError("That conversation does not exist in this space for your account")
    else:
        conv = vyx_store.create_conversation(sp["id"], " ".join(question.split())[:60], username, kind="api")
    last = None
    with governance.as_principal(ctx.principal), ai_scope(space=sp["id"]):  # data policies and audit see the caller, not whoever started the process
        async for event in vyx_pipeline.answer(sp, conv["id"], question, via="agent" if ctx.source.startswith("Agent") else "mcp"):
            if event["type"] == "message":
                last = event["message"]
    if last is None:
        raise ToolError("Vyx did not answer")
    if last.get("error") and not last.get("content"):
        raise ToolError(last["error"])
    shown, report = vyx_pipeline.prompt_view(sp, {"columns": last.get("columns") or [], "rows": (last.get("rows") or [])[:MAX_ROWS]})
    rows = [[_cell(v) for v in r] for r in shown["rows"]]
    out = {"answer": last.get("content"), "sql": last.get("sql"), "columns": last.get("columns"), "rows": rows, "row_count": last.get("row_count"),
           "truncated": bool(last.get("truncated")) or (last.get("row_count") or 0) > len(rows), "error": last.get("error"), "trusted": last.get("trusted"),
           "needs_clarification": last.get("kind") == "clarification", "conversation_id": conv["id"]}
    if report["dropped_columns"] or report["truncated_rows"]:
        out["policy"] = report
    return out


# ---------- vector ----------

async def vector_search(ctx: Ctx, index: str, query: str, k: int = 5, mode: str = "hybrid") -> dict[str, Any]:
    ctx.require("catalog.read")
    if not rbac.can_object(ctx.principal["id"], "vector-index", index, "CAN_USE"):  # the table behind a table index is checked again inside the query
        raise ToolError(f"Your account may not search the AI Search index '{index}'")
    try:
        res = await vindex.query(index, query, k, mode)
    except vindex.IndexOpError as e:
        raise ToolError(str(e)) from e
    return {"index": index, "hits": res["hits"], "mode": res["mode"]}


# ---------- Document Intelligence ----------

_DI_MAX_MD = 6000


async def _di(ctx: Ctx, project: str, document: str | None, source: str | None) -> tuple[Any, str, Any]:
    """(service module, project id, the document argument for the call) after the permission check; a source string is a URL or a `catalog.schema.volume/path`."""
    from app.docintel import service

    ctx.require("docintel.run")
    if bool(document) == bool(source):
        raise ToolError("Give either document (a document id) or source (a volume path or URL)")
    with _di_errors():
        proj = service.find_project(project)
    return service, proj.id, document or service.source_of(str(source))


@contextmanager
def _di_errors() -> Iterator[None]:
    """A Document Intelligence failure as the tool's error text. Resolving a configuration name is part of the call, so it belongs inside the block."""
    from app.docintel.errors import DocIntelError

    try:
        yield
    except DocIntelError as e:
        raise ToolError(e.message) from e


def _di_options(model: type[BaseModel], **values: Any) -> Any:
    """Options for a call. MCP does not check arguments against the input schema, so a value the option does not allow is the tool's error text."""
    try:
        return model(**values)
    except ValidationError as e:
        raise ToolError("; ".join(f"{'.'.join(str(p) for p in x['loc'])}: {x['msg']}" for x in e.errors())) from e


def _di_cites(field: Any) -> list[dict[str, Any]]:
    return [{"page": c.page, "quote": c.quote[:160], "grounded": c.grounded} for c in field.citations[:2]]


async def docintel_parse(ctx: Ctx, project: str, document: str | None = None, source: str | None = None) -> dict[str, Any]:
    svc, pid, ref = await _di(ctx, project, document, source)
    with _di_errors():
        res = await svc.parse(ref, project_id=pid)
    doc = res.document
    md = doc.markdown if doc else ""
    return {"document_id": res.document_record.id if res.document_record else None, "pages": res.summary.page_count, "language": res.summary.language, "cached": res.summary.cached,
            "strategy": res.summary.strategy, "markdown": md[:_DI_MAX_MD], "truncated": len(md) > _DI_MAX_MD,
            "tables": [{"page": b.page, "rows": b.table.to_rows()[:20]} for b in (doc.tables()[:5] if doc else []) if b.table]}


async def docintel_extract(ctx: Ctx, project: str, schema: str, document: str | None = None, source: str | None = None, engine: str = "auto") -> dict[str, Any]:
    from app.docintel.models import ExtractOptions

    svc, pid, ref = await _di(ctx, project, document, source)
    with _di_errors():
        res = await svc.extract(ref, svc.find_config_ref("schema", schema, pid), _di_options(ExtractOptions, engine=engine), project_id=pid)
    return {"document_id": res.document_id, "schema": {"name": res.schema_ref.name, "version": res.schema_ref.version} if res.schema_ref else None, "engine": res.engine,
            "confidence": res.overall_confidence, "needs_review": res.needs_review, "missing_required": res.missing_required, "warnings": res.warnings,
            "fields": {n: {"value": f.normalized_value if f.normalized_value is not None else f.value, "confidence": f.confidence, "status": f.status, "citations": _di_cites(f)}
                       for n, f in res.fields.items()}}


async def docintel_classify(ctx: Ctx, project: str, taxonomy: str, document: str | None = None, source: str | None = None) -> dict[str, Any]:
    svc, pid, ref = await _di(ctx, project, document, source)
    with _di_errors():
        res = await svc.classify(ref, svc.find_config_ref("taxonomy", taxonomy, pid), project_id=pid)
    return {"document_id": res.document_id, "labels": [{"label": x.label, "confidence": x.confidence} for x in res.labels], "unknown": res.unknown, "engine": res.engine,
            "needs_review": res.needs_review, "top_scores": dict(sorted(res.scores.items(), key=lambda kv: -kv[1])[:5])}


async def docintel_process(ctx: Ctx, project: str, document: str | None = None, source: str | None = None, dry_run: bool = False) -> dict[str, Any]:
    from app.docintel.models import ProcessOptions

    svc, pid, ref = await _di(ctx, project, document, source)
    with _di_errors():
        run = await svc.process(ref, pid, _di_options(ProcessOptions, dry_run=dry_run, wait=True))
    ex, cl, de = run.extraction, run.classification, run.decision
    return {"run_id": run.id, "document_id": run.document_id, "status": run.status, "label": cl.labels[0].label if cl and cl.labels else None,
            "fields": ex.values if ex else {}, "confidence": ex.overall_confidence if ex else None, "outcome": de.outcome if de else None,
            "explanation": de.explanation if de else None, "review_item_ids": run.review_item_ids, "error": run.error}


# ---------- knowledge graph ----------

def _graph_tool(ctx: Ctx, fn: Callable[..., Any], **args: Any) -> Any:
    """Run a knowledge graph function as the caller: the graph is filtered to what that person may see."""
    ctx.require("catalog.read")
    try:
        return fn(ctx.principal, **args)
    except (LookupError, ValueError) as e:
        raise ToolError(str(e)) from e


def graph_search(ctx: Ctx, query: str, kinds: list[str] | None = None, limit: int = 10) -> dict[str, Any]:
    return _graph_tool(ctx, kg_ai.search, query=query, kinds=kinds, limit=limit)


def graph_neighbors(ctx: Ctx, node: str, depth: int = 1, direction: str = "both", kinds: list[str] | None = None) -> dict[str, Any]:
    return _graph_tool(ctx, kg_ai.neighbors, node=node, depth=depth, direction=direction, kinds=kinds)


def graph_path(ctx: Ctx, source: str, target: str) -> dict[str, Any]:
    return _graph_tool(ctx, kg_ai.path, source=source, target=target)


def graph_impact(ctx: Ctx, node: str, column: str | None = None, direction: str = "down", change: str = "drop") -> dict[str, Any]:
    return _graph_tool(ctx, kg_ai.impact, node=node, column=column, direction=direction, change=change)


def glossary_lookup(ctx: Ctx, term: str) -> dict[str, Any]:
    return _graph_tool(ctx, kg_ai.glossary_lookup, term=term)


# ---------- registry used by the MCP server ----------

@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    run: Callable[[Ctx, dict[str, Any]], Awaitable[Any]]


def _obj(props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required or []}


_ENGINE = {"type": "string", "description": "Engine name. Defaults to duckdb."}


async def _sync(fn: Callable[..., Any], ctx: Ctx, args: dict[str, Any]) -> Any:
    return await asyncio.to_thread(fn, ctx, **args)


def _wrap_sync(fn: Callable[..., Any]) -> Callable[[Ctx, dict[str, Any]], Awaitable[Any]]:
    async def run(ctx: Ctx, args: dict[str, Any]) -> Any:
        return await _sync(fn, ctx, args)
    return run


def _wrap_async(fn: Callable[..., Awaitable[Any]]) -> Callable[[Ctx, dict[str, Any]], Awaitable[Any]]:
    async def run(ctx: Ctx, args: dict[str, Any]) -> Any:
        return await fn(ctx, **args)
    return run


TOOLS: list[Tool] = [
    Tool("run_sql", f"Run one SQL statement and return up to {MAX_ROWS} rows. Read-only by default; set read_only to false to allow INSERT, UPDATE, DELETE and CREATE TABLE (needs the catalog.write permission). Qualify tables as schema.table.",
         _obj({"sql": {"type": "string", "description": "A single SQL statement"}, "engine": _ENGINE, "read_only": {"type": "boolean", "default": True},
               "limit": {"type": "integer", "default": 100, "description": f"Maximum rows, up to {MAX_ROWS}"}}, ["sql"]), _wrap_async(run_sql)),
    Tool("list_catalogs", "List the catalogs of an engine.", _obj({"engine": _ENGINE}), _wrap_sync(list_catalogs)),
    Tool("list_schemas", "List the schemas of an engine, optionally within one catalog.", _obj({"engine": _ENGINE, "catalog": {"type": "string"}}), _wrap_sync(list_schemas)),
    Tool("list_tables", "List tables and views, optionally within one schema.", _obj({"engine": _ENGINE, "schema": {"type": "string"}}), _wrap_sync(list_tables)),
    Tool("list_columns", "List the columns and types of one table.", _obj({"schema": {"type": "string"}, "table": {"type": "string"}, "engine": _ENGINE}, ["schema", "table"]),
         _wrap_sync(list_columns)),
    Tool("describe_table", "Describe a table for writing SQL: columns, types, dbt descriptions and sample values.",
         _obj({"schema": {"type": "string"}, "table": {"type": "string"}, "engine": _ENGINE}, ["schema", "table"]), _wrap_sync(describe_table)),
    Tool("query_history", "Recent SQL statements run in this workspace, newest first.",
         _obj({"limit": {"type": "integer", "default": 20}, "search": {"type": "string", "description": "Text to look for in the statement"},
               "status": {"type": "string", "enum": ["FINISHED", "FAILED", "CANCELED"]}}), _wrap_sync(query_history)),
    Tool("list_dbt_models", "List the dbt models of this workspace with descriptions.", _obj({"search": {"type": "string"}}), _wrap_sync(list_dbt_models)),
    Tool("ask_vyx", "Ask a Vyx space a business question in plain language. It writes and runs the SQL and returns the answer. When the reply has needs_clarification, answer its question by calling again with the returned conversation_id.",
         _obj({"space": {"type": "string", "description": "Vyx space name or id"}, "question": {"type": "string"},
               "conversation_id": {"type": "string", "description": "Continue a previous ask_vyx conversation (from the last result)"}}, ["space", "question"]), _wrap_async(ask_vyx)),
    Tool("vector_search", "Search an AI Search index (vector, full-text or hybrid) and return the best matching passages with scores.",
         _obj({"index": {"type": "string", "description": "Index name"}, "query": {"type": "string"}, "k": {"type": "integer", "default": 5},
               "mode": {"type": "string", "enum": ["hybrid", "vector", "fulltext"], "default": "hybrid"}}, ["index", "query"]), _wrap_async(vector_search)),
    Tool("docintel_parse", "Parse a document (PDF, Word, PowerPoint, Excel, HTML, text or a scanned image) with Document Intelligence and return its markdown, language and tables. Give a document id, or a source: a catalog volume path (catalog.schema.volume/file.pdf) or a URL.",
         _obj({"project": {"type": "string", "description": "Document Intelligence project name or id"}, "document": {"type": "string", "description": "A stored document id"},
               "source": {"type": "string", "description": "catalog.schema.volume/path or an https URL"}}, ["project"]), _wrap_async(docintel_parse)),
    Tool("docintel_extract", "Extract structured fields from a document with a stored extraction schema. Every field has a value, a confidence from 0 to 1, a status (found, missing, ambiguous) and a citation with page and quote.",
         _obj({"project": {"type": "string"}, "schema": {"type": "string", "description": "Schema name or id, optionally name@1.2.0"}, "document": {"type": "string"},
               "source": {"type": "string", "description": "catalog.schema.volume/path or an https URL"},
               "engine": {"type": "string", "enum": ["auto", "rules", "llm", "hybrid"], "default": "auto", "description": "rules needs no model"}}, ["project", "schema"]), _wrap_async(docintel_extract)),
    Tool("docintel_classify", "Classify a document against a stored taxonomy. Returns the labels with confidences and whether it needs review. When unknown is true no label reached the taxonomy's minimum confidence, so labels holds only a best guess or the taxonomy's unknown label, never a confident label.",
         _obj({"project": {"type": "string"}, "taxonomy": {"type": "string", "description": "Taxonomy name or id"}, "document": {"type": "string"},
               "source": {"type": "string", "description": "catalog.schema.volume/path or an https URL"}}, ["project", "taxonomy"]), _wrap_async(docintel_classify)),
    Tool("docintel_process", "Run a document through a Document Intelligence project end to end: parse, classify, extract and decide with the project's defaults. A policy may send it to a review queue, approve or route it. Use dry_run to see the decision without executing actions.",
         _obj({"project": {"type": "string"}, "document": {"type": "string"}, "source": {"type": "string", "description": "catalog.schema.volume/path or an https URL"},
               "dry_run": {"type": "boolean", "default": False}}, ["project"]), _wrap_async(docintel_process)),
    Tool("graph_search", "Search the knowledge graph for tables, columns, dashboards, notebooks, jobs, models, Vyx spaces and glossary terms by name or description. Returns ids to use with the other graph tools.",
         _obj({"query": {"type": "string"}, "kinds": {"type": "array", "items": {"type": "string"}, "description": "Limit to entity kinds such as table, view, column, dashboard, notebook, query, job, vyx, model, term"},
               "limit": {"type": "integer", "default": 10}}, ["query"]), _wrap_sync(graph_search)),
    Tool("graph_neighbors", "Assets directly related to one asset in the knowledge graph (lineage, readers, joins, owners, tags, glossary terms). direction up means what it is built from, down what uses it.",
         _obj({"node": {"type": "string", "description": "Asset id (table:schema.table) or a table name"}, "depth": {"type": "integer", "default": 1, "description": "Hops, up to 3"},
               "direction": {"type": "string", "enum": ["both", "up", "down"], "default": "both"}, "kinds": {"type": "array", "items": {"type": "string"}}}, ["node"]), _wrap_sync(graph_neighbors)),
    Tool("graph_path", "Find how two assets are connected, for example a raw table and a dashboard: the shortest lineage path, else the shortest chain of relationships.",
         _obj({"source": {"type": "string"}, "target": {"type": "string"}}, ["source", "target"]), _wrap_sync(graph_path)),
    Tool("graph_impact", "What breaks if an asset or one of its columns is dropped, renamed or changed: dependent tables, dashboards, notebooks, models and tests, each marked breaks, may_break or unverified.",
         _obj({"node": {"type": "string", "description": "Asset id or table name"}, "column": {"type": "string", "description": "Check one column of the table"},
               "direction": {"type": "string", "enum": ["down", "up"], "default": "down", "description": "down: what depends on it. up: what it depends on"},
               "change": {"type": "string", "enum": ["drop", "rename", "type"], "default": "drop"}}, ["node"]), _wrap_sync(graph_impact)),
    Tool("glossary_lookup", "Look up a business glossary term (or synonym): its definition, owner, status and the tables and columns it describes.",
         _obj({"term": {"type": "string"}}, ["term"]), _wrap_sync(glossary_lookup)),
]
BY_NAME = {t.name: t for t in TOOLS}
# The role permission each tool enforces when it runs (the `ctx.require` inside it). ask_vyx has none: the space's access list decides.
TOOL_PERMISSION: dict[str, str] = {
    "run_sql": "sql.execute", "query_history": "sql.execute",
    **dict.fromkeys(("list_catalogs", "list_schemas", "list_tables", "list_columns", "describe_table", "list_dbt_models", "vector_search", "graph_search", "graph_neighbors",
                     "graph_path", "graph_impact", "glossary_lookup"), "catalog.read"),
    **dict.fromkeys(("docintel_parse", "docintel_extract", "docintel_classify", "docintel_process"), "docintel.run"),
}
SKILL_PERMISSION = "code.execute"  # skill tools run Python on the server


def needs(name: str) -> str | None:
    """The permission tool `name` enforces when it runs, None when an object's access list decides. A name that is not a workspace tool is a skill tool."""
    return TOOL_PERMISSION.get(name) if name in BY_NAME else SKILL_PERMISSION


async def call(ctx: Ctx, name: str, args: dict[str, Any]) -> Any:
    """Runs a tool as `ctx.principal`: engines, catalog listings and audit see that user's data policies, not the process owner's."""
    try:
        with governance.as_principal(ctx.principal):
            return await BY_NAME[name].run(ctx, args)
    except TypeError as e:  # a missing or unexpected argument
        raise ToolError(f"Bad arguments for {name}: {e}") from e
