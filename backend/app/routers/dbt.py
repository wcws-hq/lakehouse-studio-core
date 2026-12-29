# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""dbt project explorer, command runner with live logs, run history, docs and source freshness."""
import asyncio
import atexit
import json
import os
import shlex
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Literal

import yaml
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, PrivateAttr

from app import pagination as pg
from app.auth import rbac
from app.pagination_routes import bounded, paged
from app import dbtaccess, dbtmeta, dbtsync, dbtvalidate, diagnostics, notify, secrets_manager, sse
from app.docintel.sqlfuncs import callbacks as sql_callbacks
from app.docintel.sqlfuncs import secretgate
from app.engines import EngineError, get_engine
from app.engines.duckdb_engine import LockCancelled, WarehouseBusy, duckdb_lock
from app.env import dbt_profile, runtime as env_runtime
from app.governance import context as governance
from app.governance import lineage_capture
from app.governance.rewrite import DataPolicyDenied
from app.paths import display_path
from app.routers.settings import current_principal, require
from app.secrets_manager import Redactor
from app.stores import jobs as store

TARGET = dbtmeta.TARGET
DBT_DIR = dbtmeta.DBT_DIR
ROOT = dbtmeta.ROOT
DBT_BIN = dbtmeta.DBT_BIN

router = APIRouter(prefix="/api/dbt", tags=["dbt"])
PARSE_FAILED = "The dbt project does not parse, so its resources cannot be listed until this is fixed:"

Command = Literal["seed", "snapshot", "run", "test", "build", "compile", "source freshness", "docs generate", "parse"]
_SELECTABLE = {"seed", "snapshot", "run", "test", "build", "compile", "source freshness"}
_FULL_REFRESH = {"seed", "run", "build"}
_WRITES = {"seed", "snapshot", "run", "build"}  # commands that change the warehouse; refused in a read-only environment
_RESOURCE_TYPES = ("model", "seed", "snapshot", "source", "test", "macro")
_BUILDER = {"model": "run", "seed": "seed", "snapshot": "snapshot"}  # resources that build a table or view, and the dbt command that builds each


class DbtSpec(BaseModel):
    command: Command = "build"
    select: str | None = None
    exclude: str | None = None
    full_refresh: bool = False
    vars: str | None = Field(default=None, description="YAML or JSON mapping passed to --vars")
    threads: int | None = Field(default=None, ge=1, le=16)
    # Set by job tasks that run a dbt project checked out from a Git folder; never accepted from API clients.
    _project_dir: Path | None = PrivateAttr(default=None)

    def set_project_dir(self, project_dir: Path | None) -> None:
        self._project_dir = project_dir

    @property
    def project_dir(self) -> Path:
        return self._project_dir or DBT_DIR

    @property
    def profiles_dir(self) -> Path:
        """A project checked out from a Git folder that brings its own profiles.yml uses it; the workspace project and every other
        project use the environment's profile (and so its warehouse and target)."""
        if self._project_dir is not None and (self._project_dir / "profiles.yml").is_file():
            return self._project_dir
        return dbt_profile.profiles_dir()

    def validate_args(self) -> None:
        if self.vars and self.vars.strip():
            try:
                parsed = yaml.safe_load(self.vars)
            except yaml.YAMLError as e:
                raise ValueError(f"vars is not valid YAML or JSON: {e}") from e
            if not isinstance(parsed, dict):
                raise ValueError("vars must be a mapping such as {min_order_amount: 20}")
        for label, text in (("select", self.select), ("exclude", self.exclude)):
            if text:
                try:
                    tokens = shlex.split(text)
                except ValueError as e:
                    raise ValueError(f"{label} has unbalanced quotes") from e
                if any(t.startswith("-") for t in tokens):
                    raise ValueError(f"{label} entries cannot start with '-' (command line options are not accepted here)")
        if self.full_refresh and self.command not in _FULL_REFRESH:
            raise ValueError(f"--full-refresh does not apply to dbt {self.command}")
        if (self.select or self.exclude) and self.command not in _SELECTABLE:
            raise ValueError(f"dbt {self.command} does not take --select or --exclude")


def build_argv(spec: DbtSpec) -> list[str]:
    argv = [str(DBT_BIN), "--no-use-colors", "--log-format", "text", "--no-version-check", *spec.command.split()]
    if spec.select:
        argv += ["--select", *shlex.split(spec.select)]
    if spec.exclude:
        argv += ["--exclude", *shlex.split(spec.exclude)]
    if spec.full_refresh:
        argv.append("--full-refresh")
    if spec.vars and spec.vars.strip():
        argv += ["--vars", spec.vars.strip()]
    if spec.threads:
        argv += ["--threads", str(spec.threads)]
    return argv + ["--project-dir", str(spec.project_dir), "--profiles-dir", str(spec.profiles_dir)]


# ---------------------------------------------------------------- manifest

_manifest_cache: tuple[float, dict[str, Any]] | None = None
_catalog_cache: tuple[float, dict[str, Any]] | None = None


def manifest() -> dict[str, Any]:
    """Parsed manifest.json. Re-parses the project when files or the profile changed since it was written."""
    global _manifest_cache
    try:
        dbtmeta.ensure_manifest()
    except dbtmeta.ManifestError as e:
        # a project that does not parse is a state its author fixes, not a server fault: dbt's own message, without its log banner
        raise HTTPException(status_code=409, detail=f"{PARSE_FAILED}\n{dbtvalidate.issues_from(str(e), '')[0]['message']}") from e
    mtime = dbtmeta.MANIFEST.stat().st_mtime
    if _manifest_cache is None or _manifest_cache[0] != mtime:
        _manifest_cache = (mtime, dbtmeta.read_json(dbtmeta.MANIFEST))
    return _manifest_cache[1]


def catalog() -> dict[str, Any] | None:
    global _catalog_cache
    path = TARGET / "catalog.json"
    if not path.exists():
        return None
    mtime = path.stat().st_mtime
    if _catalog_cache is None or _catalog_cache[0] != mtime:
        _catalog_cache = (mtime, dbtmeta.read_json(path))
    return _catalog_cache[1]


def _node_name(uid: str, m: dict[str, Any]) -> str:
    if uid in m["nodes"]:
        return m["nodes"][uid]["name"]
    if uid in m["sources"]:
        s = m["sources"][uid]
        return f"{s['source_name']}.{s['name']}"
    return uid.split(".")[2] if uid.count(".") >= 2 else uid


def _kind(uid: str) -> str:
    return uid.split(".", 1)[0]


def _ref(uid: str, m: dict[str, Any]) -> dict[str, str]:
    return {"unique_id": uid, "name": _node_name(uid, m), "resource_type": _kind(uid)}


def _summary_row(uid: str, n: dict[str, Any], m: dict[str, Any], last: dict[str, Any] | None) -> dict[str, Any]:
    rtype = _kind(uid)
    row: dict[str, Any] = {
        "unique_id": uid, "name": n["name"] if rtype != "source" else f"{n['source_name']}.{n['name']}",
        "resource_type": rtype, "package": n["package_name"], "path": n.get("original_file_path"),
        "description": n.get("description") or "", "tags": n.get("tags", []), "last_result": last,
    }
    if rtype in _BUILDER:
        row["materialized"] = n["config"].get("materialized")
        row["relation_name"] = n.get("relation_name")
        row["column_count"] = len(n.get("columns", {}))
    if rtype == "source":
        row["relation_name"] = n.get("relation_name")
        row["column_count"] = len(n.get("columns", {}))
    if rtype == "test":
        meta = n.get("test_metadata")
        row["test_type"] = "generic" if meta else "singular"
        row["generic_name"] = meta["name"] if meta else None
        row["column_name"] = n.get("column_name")
        att = n.get("attached_node")
        row["attached_node"] = _ref(att, m) if att else None
        row["severity"] = n["config"].get("severity")
    return row


@router.get("/project")
def project():
    m = manifest()
    meta = m["metadata"]
    counts = {t: 0 for t in _RESOURCE_TYPES}
    for uid, n in m["nodes"].items():
        if n["package_name"] == meta["project_name"] and _kind(uid) in counts:
            counts[_kind(uid)] += 1
    counts["source"] = len(m["sources"])
    counts["macro"] = sum(1 for n in m["macros"].values() if n["package_name"] == meta["project_name"])
    cat = catalog()
    return {
        "name": meta["project_name"], "dbt_version": meta["dbt_version"], "adapter": meta.get("adapter_type"),
        "generated_at": meta["generated_at"], "counts": counts, "vars": _project_vars(),
        "catalog_generated_at": cat["metadata"]["generated_at"] if cat else None, "target": _target(),
    }


def _target() -> dict[str, Any]:
    """The active profile target: name, schema and warehouse path from profiles.yml, and where the project lives."""
    cfg = yaml.safe_load((DBT_DIR / "dbt_project.yml").read_text())
    prof = (yaml.safe_load((dbt_profile.profiles_dir() / "profiles.yml").read_text()) or {}).get(cfg.get("profile"), {})
    name = prof.get("target")
    out = (prof.get("outputs") or {}).get(name, {})
    return {"profile": cfg.get("profile"), "name": name, "type": out.get("type"), "schema": out.get("schema"), "path": out.get("path"),
            "project_dir": display_path(DBT_DIR)}


def _project_vars() -> dict[str, Any]:
    cfg = yaml.safe_load((DBT_DIR / "dbt_project.yml").read_text())
    return cfg.get("vars") or {}


def _reads_output() -> bool:
    """What a run wrote for a node (an error carries compiled SQL and row values) is read with the run's log: `code.execute`, like starting dbt."""
    return rbac.has_permission(governance.current_principal()["id"], "code.execute")


def _without_message(node: dict[str, Any] | None) -> dict[str, Any] | None:
    return node if node is None or _reads_output() else {**node, "message": None}


def _node_results() -> dict[str, dict[str, Any]]:
    """The latest result of each node, with its message for those who may read run output."""
    results = store.latest_node_results()
    return results if _reads_output() else {uid: {**n, "message": None} for uid, n in results.items()}


@router.get("/resources", **paged(None, ident=("unique_id",)))
def resources():
    m = manifest()
    pkg = m["metadata"]["project_name"]
    last = _node_results()
    out: list[dict[str, Any]] = []
    for uid, n in m["nodes"].items():
        if n["package_name"] == pkg and _kind(uid) in ("model", "seed", "snapshot", "test"):
            out.append(_summary_row(uid, n, m, last.get(uid)))
    for uid, n in m["sources"].items():
        out.append(_summary_row(uid, n, m, None))
    for uid, n in m["macros"].items():
        if n["package_name"] == pkg:
            out.append({"unique_id": uid, "name": n["name"], "resource_type": "macro", "package": n["package_name"],
                        "path": n.get("original_file_path"), "description": n.get("description") or "", "tags": [],
                        "last_result": None})
    return out


def _compiled_sql(n: dict[str, Any]) -> str | None:
    if n.get("compiled_code"):
        return n["compiled_code"]
    rel = Path(n["original_file_path"])
    nested = rel.suffix in (".yml", ".yaml") or n.get("resource_type") == "snapshot"  # one compiled file per resource inside a folder named after the source file
    path = TARGET / "compiled" / n["package_name"] / (rel / f"{n['name']}.sql" if nested else rel)
    return path.read_text() if path.exists() else None


@router.get("/resources/{unique_id}")
def resource(unique_id: str):
    m = manifest()
    uid = unique_id
    if uid in m["nodes"]:
        n = m["nodes"][uid]
    elif uid in m["sources"]:
        n = m["sources"][uid]
    elif uid in m["macros"]:
        n = m["macros"][uid]
    else:
        raise HTTPException(status_code=404, detail=f"unknown resource {uid}")
    rtype = _kind(uid)
    cat = catalog()
    cat_node = None
    if cat and rtype != "macro":
        cat_node = cat["nodes"].get(uid) or cat["sources"].get(uid)
    last = _node_results()

    if rtype == "macro":
        return {"unique_id": uid, "name": n["name"], "resource_type": rtype, "package": n["package_name"],
                "path": n["original_file_path"], "description": n.get("description") or "", "code": n["macro_sql"],
                "arguments": [a["name"] for a in n.get("arguments", [])], "depends_on_macros": n["depends_on"]["macros"],
                "history": []}

    attached_tests = []
    for child in m["child_map"].get(uid, []):
        if _kind(child) == "test":
            t = m["nodes"][child]
            attached_tests.append({"unique_id": child, "name": t["name"], "column_name": t.get("column_name"),
                                   "generic_name": (t.get("test_metadata") or {}).get("name"), "last_result": last.get(child)})
    cat_cols = {k.lower(): v for k, v in (cat_node or {}).get("columns", {}).items()}
    columns = []
    names = list(n.get("columns", {}))
    names += [c["name"] for c in cat_cols.values() if c["name"] not in names]
    for name in names:
        decl = n.get("columns", {}).get(name, {})
        columns.append({
            "name": name, "description": decl.get("description") or "",
            "data_type": (cat_cols.get(name.lower()) or {}).get("type") or decl.get("data_type"),
            "tests": [t for t in attached_tests if t["column_name"] == name],
        })
    code = n.get("raw_code")
    row: dict[str, Any] = _summary_row(uid, n, m, last.get(uid))
    row.update({
        "code": code, "compiled_code": _compiled_sql(n) if rtype in ("model", "snapshot", "test") else None,
        "columns": columns, "tests": [t for t in attached_tests if not t["column_name"]],
        "parents": [_ref(p, m) for p in m["parent_map"].get(uid, []) if _kind(p) in _GRAPH_KINDS],
        "children": [_ref(c, m) for c in m["child_map"].get(uid, []) if _kind(c) in _GRAPH_KINDS],
        "depends_on_macros": [x.split(".", 1)[1] for x in n.get("depends_on", {}).get("macros", []) if x.startswith("macro.") and x.split(".")[1] == n["package_name"]],
        "catalog": {"type": cat_node["metadata"]["type"], "schema": cat_node["metadata"]["schema"]} if cat_node else None,
        "history": [_without_message(n) for n in store.node_history(uid, 20)],
    })
    if rtype == "source":
        row["loaded_at_field"] = n.get("loaded_at_field")
        row["freshness"] = n.get("freshness")
        row["source_name"] = n["source_name"]
    if rtype == "test":
        row["parents"] = [_ref(p, m) for p in m["parent_map"].get(uid, []) if _kind(p) in _GRAPH_KINDS]
    return row


@router.get("/resources/{unique_id}/preview", **bounded("the preview reads at most 500 rows: limit is clamped with max(1, min(limit, 500))"))
def preview(unique_id: str, limit: int = 50):
    n = manifest()["nodes"].get(unique_id)
    if n is None or _kind(unique_id) not in _BUILDER:
        raise HTTPException(status_code=404, detail="only models, seeds and snapshots have data to preview")
    schema, table = (str(x).replace('"', '""') for x in (n["schema"], n.get("alias") or n["name"]))
    try:
        res = get_engine("duckdb").execute(f'select * from "{schema}"."{table}"', row_limit=max(1, min(limit, 500)))
    except DataPolicyDenied as e:
        raise HTTPException(status_code=403, detail=str(e)) from e
    except WarehouseBusy as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except EngineError as e:
        raise HTTPException(status_code=409, detail=f"{e} (run dbt {_BUILDER[_kind(unique_id)]} first?)") from e
    return {"columns": res.columns, "rows": res.rows, "truncated": res.truncated}


_GRAPH_KINDS = ("model", "seed", "snapshot", "source")


def _walk(start: str, links: dict[str, list[str]], limit: int) -> dict[str, int]:
    """Breadth-first distance from `start` along `links`, restricted to models, seeds, snapshots and sources."""
    seen: dict[str, int] = {}
    frontier = [start]
    for dist in range(1, limit + 1):
        nxt: list[str] = []
        for uid in frontier:
            for other in links.get(uid, []):
                if _kind(other) in _GRAPH_KINDS and other not in seen and other != start:
                    seen[other] = dist
                    nxt.append(other)
        frontier = nxt
        if not frontier:
            break
    return seen


@router.get("/graph", **bounded("the lineage of one dbt project: its models, seeds and sources, sized by the project itself; paging would cut edges away from their nodes, and a unique_id with depth narrows it"))
def graph(unique_id: str | None = None, direction: Literal["both", "upstream", "downstream"] = "both", depth: int = 10):
    """Lineage between models, seeds and sources. With `unique_id` it is that resource plus its transitive parents and
    children (`distance` is negative upstream and positive downstream); without it, the whole project."""
    m = manifest()
    pkg = m["metadata"]["project_name"]
    last = _node_results()
    if unique_id is not None:
        if unique_id not in m["nodes"] and unique_id not in m["sources"]:
            raise HTTPException(status_code=404, detail=f"unknown resource {unique_id}")
        if _kind(unique_id) not in _GRAPH_KINDS:
            raise HTTPException(status_code=400, detail="only models, seeds and sources have lineage")
        limit = max(1, min(depth, 50))
        dist: dict[str, int] = {unique_id: 0}
        if direction in ("both", "upstream"):
            dist.update({u: -d for u, d in _walk(unique_id, m["parent_map"], limit).items()})
        if direction in ("both", "downstream"):
            dist.update({u: d for u, d in _walk(unique_id, m["child_map"], limit).items()})
    else:
        dist = {uid: 0 for uid, n in {**m["nodes"], **m["sources"]}.items() if _kind(uid) in _GRAPH_KINDS and n["package_name"] == pkg}
    nodes = []
    for uid, d in dist.items():
        n = m["nodes"].get(uid) or m["sources"][uid]
        tests = [last.get(c) for c in m["child_map"].get(uid, []) if _kind(c) == "test"]
        nodes.append({
            "unique_id": uid, "name": _node_name(uid, m), "resource_type": _kind(uid), "distance": d,
            "materialized": n.get("config", {}).get("materialized") if _kind(uid) != "source" else None,
            "last_result": last.get(uid),
            "tests": {"total": len(tests), "failed": sum(1 for t in tests if t and t["status"] in ("fail", "error")), "passed": sum(1 for t in tests if t and t["status"] == "pass")},
        })
    edges = [{"source": p, "target": uid} for uid in dist for p in m["parent_map"].get(uid, []) if p in dist]
    return {"nodes": nodes, "edges": edges}


# ---------------------------------------------------------------- docs

@router.get("/docs", **paged("items", ident=("unique_id",)))
def docs():
    m = manifest()
    pkg = m["metadata"]["project_name"]
    cat = catalog()
    last = _node_results()
    items = []
    for uid, n in {**m["nodes"], **m["sources"]}.items():
        if _kind(uid) not in _GRAPH_KINDS or n["package_name"] != pkg:
            continue
        cn = cat["nodes"].get(uid) or cat["sources"].get(uid) if cat else None
        row = _summary_row(uid, n, m, last.get(uid))
        row["catalog_type"] = cn["metadata"]["type"] if cn else None
        row["documented_columns"] = sum(1 for c in n.get("columns", {}).values() if c.get("description"))
        items.append(row)
    blocks = [{"name": d["name"], "contents": d["block_contents"], "path": d["original_file_path"]}
              for d in m["docs"].values() if d["package_name"] == pkg]
    return {"items": items, "doc_blocks": blocks, "has_catalog": cat is not None,
            "catalog_generated_at": cat["metadata"]["generated_at"] if cat else None,
            "manifest_generated_at": m["metadata"]["generated_at"]}


# ---------------------------------------------------------------- freshness

@router.get("/freshness", **paged("sources", ident=("unique_id",)))
def freshness():
    m = manifest()
    latest = store.latest_freshness()
    results = {s["unique_id"]: _without_message(s) for s in latest["sources"]} if latest else {}
    return {
        "run_id": latest["run_id"] if latest else None, "checked_at": latest["ended_at"] if latest else None,
        "sources": [{
            "unique_id": uid, "source_name": s["source_name"], "name": s["name"], "relation_name": s.get("relation_name"),
            "loaded_at_field": s.get("loaded_at_field"), "criteria": s.get("freshness"), "result": results.get(uid),
        } for uid, s in m["sources"].items()],
    }


# ---------------------------------------------------------------- runs

@dataclass
class Live:
    lines: list[str] = field(default_factory=list)
    done: bool = False
    cancel_requested: bool = False
    proc: subprocess.Popen[str] | None = None
    progress: dict[str, int] = field(default_factory=lambda: {"done": 0, "total": 0})
    status: str = "pending"


LIVE: dict[int, Live] = {}
_LIVE_KEEP = 40


def _remember(run_id: int) -> Live:
    live = Live()
    LIVE[run_id] = live
    for old in sorted(LIVE)[:-_LIVE_KEEP]:
        if LIVE[old].done:
            del LIVE[old]
    return live


def _track_progress(live: Live, line: str) -> None:
    # dbt prints "3 of 27 START ..." and "3 of 27 OK ..."; the second number is the node total.
    parts = line.split()
    for i in range(len(parts) - 3):
        if parts[i].isdigit() and parts[i + 1] == "of" and parts[i + 2].isdigit() and parts[i + 3] in (
                "START", "OK", "PASS", "WARN", "ERROR", "FAIL", "SKIP", "CREATE", "RUN"):
            live.progress["total"] = int(parts[i + 2])
            if parts[i + 3] != "START":
                live.progress["done"] = max(live.progress["done"], int(parts[i]))
            return


def _ms(iso: str | None) -> int | None:
    return int(datetime.fromisoformat(iso).timestamp() * 1000) if iso else None


def _parse_results(spec: DbtSpec, started_ms: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    fname = "sources.json" if spec.command == "source freshness" else "run_results.json"
    path = spec.project_dir / "target" / fname
    if spec.command in ("parse", "docs generate") or not path.exists() or path.stat().st_mtime * 1000 < started_ms - 1000:
        return [], {}
    data = dbtmeta.read_json(path)
    try:
        m = manifest()
    except HTTPException:
        m = {"nodes": {}, "sources": {}}
    nodes: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    for r in data["results"]:
        uid = r["unique_id"]
        timing = r.get("timing") or []
        node: dict[str, Any] = {
            "unique_id": uid, "name": _node_name(uid, m), "resource_type": _kind(uid), "status": r["status"],
            "execution_time": r.get("execution_time"),
            "started_at": min((_ms(t["started_at"]) for t in timing if t.get("started_at")), default=None),
            "timing": [{"name": t["name"], "started_at": _ms(t.get("started_at")), "completed_at": _ms(t.get("completed_at"))} for t in timing],
            "completed_at": max((_ms(t["completed_at"]) for t in timing if t.get("completed_at")), default=None),
        }
        if spec.command == "source freshness":
            node.update({"max_loaded_at": r.get("max_loaded_at"), "snapshotted_at": r.get("snapshotted_at"),
                         "age_seconds": r.get("max_loaded_at_time_ago_in_s"), "criteria": r.get("criteria"),
                         "message": r.get("error")})
        else:
            node.update({"message": r.get("message"), "failures": r.get("failures"),
                         "rows_affected": (r.get("adapter_response") or {}).get("rows_affected")})
        nodes.append(node)
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    elapsed = data.get("elapsed_time")
    return nodes, {"counts": counts, "total": len(nodes), "elapsed_time": elapsed}


def _with_secrets(spec: DbtSpec, principal: dict[str, Any] | None, redactor: Redactor, run_id: int) -> DbtSpec:
    """`spec` with `{{secrets/...}}` in its vars replaced. The vars are parsed first and the values substituted inside the parsed mapping, so a secret that
    holds quotes or colons cannot break the YAML; the run record keeps the reference text, only this copy carries values."""
    if not secrets_manager.contains(spec.vars):
        return spec
    mapping = yaml.safe_load(spec.vars or "") or {}
    resolved = secrets_manager.resolve(mapping, principal or governance.current_principal(), f"dbt run {run_id}", redactor)
    return spec.model_copy(update={"vars": json.dumps(resolved)})


_SCAN_SKIP = {"target", "dbt_packages", "logs", "node_modules"}


def _refuse_secret_calls(project_dir: Path) -> str | None:
    """The first model, seed, test or macro file of the project that would store a `secret()` value (dbt runs without the statement gate), named; None when all are clean."""
    for path in sorted(project_dir.rglob("*.sql")):
        relative = path.relative_to(project_dir)
        if _SCAN_SKIP & set(relative.parts):
            continue
        try:
            secretgate.check_stored(path.read_text(errors="replace"))
        except EngineError as e:
            return f"{relative.as_posix()} was not run: {e}"
    return None


def execute_dbt(run_id: int, spec: DbtSpec, on_line: Callable[[str], None] | None = None, principal: dict[str, Any] | None = None,
                redactor: Redactor | None = None) -> dict[str, Any]:
    """Run one dbt invocation to completion (blocking). The run row and Live entry must already exist. Secret references in `spec.vars` are
    resolved here for `principal` (default: the current principal); every value is masked in the log, the nodes and the summary."""
    live = LIVE[run_id]
    last_flush = time.time()
    redactor = redactor if redactor is not None else Redactor()

    def finish(status: str, returncode: int | None, nodes: list[dict[str, Any]], summary: dict[str, Any]) -> dict[str, Any]:
        summary = redactor.mask_obj({**summary, "progress": live.progress})
        store.update_dbt_run(run_id, status=status, end_time=store.now_ms(), returncode=returncode,
                             log="\n".join(live.lines), nodes=redactor.mask_obj(nodes), summary=summary)
        live.status = status
        live.done = True
        return store.get_dbt_run(run_id, with_log=False)  # type: ignore[return-value]

    def emit(line: str) -> str:
        line = redactor.mask(line)
        live.lines.append(line)
        if on_line:
            on_line(line)
        return line

    schemas_before: set[tuple[str, str]] | None = None  # a schema dbt creates is owned by whoever ran it (`dbtsync.record_owners`)
    try:
        if spec.command in _WRITES:
            with duckdb_lock(timeout=None, what=f"dbt {spec.command}", cancel=lambda: live.cancel_requested):
                schemas_before = dbtaccess.existing_schemas()
    except EngineError:
        schemas_before = None
    except LockCancelled:
        return finish("cancelled", None, [], {})
    try:
        # dbt owns warehouse.duckdb for the whole run; API statements and other runs queue behind it. The credential lets the SQL functions in its models (the document
        # functions, `secret()`) call back into this API as the person the run acts as (app/docintel/sqlfuncs/callbacks.py); it ends with the run. The run's redactor masks what
        # `secret()` returned in the log.
        with sql_callbacks.open_grant(principal or governance.current_principal(), f"dbt {spec.command} run {run_id}", redactor) as callback_env, \
                duckdb_lock(exclusive=True, timeout=None, what=f"dbt {spec.command}", cancel=lambda: live.cancel_requested):
            if live.cancel_requested:
                return finish("cancelled", None, [], {})
            started = store.now_ms()
            store.update_dbt_run(run_id, status="running", start_time=started)
            live.status = "running"
            try:
                run_spec = _with_secrets(spec, principal, redactor, run_id)
            except (secrets_manager.ResolutionError, yaml.YAMLError) as e:
                emit(f"Error: {e}")
                return finish("error", -1, [], {})
            if spec.command in _WRITES or spec.command == "test":
                refusal = _refuse_secret_calls(spec.project_dir)
                if refusal:
                    emit(f"Error: {refusal}")
                    return finish("error", -1, [], {})
            argv = build_argv(run_spec)
            emit("$ dbt " + " ".join(shlex.quote(a) for a in build_argv(spec)[5:-4]))  # the header shows the reference, not the value
            try:
                proc = subprocess.Popen(argv, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                        bufsize=1, env={**dbtmeta.dbt_env(), **callback_env}, start_new_session=True)
            except OSError as e:
                live.lines.append(redactor.mask(f"failed to start dbt: {e}"))
                return finish("error", -1, [], {})
            live.proc = proc
            if live.cancel_requested:
                _terminate(proc)
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = emit(raw.rstrip("\n"))
                _track_progress(live, line)
                if time.time() - last_flush > 2:
                    store.update_dbt_run(run_id, log="\n".join(live.lines))
                    last_flush = time.time()
            rc = proc.wait()
            live.proc = None
            nodes, summary = _parse_results(run_spec, started)
            _scrub_files(run_spec.project_dir, redactor)
            dbtsync.record_owners(nodes, (principal or governance.current_principal())["username"], schemas_before)
            outcome = "cancelled" if live.cancel_requested else "success" if rc == 0 else "error"
            result = finish(outcome, rc, nodes, summary)
    except LockCancelled:
        return finish("cancelled", None, [], {})
    # dbt is a child process with its own connection, so its statements never reach the governed engine: what it built is recorded here, once the warehouse is free again
    lineage_capture.record_dbt(nodes, (principal or governance.current_principal())["username"], get_engine("duckdb").inner)
    return result


def _scrub_files(project_dir: Path, redactor: Redactor) -> None:
    """dbt keeps its own copy of the log (`logs/dbt.log`) and of the results (`target/run_results.json`), written by the dbt process, where an error that echoes a secret value
    (a failed cast of what `secret()` returned, a `vars` value in a message) would stay in clear. The run holds the warehouse lock until it ends, so no other dbt process writes
    them now: every value the run resolved is masked in place, with the same exact-match rule as the run log."""
    if not redactor:
        return
    for relative in ("logs/dbt.log", "target/run_results.json"):
        path = project_dir / relative
        try:
            data = path.read_bytes()
            masked = redactor.mask_obj(data, strict=True)
            if masked != data:
                path.write_bytes(masked)
        except OSError:
            continue  # no file, or one this process may not change: the run itself is not affected


def _terminate(proc: subprocess.Popen[str]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGINT)
    except ProcessLookupError:
        return

    def escalate() -> None:
        time.sleep(8)
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    threading.Thread(target=escalate, daemon=True).start()


@atexit.register
def _stop_live_processes() -> None:
    """A server stop or reload must not leave dbt children running: they would keep warehouse.duckdb open and break the next run."""
    procs = [live.proc for live in list(LIVE.values()) if live.proc is not None and live.proc.poll() is None]
    for proc in procs:
        try:
            os.killpg(proc.pid, signal.SIGINT)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + 8
    for proc in procs:
        try:
            proc.wait(max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def create_dbt_run(spec: DbtSpec, origin: str, principal: dict[str, Any], cancel: Callable[[], bool] | None = None) -> int:
    """Record a run that is about to start for `principal`. Raises 422 for bad arguments and `DataPolicyDenied` (403) when `principal` may not build or read
    what the command selects (app/dbtaccess.py); nothing has started and no run row exists then. A job passes `cancel` to queue behind a running command."""
    try:
        spec.validate_args()
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    dbtaccess.authorize(spec, principal, cancel)
    if spec.command in _WRITES:
        reason = env_runtime.write_block_reason(f"dbt {spec.command}")
        if reason:
            raise HTTPException(status_code=403, detail=reason)
    run_id = store.create_dbt_run(spec.command, spec.model_dump(exclude={"command"}), origin)
    _remember(run_id)
    return run_id


def cancel_dbt_run(run_id: int) -> bool:
    live = LIVE.get(run_id)
    if live is None or live.done:
        return False
    live.cancel_requested = True
    if live.proc is not None:
        _terminate(live.proc)
    return True


def _run_and_notify(run_id: int, spec: DbtSpec, principal: dict[str, Any]) -> None:
    """The run started from the dbt page: execute it, then tell the user how it ended."""
    run = execute_dbt(run_id, spec, principal=principal)
    status = run["status"]
    if status == "cancelled":
        return
    ok = status == "success"
    if ok:
        diagnostics.succeeded("dbt.run", f"dbt:{spec.command}")
    else:
        diagnostics.capture("background", f"dbt {spec.command} ended with errors", source="dbt.run", group=f"dbt:{spec.command}", context={"run_id": run_id, "command": spec.command})
    notify.emit("dbt.finished", {"title": f"dbt {spec.command} {'succeeded' if ok else 'failed'}", "kind": "success" if ok else "failure",
                                 "body": f"Run #{run_id} " + ("finished without errors." if ok else "ended with errors. Open the run to read the log."),
                                 "url": "/dbt", "run_id": run_id})


@router.post("/runs", dependencies=[Depends(require("code.execute"))])  # dbt runs project macros and Python models on the server
def start_run(spec: DbtSpec, p: dict[str, Any] = Depends(current_principal)):
    run_id = create_dbt_run(spec, "ui", p)
    # The run's thread keeps the request's context (`thread_target`): the callback credential of the document functions carries the token scopes the run was started with.
    threading.Thread(target=governance.thread_target(_run_and_notify), args=(run_id, spec, p), daemon=True).start()
    return store.get_dbt_run(run_id, with_log=False)


@router.get("/runs", **paged(None, mode="native", default=100, maximum=499))
def list_runs(request: Request, response: Response, limit: int = 100, offset: int = Query(0, ge=0)):
    pager = pg.from_request(request, default=100, maximum=499, exclusive=("offset",))
    if pager.active:  # newest first by the unique id: runs started while someone pages never shift a page
        rows = store.list_dbt_runs(pager.size + 1, after=pg.sql_after(["id"], pager))
        runs, token = pg.keyset_finish(pager, rows, lambda r: [r["id"]])
        if token:
            response.headers[pg.NEXT_HEADER] = token
    else:
        runs = store.list_dbt_runs(max(1, min(limit, 500)), offset)
    for r in runs:
        live = LIVE.get(r["id"])
        if live and not live.done:
            r["summary"] = {**r["summary"], "progress": live.progress}
    return runs


@router.get("/runs/{run_id}", dependencies=[Depends(require("code.execute"))])  # the log holds compiled SQL, errors and row values: for the people who may run dbt
def get_run(run_id: int):
    run = store.get_dbt_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    live = LIVE.get(run_id)
    if live and not live.done:
        run["log"] = "\n".join(live.lines)
        run["summary"] = {**run["summary"], "progress": live.progress}
    return run


@router.post("/runs/{run_id}/cancel", dependencies=[Depends(require("code.execute"))])
def cancel_run(run_id: int):
    if not cancel_dbt_run(run_id):
        if store.get_dbt_run(run_id, with_log=False) is None:
            raise HTTPException(status_code=404, detail="run not found")
        raise HTTPException(status_code=409, detail="run is not active")
    return {"ok": True}


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


@router.get("/runs/{run_id}/stream", dependencies=[Depends(require("code.execute"))])
async def stream_run(run_id: int, request: Request, start: int = 0):
    """Server-sent events: `log` ({lines, next}), `status` ({status, progress}) and a final `done` with the run record."""
    if store.get_dbt_run(run_id, with_log=False) is None:
        raise HTTPException(status_code=404, detail="run not found")

    async def gen():
        pos = start
        last_status = None
        while True:
            live = LIVE.get(run_id)
            if live is None:
                run = store.get_dbt_run(run_id)
                assert run is not None
                lines = run["log"].split("\n") if run["log"] else []
                if len(lines) > pos:
                    yield _sse("log", {"lines": lines[pos:], "next": len(lines)})
                run.pop("log")
                yield _sse("done", run)
                return
            lines = live.lines
            if len(lines) > pos:
                chunk = lines[pos:]
                pos += len(chunk)
                yield _sse("log", {"lines": chunk, "next": pos})
            state = (live.status, live.progress["done"], live.progress["total"])
            if state != last_status:
                last_status = state
                yield _sse("status", {"status": live.status, "progress": live.progress})
            if live.done and len(live.lines) <= pos:
                yield _sse("done", store.get_dbt_run(run_id, with_log=False))
                return
            if await request.is_disconnected():
                return
            await asyncio.sleep(0.15)

    return StreamingResponse(sse.recorded("dbt-run", gen()), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
