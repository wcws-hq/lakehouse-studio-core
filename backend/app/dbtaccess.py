# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Table access for a dbt command, decided before dbt starts.

dbt opens warehouse.duckdb itself, so nothing it builds passes the SQL guard. This module asks dbt which relations the command would build or read
(`dbt ls` with the same selection, vars, project and profile) and checks them for the person the run acts as with `governance.write_access`:

    seed, model, snapshot being built   CREATE TABLE on its schema (CREATE SCHEMA on the catalog for a new schema), MODIFY on a table that exists
                                        and is replaced or appended to, MANAGE when an incremental model may alter the columns of its table
    test that stores failures           the same as a table it builds
    a source, ref, or table named in a model's SQL that the run reads but does not build
                                        SELECT, and no row filter or column mask (dbt reads the table itself, so no policy could be applied)

Administrators, data stewards and a workspace with no table grant or deny rule are not limited and cost nothing here. For a limited person the command is
refused (403, naming the privilege and the relation) when the selection cannot be resolved to relations, or when it runs SQL this check cannot read:
pre/post hooks, on-run hooks, Python models, materializations other than table, view and incremental, and a project that brings its own profile.
SQL that a macro builds at run time is not visible to this check; the project is code its author controls.
"""
import json
import re
import shlex
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

import sqlglot
import yaml
from sqlglot import exp

from fastapi import HTTPException

from app import dbtmeta, secrets_manager
from app.engines import EngineError, get_engine
from app.engines.duckdb_engine import duckdb_lock
from app.env import dbt_profile
from app.governance import write_access
from app.governance.rewrite import DataPolicyDenied

_KEYS = ("unique_id", "resource_type", "database", "schema", "alias", "identifier", "name", "language", "config", "depends_on", "raw_code")
_BUILT = {"run": {"model"}, "seed": {"seed"}, "snapshot": {"snapshot"}, "build": {"model", "seed", "snapshot"}}
_TESTED = {"test", "build"}  # commands that run tests, which read what they test and may store failures in a table
_READS_SOURCES = {"source freshness"}
_MATERIALIZATIONS = {"table", "view", "incremental", "ephemeral"}
_ALTERING = {"append_new_columns", "sync_all_columns"}  # an incremental model with these may ALTER its table
_LS_TIMEOUT = 180
_BUSY_SECONDS = 10  # how long a request waits for a running dbt command before answering that the warehouse is busy
_JINJA_REF = re.compile(r"\{\{\s*(?:ref|source|this)\b.*?\}\}", re.S)
_JINJA_CONFIG = re.compile(r"\{\{\s*config\s*\(.*?\)\s*\}\}", re.S)
_JINJA_BLOCK = re.compile(r"\{%.*?%\}|\{#.*?#\}", re.S)
_JINJA_EXPR = re.compile(r"\{\{.*?\}\}", re.S)


def _admin_only(why: str) -> DataPolicyDenied:
    return DataPolicyDenied(f"Blocked by table access: this dbt command {why}, so it cannot be checked against table access and only administrators and data stewards "
                            "(catalog.admin) may run it")


def authorize(spec: Any, principal: dict[str, Any], cancel: Callable[[], bool] | None = None) -> None:
    """Raises `DataPolicyDenied` unless `principal` may run the dbt command `spec` (a `routers.dbt.DbtSpec`). Nothing has started when it raises.
    Deciding what exists needs the warehouse: a request waits a few seconds for it and then answers 409, a job passes `cancel` and queues behind a running dbt
    command like its SQL tasks do (`LockCancelled` when cancel fires)."""
    if spec.command == "parse" or not write_access.is_limited(principal):
        return
    if spec.profiles_dir != dbt_profile.profiles_dir():
        raise _admin_only("uses a profile that comes with its project, which can point at any database")
    if _declares_hooks(spec.project_dir):
        raise _admin_only("runs on-run-start or on-run-end hooks")
    if spec.command == "docs generate" or spec.command == "compile":
        return
    everything = _listing(spec, principal, selected=False)
    chosen = _listing(spec, principal, selected=True)
    if everything is None or chosen is None:
        raise _admin_only("has a selection that dbt could not resolve to relations")
    nodes = {n["unique_id"]: n for n in everything}
    selected = [nodes.get(n["unique_id"], n) for n in chosen]
    built = _built(spec, selected)
    for n in built:
        if _hooks(n):
            raise _admin_only(f"runs hooks on {n['unique_id']}")
    _check_builds(spec, built, principal, cancel)
    _check_reads(spec, selected, built, nodes, principal)


def _declares_hooks(project_dir: Path) -> bool:
    files = [project_dir / "dbt_project.yml", *project_dir.glob("dbt_packages/*/dbt_project.yml")]
    for f in files:
        try:
            cfg = yaml.safe_load(f.read_text()) or {}
        except (OSError, yaml.YAMLError):
            return True  # a project file that cannot be read is not known to be free of hooks
        if cfg.get("on-run-start") or cfg.get("on-run-end"):
            return True
    return False


def _hooks(node: dict[str, Any]) -> bool:
    cfg = node.get("config") or {}
    return bool(cfg.get("pre-hook") or cfg.get("post-hook") or cfg.get("pre_hook") or cfg.get("post_hook"))


def _listing(spec: Any, principal: dict[str, Any], *, selected: bool) -> list[dict[str, Any]] | None:
    """The nodes `dbt ls` prints for the command's vars (those the command's --select and --exclude choose when `selected`), or None when dbt cannot list them."""
    vars_text = spec.vars.strip() if spec.vars and spec.vars.strip() else None
    if vars_text and secrets_manager.contains(vars_text):
        vars_text = json.dumps(secrets_manager.resolve(yaml.safe_load(vars_text) or {}, principal, "dbt access check", secrets_manager.Redactor()))
    with tempfile.TemporaryDirectory(prefix="dbt-ls-") as target:  # the shared target folder holds the manifest the explorer reads; a listing with other vars must not rewrite it
        argv = [str(dbtmeta.DBT_BIN), "--no-use-colors", "--log-format", "text", "--no-version-check", "ls", "--output", "json", "--output-keys", *_KEYS,
                "--target-path", target]
        if selected:
            if spec.select:
                argv += ["--select", *shlex.split(spec.select)]
            if spec.exclude:
                argv += ["--exclude", *shlex.split(spec.exclude)]
        if vars_text:
            argv += ["--vars", vars_text]
        argv += ["--project-dir", str(spec.project_dir), "--profiles-dir", str(spec.profiles_dir)]
        try:
            proc = subprocess.run(argv, cwd=dbtmeta.ROOT, env=dbtmeta.dbt_env(), capture_output=True, text=True, timeout=_LS_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired):
            return None
    if proc.returncode != 0:
        return None
    out = []
    for line in proc.stdout.splitlines():
        if line.startswith("{"):
            try:
                out.append(json.loads(line))
            except ValueError:
                return None
    return out


def _relation(n: dict[str, Any]) -> tuple[str, str, str] | None:
    name = (n.get("identifier") or n.get("name")) if n.get("resource_type") == "source" else (n.get("alias") or n.get("name"))
    if not (n.get("database") and n.get("schema") and name):
        return None
    return str(n["database"]).lower(), str(n["schema"]).lower(), str(name).lower()


def _built(spec: Any, selected: list[dict[str, Any]]) -> list[dict[str, Any]]:
    kinds = set(_BUILT.get(spec.command, ()))
    out = []
    for n in selected:
        kind, cfg = n.get("resource_type"), n.get("config") or {}
        if kind in kinds:
            if kind == "model" and n.get("language") == "python":
                raise _admin_only(f"runs the Python model {n['unique_id']}")
            if kind == "model" and (cfg.get("materialized") or "table") not in _MATERIALIZATIONS:
                raise _admin_only(f"builds {n['unique_id']} with the {cfg.get('materialized')} materialization")
            if kind == "model" and (cfg.get("materialized") or "table") == "ephemeral":
                continue
            out.append(n)
        elif kind == "test" and spec.command in _TESTED and cfg.get("store_failures"):
            out.append(n)
    return out


def existing_schemas() -> set[tuple[str, str]]:
    """(catalog, schema) of every schema the warehouse has now, lower-cased. Whether one exists does not depend on who asks, so this reads the raw engine."""
    rows = get_engine("duckdb").inner.execute("select catalog_name, schema_name from information_schema.schemata", 100000).rows
    return {(str(r[0]).lower(), str(r[1]).lower()) for r in rows}


def _existing_tables() -> set[tuple[str, str, str]]:
    rows = get_engine("duckdb").inner.execute("select table_catalog, table_schema, table_name from information_schema.tables", 1000000).rows
    return {(str(r[0]).lower(), str(r[1]).lower(), str(r[2]).lower()) for r in rows}


def _check_builds(spec: Any, built: list[dict[str, Any]], principal: dict[str, Any], cancel: Callable[[], bool] | None) -> None:
    if not built:
        return
    try:
        with duckdb_lock(timeout=None if cancel else _BUSY_SECONDS, what="a dbt access check", cancel=cancel):
            schemas, tables = existing_schemas(), _existing_tables()
    except EngineError as e:
        raise HTTPException(status_code=409, detail=f"The dbt run could not be checked against table access: {e}") from e
    for n in built:
        rel = _relation(n)
        if rel is None:
            raise _admin_only(f"has a node ({n['unique_id']}) with no database, schema or name")
        catalog, schema, table = rel
        cfg = n.get("config") or {}
        kind, materialized = n["resource_type"], cfg.get("materialized") or "table"
        exists = rel in tables
        incremental = kind == "model" and materialized == "incremental"
        replaces = exists and (spec.full_refresh and (incremental or kind == "seed") or kind == "test" or (kind == "model" and materialized in ("table", "view")))
        try:
            if exists and not replaces:
                write_access.modify_table(catalog, schema, table, principal=principal)
                if incremental and cfg.get("on_schema_change") in _ALTERING:
                    write_access.manage_table(catalog, schema, table, principal=principal)
            else:
                write_access.create_table(catalog, schema, table, replace=replaces, schema_exists=(catalog, schema) in schemas, table_exists=exists, principal=principal)
        except DataPolicyDenied as e:
            raise DataPolicyDenied(f"{e} (needed to build {'.'.join(rel)} with dbt {spec.command})") from e


def _check_reads(spec: Any, selected: list[dict[str, Any]], built: list[dict[str, Any]], nodes: dict[str, dict[str, Any]], principal: dict[str, Any]) -> None:
    built_ids = {n["unique_id"] for n in built}
    reads: dict[tuple[str, str, str], str] = {}
    if spec.command in _READS_SOURCES:
        for n in selected:
            if n.get("resource_type") == "source" and _relation(n):
                reads[_relation(n)] = n["unique_id"]  # type: ignore[index]
    readers = [n for n in selected if n["unique_id"] in built_ids or (n.get("resource_type") == "test" and spec.command in _TESTED)]
    seen: set[str] = set()
    pending = [dep for n in readers for dep in (n.get("depends_on") or {}).get("nodes", [])]
    while pending:
        uid = pending.pop()
        if uid in seen:
            continue
        seen.add(uid)
        parent = nodes.get(uid)
        if parent is None:
            continue
        if (parent.get("config") or {}).get("materialized") == "ephemeral":
            pending.extend((parent.get("depends_on") or {}).get("nodes", []))  # its SQL is inlined into whatever reads it
        elif uid not in built_ids and parent.get("resource_type") in ("model", "seed", "snapshot", "source") and _relation(parent):
            reads[_relation(parent)] = uid  # type: ignore[index]
    for n in readers:
        if n.get("resource_type") in ("model", "snapshot") and n.get("raw_code"):
            for rel in _named_in_sql(n):
                reads[rel] = n["unique_id"]
    own = {_relation(n) for n in built}  # a source declared on a table this run builds is that table: the person made it, no SELECT is asked for it
    for (catalog, schema, table), why in sorted(reads.items()):
        if (catalog, schema, table) in own:
            continue
        try:
            write_access.read_table_exactly(catalog, schema, table, "dbt", principal=principal)
        except DataPolicyDenied as e:
            raise DataPolicyDenied(f"{e} (read by {why} in dbt {spec.command})") from e


def _named_in_sql(node: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Tables a model's SQL names outside ref() and source(), when it can be read as SQL with its Jinja removed. Only fully or schema qualified names count; a macro
    or an unparseable file yields nothing (see the module docstring)."""
    code = _JINJA_CONFIG.sub("", node["raw_code"])
    code = _JINJA_BLOCK.sub("", code)
    code = _JINJA_REF.sub("__dbt_ref__", code)
    code = _JINJA_EXPR.sub("__dbt_macro__", code)
    try:
        statements = sqlglot.parse(code, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return []
    out = []
    for stmt in statements:
        if stmt is None:
            continue
        ctes = {c.alias_or_name.lower() for c in stmt.find_all(exp.CTE)}
        for t in stmt.find_all(exp.Table):
            if not isinstance(t.this, exp.Identifier) or not t.db or t.name.startswith("__dbt_"):
                continue
            if not t.catalog and t.name.lower() in ctes:
                continue
            out.append(((t.catalog or str(node.get("database") or "")).lower(), t.db.lower(), t.name.lower()))
    return out
