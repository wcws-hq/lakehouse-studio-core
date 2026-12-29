# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Exports a Visual Data Prep flow as a dbt model under backend/dbt_project/models/prep/.

Each model gets two files: `<name>.sql` (the CTE chain, with `ref()` / `source()` in place of table names) and
`<name>.yml` (a schema stub, plus a `sources:` block for tables dbt does not know yet). Everything one model needs lives in
those two files, so deleting them removes the model cleanly. After writing, the project is parsed with dbt; if it no
longer parses, the previous files are put back and dbt's message is returned.
"""
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
from sqlglot import exp

from app import dbtmeta
from app.env import dbt_profile, runtime
from app.governance.rewrite import DataPolicyDenied
from app.ingest import prep_graph as pg
from app.ingest import sink
from app.ingest.errors import IngestError
from app.ingest.models import IDENT

MODELS_DIR = dbtmeta.DBT_DIR / "models" / "prep"
MARKER = "-- prep-flow-id:"
PRODUCERS = {"model", "seed", "snapshot"}


def _relation_index(g: dbtmeta.Graph, own_file: str) -> dict[tuple[str, str], str]:
    """(schema, relation name) of every dbt node that has a relation, mapped to its unique id. Sources declared in `own_file` (the stub of the model being exported)
    are left out: exporting rewrites that file, so they must be declared again rather than referenced."""
    out: dict[tuple[str, str], str] = {}
    for fqn, uid in g.by_fqn.items():
        parts = fqn.split(".")
        if len(parts) >= 2 and g.nodes[uid]["path"] != own_file:
            out[(parts[-2], parts[-1])] = uid
    return out


def _existing_owner(sql_path: Path) -> str | None:
    """Flow id recorded in a previously exported file, or None when the file was not exported by Visual Data Prep."""
    if not sql_path.is_file():
        return ""
    first = sql_path.read_text().splitlines()[:1]
    if first and first[0].startswith(MARKER):
        return first[0][len(MARKER):].strip()
    return None


def export(flow_id: int | None, flow_name: str, graph: dict[str, Any], engine_name: str, output_id: str) -> dict[str, Any]:
    nodes, edges = pg.normalize_graph(graph)
    out = nodes.get(output_id)
    if out is None or out["type"] != "output":
        raise IngestError("Choose an Output node to export")
    cfg = out.get("config") or {}
    model = str(cfg.get("table") or "").strip()
    if not IDENT.fullmatch(model):
        raise IngestError("Set a valid table name on the Output node. It becomes the dbt model name.")
    materialized = cfg.get("materialization", "table")
    if materialized not in ("table", "view"):
        raise IngestError("The Output node must create a table or a view to export as a dbt model")

    compiled = pg.compile_graph(graph, engine_name, output_id)
    if compiled.errors:
        nid, msg = next(iter(compiled.errors.items()))
        refused = pg.refusal(compiled, nid)
        if refused:
            raise DataPolicyDenied(refused)
        raise IngestError(f"'{compiled.labels[nid]}' has an error, fix it before exporting: {msg}")
    env = runtime.current()
    # dbt builds the model in its profile's schema of the warehouse, whatever the Output node says: the exporter must be allowed to create or replace that table
    sink.require_access("duckdb", dbt_profile.schema_name(env["dbt_schema_suffix"]) if env else dbt_profile.BASE_SCHEMA, {model: None}, "replace")

    try:
        dbt_graph = dbtmeta.load_graph()
    except dbtmeta.ManifestError as e:
        raise IngestError(f"The dbt project does not parse right now, so the export cannot resolve references: {e}") from e
    relations = _relation_index(dbt_graph, f"models/prep/{model}.yml")

    sql_path, yml_path = MODELS_DIR / f"{model}.sql", MODELS_DIR / f"{model}.yml"
    owner = _existing_owner(sql_path)
    if owner is None:
        raise IngestError(f"{sql_path.relative_to(dbtmeta.DBT_DIR.parent)} already exists and was not exported from Visual Data Prep. Rename the output table.")
    if owner and flow_id is not None and owner != str(flow_id):
        raise IngestError(f"A dbt model named '{model}' was already exported from another flow. Rename the output table.")
    for other in dbtmeta.DBT_DIR.glob("**/*.sql"):
        if other.stem == model and other != sql_path and "target" not in other.parts and "dbt_packages" not in other.parts:
            raise IngestError(f"dbt already has a file named {other.name} ({other.relative_to(dbtmeta.DBT_DIR.parent)}). Model names must be unique.")
    for node in dbt_graph.nodes.values():
        if node["name"] == model and node["type"] in PRODUCERS | {"source"} and node["path"] != f"models/prep/{model}.sql":
            raise IngestError(f"dbt already has a {node['type']} named '{model}'. Rename the output table.")

    overrides: dict[str, exp.Expression] = {}
    jinja: dict[str, str] = {}
    undeclared: dict[str, list[str]] = {}
    for i, (nid, node) in enumerate((n, nodes[n]) for n in pg.cone(nodes, edges, output_id) if nodes[n]["type"] == "source"):
        scfg = node.get("config") or {}
        schema, table = scfg["schema"], scfg["table"]
        if str(table).lower() == model.lower():
            raise IngestError(f"Source {schema}.{table} has the same name as this model, and dbt would build the model over it. Rename the output table.")
        uid = relations.get((schema, table))
        placeholder = f"__prep_ref_{i}__"
        if uid is not None:
            dn = dbt_graph.nodes[uid]
            if dn["path"] == f"models/prep/{model}.sql":
                raise IngestError(f"Source {schema}.{table} is the table this model builds. A model cannot read itself.")
            if dn["type"] in PRODUCERS:
                jinja[placeholder] = "{{ ref('%s') }}" % dn["name"]
            else:
                jinja[placeholder] = "{{ source('%s', '%s') }}" % (dbt_graph.raw_nodes[uid]["source_name"], dn["name"])
        else:
            src_name = f"src_{model}_{schema}"
            undeclared.setdefault(schema, [])
            if table not in undeclared[schema]:
                undeclared[schema].append(table)
            jinja[placeholder] = "{{ source('%s', '%s') }}" % (src_name, table)
        overrides[nid] = exp.Table(this=exp.to_identifier(placeholder, quoted=False))

    body = pg.render(compiled, output_id, engine_name, overrides=overrides)
    if any(mark in body for mark in ("{{", "{%", "{#")):
        raise IngestError("A step contains '{{', '{%' or '{#', which dbt would run as a template. Remove them from the expressions to export this flow.")
    for ph, text in jinja.items():
        body = body.replace(ph, text)
    flow_name = " ".join(flow_name.split())[:80].replace("{", "(").replace("}", ")")  # one line, no template markers: it goes into a comment and the yml
    when = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    header = (f"{MARKER} {flow_id if flow_id is not None else 'none'}\n"
              f"-- Generated by Visual Data Prep from flow '{flow_name}' on {when}. Exporting again overwrites this file.\n")
    sql_text = f"{header}{{{{ config(materialized='{materialized}') }}}}\n\n{body}\n"

    columns = [c for c in compiled.frames[output_id].cols]
    doc: dict[str, Any] = {"version": 2}
    if undeclared:
        doc["sources"] = [{"name": f"src_{model}_{schema}", "schema": schema,
                           "description": "Tables read by the Visual Data Prep model that dbt did not declare yet.",
                           "tables": [{"name": t} for t in tables]} for schema, tables in undeclared.items()]
    doc["models"] = [{"name": model, "description": f"Built by the Visual Data Prep flow '{flow_name}'.",
                      "columns": [{"name": c.name, "description": ""} for c in columns]}]
    yml_text = yaml.safe_dump(doc, sort_keys=False, default_flow_style=False, allow_unicode=True)

    previous = {p: (p.read_text() if p.is_file() else None) for p in (sql_path, yml_path)}
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    sql_path.write_text(sql_text)
    yml_path.write_text(yml_text)
    try:
        dbtmeta.load_graph(force=True)
    except dbtmeta.ManifestError as e:
        for p, text in previous.items():
            if text is None:
                p.unlink(missing_ok=True)
            else:
                p.write_text(text)
        raise IngestError(f"dbt could not parse the exported model, so nothing was changed: {e}") from e

    rel = lambda p: str(p.relative_to(dbtmeta.DBT_DIR.parent))  # noqa: E731
    return {"model": model, "materialized": materialized, "files": [rel(sql_path), rel(yml_path)], "sql": sql_text,
            "declared_sources": [f"{s}.{t}" for s, ts in undeclared.items() for t in ts],
            "command": f"uv run dbt run --select {model} --project-dir {dbtmeta.DBT_DIR} --profiles-dir {dbt_profile.profiles_dir()}",
            "schema_note": (None if cfg.get("schema") in (None, "") else
                            f"dbt builds this model in the schema set by your dbt profile for the target, not in '{cfg.get('schema')}'.")}
