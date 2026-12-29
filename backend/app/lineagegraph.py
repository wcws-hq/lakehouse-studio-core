# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Lineage model: tables and views, the SQL that defines them, and the assets that read them.

This model is also the lineage kernel of the knowledge graph (`app/kg/build.py` reads its tables, column lineage, usage and reader assets and
persists them with everything else); the lineage page keeps reading it directly.

Edges come from four places, all derived from data the app already holds:
  * the dbt manifest (model dependencies, tagged `dbt`),
  * view definitions in the default engine (`view`),
  * CREATE TABLE/VIEW ... AS SELECT and INSERT ... SELECT statements in the SQL history (`query`),
  * notebooks, saved queries, dashboards and Vyx spaces that read a table (`reads`).

Column lineage is computed from the same defining SELECTs with sqlglot, against the live column list of every
table, so `select *` expands correctly. Node ids match the Discover asset ids (`table:<fqn>`, `notebook:<id>`).
"""
import logging
import re
import threading
import time
from datetime import datetime
from typing import Any, Iterator

import sqlglot
from sqlglot import exp
from sqlglot.lineage import lineage as sqlglot_lineage

from app import dbtmeta, workers
from app.dbtsync import load_synced, nodes_with_status
from app.engines import DEFAULT_ENGINE, get_engine
from app.governance import context as governance
from app.kg.access import Gate
from app.stores import catalog as catalog_store
from app.stores import dashboards, vyx, history, workspace
from app.stores import lake as lake_registry
from app.stores import settings as settings_store

CACHE_MS = 20_000
RETRY_MS = 5_000
HISTORY_SCAN = 4000
MAX_STATEMENT_CHARS = 20_000
HIDDEN_CATALOGS = {"duckdb": {"system", "temp"}}
INTERNAL_SCHEMAS = "('information_schema','pg_catalog')"
MAX_NODES = 250
DAY_MS = 86_400_000

log = logging.getLogger(__name__)
_lock = threading.Lock()  # held while a model is built, so concurrent cold or forced callers share one build
_flag = threading.Lock()
# "failed_at"/"error": the last rebuild failed (cleared by the next success); the model stays in use and the next attempt waits CACHE_MS.
_cache: dict[str, Any] = {"at": 0, "model": None, "refreshing": False, "failed_at": 0, "error": None}


def _ms(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return int(value)
    try:
        return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


class Model:
    def __init__(self) -> None:
        self.tables: dict[str, dict[str, Any]] = {}
        self.entities: dict[str, dict[str, Any]] = {}
        self.edges: dict[tuple[str, str], dict[str, Any]] = {}
        self.col_edges: dict[tuple[str, str], set[tuple[str, str]]] = {}
        self.up: dict[str, set[str]] = {}
        self.down: dict[str, set[str]] = {}
        self.reader_columns: dict[tuple[str, str], tuple[set[str], bool]] = {}  # (reader entity id, table fqn) -> (column names mentioned, selects *)
        self.usage: dict[tuple[str, str, str], dict[str, int]] = {}  # (user, table fqn, "reads" | "writes") -> {"count", "last"} from the SQL history
        self.joins: dict[tuple[str, str], int] = {}  # sorted table pair -> statements that join them
        self.generated_at = int(time.time() * 1000)
        self.default_catalog: str | None = None
        self.errors: list[str] = []
        self._schema: dict[str, dict[str, dict[str, dict[str, str]]]] = {}

    # ------------------------------------------------------------ construction

    def add_edge(self, src: str, tgt: str, kind: str, ts: int | None) -> None:
        if src == tgt:
            return
        e = self.edges.setdefault((src, tgt), {"source": src, "target": tgt, "kinds": set(), "last_activity": None})
        e["kinds"].add(kind)
        if ts is not None and (e["last_activity"] is None or ts > e["last_activity"]):
            e["last_activity"] = ts
        self.up.setdefault(tgt, set()).add(src)
        self.down.setdefault(src, set()).add(tgt)

    def resolve(self, t: exp.Table) -> str | None:
        """Map a table reference in SQL to a known `catalog.schema.table`, or None."""
        name = t.name
        if not name:
            return None
        schema = t.db or None
        catalog = t.catalog or None
        if catalog and schema:
            fqn = f"{catalog}.{schema}.{name}"
            return fqn if fqn in self.tables else None
        candidates = [f for f, v in self.tables.items() if v["name"].lower() == name.lower()
                      and (schema is None or v["schema"].lower() == schema.lower())
                      and (catalog is None or v["catalog"].lower() == catalog.lower())]
        if not candidates:
            return None
        if len(candidates) > 1:
            preferred = [f for f in candidates if self.tables[f]["catalog"] == self.default_catalog and self.tables[f]["schema"] == "main"]
            candidates = preferred or sorted(candidates)
        return candidates[0]

    def _qualified(self, tree: exp.Expression) -> exp.Expression:
        """Copy of `tree` with every table that resolves to a known relation fully qualified."""
        tree = tree.copy()
        ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
        for t in list(tree.find_all(exp.Table)):
            if not t.db and t.name.lower() in ctes:
                continue
            fqn = self.resolve(t)
            if fqn:
                cat, sch, name = fqn.split(".", 2)
                t.set("catalog", exp.to_identifier(cat))
                t.set("db", exp.to_identifier(sch))
                t.set("this", exp.to_identifier(name))
        return tree

    def sources_of(self, select: exp.Expression) -> set[str]:
        ctes = {c.alias_or_name.lower() for c in select.find_all(exp.CTE)}
        found = set()
        for t in select.find_all(exp.Table):
            if not t.db and t.name.lower() in ctes:
                continue
            fqn = self.resolve(t)
            if fqn:
                found.add(fqn)
        return found

    def add_definition(self, target: str, select: exp.Expression, kind: str, ts: int | None) -> None:
        """Record that `target` is built from `select`: table edges plus column edges."""
        if target not in self.tables:
            return
        sources = self.sources_of(select)
        for s in sources:
            self.add_edge(f"table:{s}", f"table:{target}", kind, ts)
        if not sources:
            return
        qualified = self._qualified(select)
        for col in self.tables[target]["columns"]:
            try:
                node = sqlglot_lineage(col["name"], qualified, schema=self._schema, dialect="duckdb")
            except Exception:  # sqlglot raises many kinds of errors for SQL it cannot resolve
                continue
            for leaf in node.walk():
                if leaf.downstream or not isinstance(leaf.source, exp.Table):
                    continue
                src = self.resolve(leaf.source)
                scol = leaf.name.rsplit(".", 1)[-1]
                if src and src != target and any(c["name"] == scol for c in self.tables[src]["columns"]):
                    self.col_edges.setdefault((src, target), set()).add((scol, col["name"]))

    def references(self, sql_texts: list[str]) -> dict[str, tuple[set[str], bool]]:
        """Tables the SQL reads: {fqn: (lower-cased column names the statement mentions, whether it selects *)}. Columns are matched by name only."""
        out: dict[str, tuple[set[str], bool]] = {}
        for text in sql_texts:
            for tree in parse_sql(text):
                cols = {c.name.lower() for c in tree.find_all(exp.Column) if c.name}
                star = tree.find(exp.Star) is not None
                for fqn in self.sources_of(tree):
                    old_cols, old_star = out.get(fqn, (set(), False))
                    out[fqn] = (old_cols | cols, old_star or star)
        return out

    def add_reader(self, entity: dict[str, Any], sql_texts: list[str], extra_tables: list[str] | None = None) -> None:
        """Link tables read by an asset's SQL (and explicitly listed tables) to the asset."""
        refs = self.references(sql_texts)
        found: set[str] = set(refs)
        for ref in extra_tables or []:
            parts = ref.split(".")
            if len(parts) == 3 and ref in self.tables:
                found.add(ref)
            elif len(parts) == 2:
                found |= {f for f, v in self.tables.items() if v["schema"] == parts[0] and v["name"] == parts[1]}
            else:
                found |= {f for f, v in self.tables.items() if v["name"] == parts[-1]}
        if not found:
            return
        self.entities[entity["id"]] = entity
        for fqn in found:
            self.add_edge(f"table:{fqn}", entity["id"], "reads", entity["updated_at"])
            cols, star = refs.get(fqn, (set(), True))  # a table listed without SQL (a Vyx space) may be read through any of its columns
            self.reader_columns[(entity["id"], fqn)] = (cols, star)


def parse_sql(text: str) -> list[exp.Expression]:
    try:
        return [t for t in sqlglot.parse(text, read="duckdb") if t is not None]
    except sqlglot.errors.SqlglotError:
        return []


def select_of(stmt: exp.Expression) -> tuple[exp.Table | None, exp.Expression | None]:
    """(target table, defining SELECT) for CREATE ... AS SELECT and INSERT INTO ... SELECT."""
    if isinstance(stmt, exp.Create) and isinstance(stmt.this, exp.Table) and stmt.args.get("expression") is not None:
        return stmt.this, stmt.args["expression"]
    if isinstance(stmt, exp.Create) and isinstance(stmt.this, exp.Schema) and isinstance(stmt.this.this, exp.Table) and stmt.args.get("expression") is not None:
        return stmt.this.this, stmt.args["expression"]
    if isinstance(stmt, exp.Insert) and stmt.args.get("expression") is not None:
        tgt = stmt.this.this if isinstance(stmt.this, exp.Schema) else stmt.this
        if isinstance(tgt, exp.Table):
            return tgt, stmt.args["expression"]
    return None, None


def py_sql_strings(source: str) -> list[str]:
    """SQL embedded in notebook cells: whole `%sql` cells, spark.sql("...") calls and triple-quoted strings."""
    stripped = source.strip()
    if stripped.lower().startswith("%sql"):
        return [stripped[4:]]
    out = re.findall(r"(?:spark|self\.spark)\.sql\(\s*(?:f?\"\"\"(.*?)\"\"\"|f?'''(.*?)''')", source, re.S)
    texts = [a or b for a, b in out]
    texts += re.findall(r"(?:spark|self\.spark)\.sql\(\s*f?\"([^\"\n]+)\"", source)
    texts += re.findall(r"(?:spark|self\.spark)\.sql\(\s*f?'([^'\n]+)'", source)
    return texts


def looks_like_sql(source: str) -> bool:
    return bool(re.match(r"\s*(select|with|create|insert|merge|drop|alter|describe|show)\b", source, re.I))


# ---------------------------------------------------------------- build

def _load_tables(model: Model) -> None:
    eng = get_engine(DEFAULT_ENGINE)
    hidden = HIDDEN_CATALOGS.get(eng.name, set())
    rows = eng.execute(
        "select table_catalog, table_schema, table_name, table_type from information_schema.tables "
        f"where table_schema not in {INTERNAL_SCHEMAS} order by 1, 2, 3", 1_000_000).rows
    cols = eng.execute(
        "select table_catalog, table_schema, table_name, column_name, data_type from information_schema.columns "
        f"where table_schema not in {INTERNAL_SCHEMAS} order by 1, 2, 3, ordinal_position", 1_000_000).rows
    by_table: dict[str, list[dict[str, str]]] = {}
    for cat, sch, tbl, col, typ in cols:
        by_table.setdefault(f"{cat}.{sch}.{tbl}", []).append({"name": col, "type": typ})
    for cat, sch, name, ttype in rows:
        if cat in hidden:
            continue
        fqn = f"{cat}.{sch}.{name}"
        model.tables[fqn] = {"fqn": fqn, "catalog": cat, "schema": sch, "name": name,
                             "kind": "view" if "VIEW" in ttype.upper() else "table", "columns": by_table.get(fqn, [])}
        # sqlglot only needs the column names to resolve `select *` and qualify columns; engine-specific type names it cannot parse (HUGEINT) would abort the lineage.
        model._schema.setdefault(cat, {}).setdefault(sch, {})[name] = {c["name"]: "varchar" for c in by_table.get(fqn, [])}
    if eng.name == "duckdb":
        for row in lake_registry.all_tables():  # registered Delta tables are DuckDB views over the Delta log
            if (t := model.tables.get(f"{row['catalog']}.{row['schema']}.{row['name']}")):
                t["kind"] = "table"
    if model.tables:
        model.default_catalog = min(model.tables.values(), key=lambda t: (t["schema"] != "main", t["fqn"]))["catalog"]
    owners = catalog_store.owners_of(list(model.tables))
    modified = catalog_store.last_modified(list(model.tables))
    comments = catalog_store.comments_under(list(model.tables))
    for fqn, t in model.tables.items():
        t["owner"] = owners.get(fqn)
        t["updated_at"] = _ms(modified.get(fqn))
        t["description"] = comments.get(fqn, "")
        t["dbt"] = None


def _load_views(model: Model) -> None:
    eng = get_engine(DEFAULT_ENGINE)
    if eng.name != "duckdb":
        return
    rows = eng.execute("select database_name, schema_name, view_name, sql from duckdb_views() where not internal", 100_000).rows
    for cat, sch, name, sql in rows:
        fqn = f"{cat}.{sch}.{name}"
        if fqn not in model.tables:
            continue
        for tree in parse_sql(sql):
            target, select = select_of(tree)
            if select is not None:
                model.add_definition(fqn, select, "view", model.tables[fqn]["updated_at"])


def render_dbt(g: dbtmeta.Graph, uid: str) -> str | None:
    """Model SQL with ref()/source() replaced by relation names, for manifests parsed without `dbt compile`.

    Returns None when the code uses other Jinja (macros, loops) that cannot be resolved without dbt.
    """
    code = g.raw_code(uid)
    if not code:
        return None
    by_name = {n["name"]: n["fqn"] for n in g.nodes.values() if n["type"] in ("model", "seed", "snapshot") and n["fqn"]}
    sources = {(n["id"].split(".")[-2], n["name"]): n["fqn"] for n in g.nodes.values() if n["type"] == "source" and n["fqn"]}

    def ref(m: re.Match) -> str:
        name = m.group(1)
        return by_name.get(name, f"__missing_{name}")

    def source(m: re.Match) -> str:
        return sources.get((m.group(1), m.group(2)), "__missing_source")

    code = re.sub(r"\{\{\s*config\([^)]*\)\s*\}\}", "", code)
    code = re.sub(r"\{\{\s*ref\(\s*['\"]([^'\"]+)['\"]\s*\)\s*\}\}", ref, code)
    code = re.sub(r"\{\{\s*source\(\s*['\"]([^'\"]+)['\"]\s*,\s*['\"]([^'\"]+)['\"]\s*\)\s*\}\}", source, code)
    return None if "{{" in code or "{%" in code or "__missing" in code else code


def _load_dbt(model: Model) -> None:
    g, _ = load_synced(False)
    if not g:
        return
    status = {n["id"]: n for n in nodes_with_status(g)}
    for uid, node in g.nodes.items():
        fqn = node["fqn"]
        if fqn in model.tables:
            model.tables[fqn]["dbt"] = {"resource_type": node["type"], "materialized": node["materialized"], "id": uid}
            if node["description"] and not model.tables[fqn]["description"]:
                model.tables[fqn]["description"] = node["description"]
    for uid, node in g.nodes.items():
        fqn = node["fqn"]
        if node["type"] not in ("model", "snapshot") or fqn not in model.tables:
            continue
        ts = _ms(status[uid].get("last_run"))
        for e in g.edges:
            if e["target"] != uid:
                continue
            src = g.nodes[e["source"]]
            if src["fqn"] in model.tables and src["type"] != "test":
                model.add_edge(f"table:{src['fqn']}", f"table:{fqn}", "dbt", ts)
        code = g.compiled_code(uid) or render_dbt(g, uid)
        if code:
            for tree in parse_sql(code):
                if not isinstance(tree, exp.Comment):
                    model.add_definition(fqn, tree, "dbt", ts)


def _load_history(model: Model) -> None:
    seen = 0
    offset = 0
    while seen < HISTORY_SCAN:
        items, _ = history.search(text=None, status="FINISHED", engine=DEFAULT_ENGINE, source=None, user=None, statement_id=None,
                                  min_duration_ms=None, max_duration_ms=None, since=None, limit=500, offset=offset)
        if not items:
            break
        seen += len(items)
        offset += len(items)
        for h in items:
            if not re.search(r"\b(create|insert)\b", h["statement"], re.I):
                continue
            for tree in parse_sql(h["statement"]):
                target, select = select_of(tree)
                if target is None or select is None:
                    continue
                fqn = model.resolve(target)
                if fqn:
                    model.add_definition(fqn, select, "query", _ms(h["started_at"]))


def _scope_tables(model: Model, select: exp.Select) -> set[str]:
    """Known tables joined in one SELECT scope: its FROM table and every JOIN (a comma join included)."""
    refs = [select.args.get("from_"), *(select.args.get("joins") or [])]
    return {fqn for r in refs if r is not None and isinstance(r.this, exp.Table) and (fqn := model.resolve(r.this))}


def load_usage(model: Model) -> None:
    """Who reads and writes which table, and which tables are joined, from the finished statements of the SQL history.

    Kept out of `get_model`: it parses every statement, which the lineage page's short-lived cache should not pay for. The knowledge graph build calls it."""
    seen = offset = 0
    model.usage.clear()
    model.joins.clear()
    while seen < HISTORY_SCAN:
        items, _ = history.search(text=None, status="FINISHED", engine=DEFAULT_ENGINE, source=None, user=None, statement_id=None,
                                  min_duration_ms=None, max_duration_ms=None, since=None, limit=500, offset=offset)
        if not items:
            break
        seen += len(items)
        offset += len(items)
        for h in items:
            if len(h["statement"]) > MAX_STATEMENT_CHARS:
                continue
            user, ts = h["user"] or "unknown", _ms(h["started_at"]) or 0
            reads: set[str] = set()
            writes: set[str] = set()
            pairs: set[tuple[str, str]] = set()
            for tree in parse_sql(h["statement"]):
                target, select = select_of(tree)
                if target is None and isinstance(tree, (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create, exp.Alter, exp.Drop)):
                    this = tree.this.this if isinstance(tree.this, exp.Schema) else tree.this
                    target = this if isinstance(this, exp.Table) else None
                if target is not None and (written := model.resolve(target)):
                    writes.add(written)
                reads |= model.sources_of(select if select is not None else tree)
                for scope in tree.find_all(exp.Select):
                    joined = sorted(_scope_tables(model, scope))
                    pairs |= {(a, b) for i, a in enumerate(joined) for b in joined[i + 1:]}
            reads -= writes
            for kind, tables in (("reads", reads), ("writes", writes)):
                for fqn in tables:
                    u = model.usage.setdefault((user, fqn, kind), {"count": 0, "last": 0})
                    u["count"] += 1
                    u["last"] = max(u["last"], ts)
            for pair in pairs:
                model.joins[pair] = model.joins.get(pair, 0) + 1


def reader_assets() -> Iterator[dict[str, Any]]:
    """Every notebook, saved query, dashboard and Vyx space: {"entity", "texts" (the SQL it runs), "tables" (tables it names outside SQL),
    "text" (everything it contains, for text matching), "datasets" (dashboards: [{"id", "name", "sql"}])}. Shared with the knowledge graph build."""
    for n in workspace.resources("modified", 100_000):
        node = workspace.get_node(n["id"])
        content = node.get("content") or {}
        if n["kind"] == "notebook":
            texts: list[str] = []
            sources: list[str] = []
            for c in content.get("cells") or []:
                if not isinstance(c, dict):
                    continue
                src = c.get("source", "")
                sources.append(src)
                if c.get("language") == "sql" or looks_like_sql(src):
                    texts.append(src)
                texts += py_sql_strings(src)
            asset_id, kind, href, text = f"notebook:{n['id']}", "notebook", f"/workspace/notebook/{n['id']}", "\n".join(sources)
        else:
            texts = [content.get("sql", "")]
            asset_id, kind, href, text = f"query:{n['id']}", "query", f"/sql?saved={n['id']}", content.get("sql", "")
        yield {"entity": {"id": asset_id, "kind": kind, "name": n["name"], "owner": n["owner"], "href": href, "updated_at": _ms(n["updated_at"]), "path": n["path"]},
               "texts": texts, "tables": [], "text": text, "datasets": []}
    for d in dashboards.list_dashboards():
        datasets = [{"id": ds.get("id"), "name": ds.get("name", ""), "sql": ds.get("sql", "")} for ds in dashboards.get(d["id"])["draft"].get("datasets", [])]
        yield {"entity": {"id": f"dashboard:{d['id']}", "kind": "dashboard", "name": d["name"], "owner": d["owner"], "href": f"/dashboards/{d['id']}",
                          "updated_at": _ms(d["updated_at"]), "path": f"Dashboards/{d['name']}"},
               "texts": [ds["sql"] for ds in datasets], "tables": [], "text": "", "datasets": datasets}
    for s in vyx.list_spaces():
        yield {"entity": {"id": f"vyx:{s['id']}", "kind": "vyx", "name": s["name"], "owner": s["owner"], "href": f"/vyx/{s['id']}",
                          "updated_at": _ms(s["updated_at"]), "path": f"Vyx spaces/{s['name']}"},
               "texts": [], "tables": [".".join(t) if isinstance(t, list) else str(t) for t in s["tables"]], "text": "", "datasets": []}


def _load_readers(model: Model) -> None:
    for a in reader_assets():
        model.add_reader(a["entity"], a["texts"], a["tables"])


class Unavailable(RuntimeError):
    """A model could not be built, and there is no earlier one to serve."""


def _now() -> int:
    return int(time.time() * 1000)


def _build() -> Model:
    """Built as the workspace owner whoever asks, so the shared model never depends on one person's policies; each reader sees it through their own `Gate`."""
    workers.require_primary("the lineage graph build (it reads the warehouse)")
    model = Model()
    with governance.as_workspace_owner():
        _load_tables(model)
        for step in (_load_views, _load_dbt, _load_history, _load_readers):
            try:
                step(model)
            except Exception as e:  # a broken source (for example a stale dbt manifest) must not hide the rest
                model.errors.append(f"{step.__name__[6:]}: {e}")
    return model


def _rebuild() -> Model:
    """Build a model and publish it, or record why that failed and raise Unavailable. The caller holds `_lock`."""
    try:
        model = _build()
    except Exception as e:  # the build reads the engine, the stores and the dbt manifest; any of them can fail
        log.exception("lineage model build failed")
        reason = f"{type(e).__name__}: {e}"[:300]
        _cache.update(failed_at=_now(), error=reason)
        raise Unavailable(f"Lineage could not be built ({reason})") from e
    _cache.update(at=_now(), model=model, failed_at=0, error=None)
    return model


def _refresh_in_background() -> None:
    try:
        with _lock:
            if _now() - _cache["at"] >= CACHE_MS:  # not when a forced build finished while this one waited for the lock
                _rebuild()
    except Unavailable:
        pass  # recorded by _rebuild; the model in use stays, and `explore` reports the failure
    finally:
        _cache["refreshing"] = False


def refresh_error() -> str | None:
    """Why the model in use is out of date (the last rebuild failed), or None."""
    return _cache["error"]


def owner_gate() -> Gate:
    """The visibility of the workspace owner, for results that are stored for everyone instead of returned to one person."""
    return Gate(settings_store.owner())


def get_model(force: bool = False) -> Model:
    """The lineage model. A model older than CACHE_MS is served as it is while a fresh one is built in the background, so the page never waits for a
    rebuild. A failed rebuild keeps the old model in use, is retried at most once per RETRY_MS and shows in `refresh_error`. The first call and `force`
    build synchronously and raise Unavailable when the build fails; concurrent first calls share one build, and after a failure they get its error
    for RETRY_MS instead of each repeating the build."""
    cached = _cache["model"]
    if not force and cached is not None:
        now = _now()
        if now - _cache["at"] >= CACHE_MS and now - _cache["failed_at"] >= RETRY_MS:
            with _flag:
                start = not _cache["refreshing"]
                _cache["refreshing"] = True
            if start:
                threading.Thread(target=_refresh_in_background, daemon=True, name="lineage-refresh").start()
        return cached
    with _lock:
        now = _now()
        if not force:
            if _cache["model"] is not None and now - _cache["at"] < CACHE_MS:
                return _cache["model"]
            if _cache["model"] is None and now - _cache["failed_at"] < RETRY_MS:
                raise Unavailable(f"Lineage could not be built ({_cache['error']})")
        return _rebuild()


# ---------------------------------------------------------------- queries

def _shown(model: Model, node_id: str, gate: Gate) -> bool:
    """Whether `gate`'s person may see the node: tables and views follow their grants (the resolver), readers (dashboards, Vyx spaces) their access lists."""
    if node_id.startswith("table:"):
        return gate.sees_table(node_id[6:])
    e = model.entities.get(node_id)
    return e is not None and gate.sees_asset(node_id)


def _node_view(model: Model, node_id: str, gate: Gate) -> dict[str, Any] | None:
    if not _shown(model, node_id, gate):
        return None
    if node_id.startswith("table:"):
        t = model.tables.get(node_id[6:])
        if not t:
            return None
        masked = gate.hidden_columns(t["fqn"])  # names of columns a data mask hides from this person stay out, as in the knowledge graph
        return {"id": node_id, "kind": t["kind"], "name": t["name"], "fqn": t["fqn"], "schema": f"{t['catalog']}.{t['schema']}", "owner": t["owner"],
                "columns": [c for c in t["columns"] if c["name"].lower() not in masked], "updated_at": t["updated_at"], "description": t["description"],
                "dbt": t["dbt"], "href": f"/catalog?obj={t['catalog']}/{t['schema']}/{t['name']}"}
    e = model.entities[node_id]
    return {"id": node_id, "kind": e["kind"], "name": e["name"], "fqn": e["path"], "schema": None, "owner": e["owner"], "columns": [],
            "updated_at": e["updated_at"], "description": "", "dbt": None, "href": e["href"]}


def resolve_focus(model: Model, ref: str) -> str | None:
    """Accept `table:<fqn>`, a bare `<fqn>`, a dbt unique id, or an entity id."""
    if ref in model.entities or (ref.startswith("table:") and ref[6:] in model.tables):
        return ref
    if ref in model.tables:
        return f"table:{ref}"
    if ref.startswith(("model.", "seed.", "source.", "snapshot.")):
        g, _ = load_synced(False)
        node = g.nodes.get(ref) if g else None
        if node and node["fqn"] in model.tables:
            return f"table:{node['fqn']}"
    return None


def search(q: str, limit: int, gate: Gate) -> list[dict[str, Any]]:
    model = get_model()
    needle = q.strip().lower()
    out = []
    for node_id in [*(f"table:{f}" for f in model.tables), *model.entities]:
        v = _node_view(model, node_id, gate)
        if not v:
            continue
        hay = f"{v['name']} {v['fqn'] or ''}".lower()
        if needle and needle not in hay:
            continue
        connected = any(_shown(model, other, gate) for other in model.up.get(node_id, set()) | model.down.get(node_id, set()))
        out.append({"id": node_id, "kind": v["kind"], "name": v["name"], "fqn": v["fqn"], "owner": v["owner"], "connected": connected})
    out.sort(key=lambda r: (not r["connected"], r["name"].lower() != needle, r["name"].lower()))
    return out[:limit]


def explore(focus: str, direction: str, depth: int, since_ms: int | None, gate: Gate) -> dict[str, Any]:
    """The graph around `focus` as `gate`'s person may see it. A node they may not see is treated as absent: not listed, not walked through, and a
    hidden focus is as unknown (KeyError) as one that does not exist."""
    model = get_model()
    node_id = resolve_focus(model, focus)
    if node_id is None or not _shown(model, node_id, gate):
        raise KeyError(focus)

    def keep(edge: dict[str, Any]) -> bool:
        return since_ms is None or edge["last_activity"] is None or edge["last_activity"] >= since_ms

    distance: dict[str, int] = {node_id: 0}
    for sign, adj, enabled in ((-1, model.up, direction in ("both", "up")), (1, model.down, direction in ("both", "down"))):
        if not enabled:
            continue
        frontier = [node_id]
        for d in range(1, depth + 1):
            nxt = []
            for cur in frontier:
                for other in sorted(adj.get(cur, ())):
                    edge = model.edges[(other, cur)] if sign < 0 else model.edges[(cur, other)]
                    if not keep(edge) or other in distance or not _shown(model, other, gate):
                        continue
                    distance[other] = sign * d
                    nxt.append(other)
                    if len(distance) >= MAX_NODES:
                        break
                if len(distance) >= MAX_NODES:
                    break
            frontier = nxt
            if len(distance) >= MAX_NODES:
                break
    nodes = []
    for nid, dist in distance.items():
        v = _node_view(model, nid, gate)
        if v:
            nodes.append({**v, "distance": dist, "direction": "focus" if dist == 0 else ("upstream" if dist < 0 else "downstream")})
    ids = {n["id"] for n in nodes}
    edges = [{"id": f"{s}->{t}", "source": s, "target": t, "kinds": sorted(e["kinds"]), "last_activity": e["last_activity"]}
             for (s, t), e in model.edges.items() if s in ids and t in ids and keep(e)]
    col_edges = [{"source": f"table:{s}", "source_column": sc, "target": f"table:{t}", "target_column": tc}
                 for (s, t), pairs in model.col_edges.items() if f"table:{s}" in ids and f"table:{t}" in ids
                 and (f"table:{s}", f"table:{t}") in model.edges and keep(model.edges[(f"table:{s}", f"table:{t}")])
                 for sc, tc in sorted(pairs) if sc.lower() not in gate.hidden_columns(s) and tc.lower() not in gate.hidden_columns(t)]
    errors = list(model.errors)
    if failure := refresh_error():
        errors.append(f"refresh failed, this graph may be out of date ({failure})")
    return {"focus": node_id, "generated_at": model.generated_at, "nodes": nodes, "edges": edges, "column_edges": col_edges, "errors": errors}
