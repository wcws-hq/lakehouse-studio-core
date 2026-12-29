#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Inventory of every GET route that returns a collection, and how it pages. Derived from the OpenAPI document of the real app.

    cd backend && uv run python scripts/pagination_inventory.py            # table of counts, before and after, then the routes that still need a decision
    cd backend && uv run python scripts/pagination_inventory.py --routes   # one line per collection route
    cd backend && uv run python scripts/pagination_inventory.py --json     # everything as JSON

Collections are found three ways, because the OpenAPI document of this app does not carry response models:
  * the route declares `paged(...)` (x-paged) or `bounded(...)` (x-bounded) in app/pagination_routes.py
  * the route takes a paging parameter (limit, offset, cursor, page, page_size, max_results, page_token, skip)
  * the handler's code returns a list (a list literal or comprehension, or {"items": ...} style) or is named list_* / search_*: a heuristic, reported as `candidate`
    when none of the above applies, so that a new unclassified list route shows up here and in check_pagination.py

Classes BEFORE this work (what the route did without the paged marker): none | limit | limit/offset | cursor | page_token (its own) .
Classes AFTER: paged:slice | paged:offset | paged:cursor | paged:native | bounded | own paging (a Databricks, SCIM or Delta Sharing paging kept on purpose) | candidate.
"""
import ast
import inspect
import json
import os
import sys
import tempfile
import textwrap
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PAGING_PARAMS = {"limit", "offset", "cursor", "page", "per_page", "page_size", "max_results", "page_token", "skip", "top", "startIndex", "count"}
ITEM_KEYS = {"items", "runs", "jobs", "tables", "columns", "rows", "results", "entries", "data", "resources", "Resources", "list", "logs", "events", "versions", "nodes",
             "documents", "users", "groups", "models", "experiments", "traces", "deliveries", "subscriptions", "grants", "issues", "clusters", "warehouses", "pools"}
# Routes that keep an external paging contract on purpose (the contract is the point: Databricks, SCIM RFC 7644, the Delta Sharing protocol, a Unity Catalog proxy).
OWN_PAGING_PREFIXES = ("/api/2.0/preview/scim/", "/api/2.1/jobs/", "/api/2.2/jobs/", "/api/2.1/clusters/", "/api/2.0/mlflow/", "/api/3.0/mlflow/", "/api/uc/", "/api/sharing/delta/",
                       "/api/2.0/accounts/", "/api/2.0/postgres/")


# Routes the code heuristic flags that are not collections, each with the reason a person gave after reading the handler. Anything that is a list of records belongs
# in `paged(...)` or `bounded(...)` on the route instead; this table is only for single documents that happen to hold a list.
NOT_COLLECTIONS: dict[str, str] = {
    "/api/agents/catalog": "one document for the agent builder: the sources an agent may use, each a registry the workspace already lists elsewhere",
    "/api/agents/status": "a status document",
    "/api/ai/status": "a status document",
    "/api/catalog/table/{catalog}/{schema}/{table}": "one table's overview (its columns come from the engine's table definition, capped by the engine)",
    "/api/dashboards/{dash_id}/pdf": "a PDF file; `page` is a PDF page, not a list page",
    "/api/evals/runs/{run_id}": "one evaluation run; its results are at most the 500 rows of its set",
    "/api/experiments/runs/compare": "the runs named in the request (an explicit id list), not a list of what exists",
    "/api/export/jobs/{export_id}": "the status of one export",
    "/api/features/server/logs": "one text log, cut to its last lines in code",
    "/api/ingestion/pipelines/{pipeline_id}": "one pipeline",
    "/api/ingestion/targets/check": "the answer of one check",
    "/api/jobs/runs/{run_id}/tasks/{task_key}/log": "a text window read from `offset`, not a record list",
    "/api/policies/data/table": "the policies of one table",
    "/api/remote/hosts/{connection_id}/bootstrap/{run_id}": "a text log read from `offset`",
    "/api/run-detail/{run_id}": "one run",
    "/api/serverless/runs/{rid}": "one run; its log is read from `offset`",
    "/api/serving/{name}/logs": "one text log, cut to 2000 lines in code",
    "/api/vyx/spaces/{space_id}/tables/{schema}/{table}": "a fixed number of sample rows of one table",
}


def build_app() -> Any:
    home = tempfile.mkdtemp(prefix="lh-pageinv-")
    for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
        os.environ.pop(name, None)
    os.environ["LAKEHOUSE_HOME"] = home
    os.environ["LAKEHOUSE_AUTH"] = "enabled"
    from app.main import app
    return app


def _returns_collection(fn: Any) -> bool:
    """Heuristic over the handler's source: a returned list, a returned dict with an items-like list, or a list_* / search_* name."""
    name = getattr(fn, "__name__", "")
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    except (OSError, TypeError, SyntaxError, IndentationError):
        return name.startswith(("list_", "search_"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Return) and node.value is not None:
            v = node.value
            if isinstance(v, (ast.List, ast.ListComp)):
                return True
            if isinstance(v, ast.Dict):
                for k, val in zip(v.keys, v.values):
                    if isinstance(k, ast.Constant) and k.value in ITEM_KEYS and not isinstance(val, ast.Constant):
                        return True
    return name.startswith(("list_", "search_"))


def _limit_max(op: dict[str, Any]) -> int | None:
    for p in op.get("parameters", []):
        if p["name"] in ("limit", "page_size", "max_results", "count") and p["in"] == "query":
            m = p.get("schema", {}).get("maximum")
            if m is None:
                for alt in p.get("schema", {}).get("anyOf", []):
                    m = alt.get("maximum", m)
            return m
    return None


def inventory(app: Any) -> list[dict[str, Any]]:
    from app.pagination_routes import _iter_routes
    oa = app.openapi()
    contexts = {(r.path_format): r for r in _iter_routes(app.routes) if "GET" in r.methods}
    rows: list[dict[str, Any]] = []
    for path, item in sorted(oa["paths"].items()):
        op = item.get("get")
        if op is None or not path.startswith("/api/") or path.endswith(("/stream", "/live")):
            continue
        paged = op.get("x-paged")
        bounded = op.get("x-bounded")
        injected = ("Items per page", "The next_page_token of the previous page")  # the descriptions paged(...) adds: a handler's own parameters have other text
        own = [p["name"] for p in op.get("parameters", []) if p["in"] == "query" and p["name"] in PAGING_PARAMS]
        declared = {p["name"] for p in op.get("parameters", []) if p["in"] == "query" and p["name"] in PAGING_PARAMS and not p.get("description", "").startswith(injected)}
        route = contexts.get(path)
        candidate = bool(route is not None and _returns_collection(route.endpoint))
        if not (paged or bounded or own or candidate):
            continue
        if {"page_token", "page_size", "max_results"} & declared:
            before = "page_token (own)"
        elif "cursor" in declared:
            before = "cursor"
        elif "offset" in declared or "page" in declared or "skip" in declared or "startIndex" in declared:
            before = "limit/offset"
        elif declared & {"limit", "count", "top", "per_page"}:
            before = "limit"
        else:
            before = "none"
        if paged:
            after = f"paged:{paged['mode']}"
        elif bounded and bounded.lower().startswith("keeps"):
            after = "own paging"
        elif bounded:
            after = "bounded"
        elif path.startswith(OWN_PAGING_PREFIXES) or "page_token" in own:
            after = "own paging"
        elif path in NOT_COLLECTIONS:
            continue
        else:
            after = "candidate"
        cap = _limit_max(op)
        if paged:
            size = f"capped at {paged['maximum']}"
        elif after == "own paging":
            size = "capped by its own paging"
        elif bounded:
            size = "bounded by design"
        elif before in ("limit", "limit/offset") and cap:
            size = f"capped at {cap}"
        elif before == "none":
            size = "unbounded"
        else:
            size = "unbounded" if not cap else f"capped at {cap}"
        rows.append({"path": path, "before": before, "after": after, "size": size, "legacy": sorted(declared), "marker": paged or ({"bounded": bounded} if bounded else None),
                     "params": "{" in path})
    return rows


def main() -> int:
    as_json, routes = "--json" in sys.argv, "--routes" in sys.argv
    rows = inventory(build_app())
    if as_json:
        print(json.dumps(rows, indent=1))
        return 0
    before, after = Counter(r["before"] for r in rows), Counter(r["after"] for r in rows)
    unbounded_before = sum(1 for r in rows if r["size"] == "unbounded" or (r["before"] == "none" and r["after"].startswith("paged")))
    unbounded_after = sum(1 for r in rows if r["size"] == "unbounded")
    print(f"collection GET routes: {len(rows)} (with path parameters: {sum(r['params'] for r in rows)})\n")
    print("BEFORE (what the route offered without page tokens)")
    for k, v in sorted(before.items(), key=lambda kv: -kv[1]):
        print(f"  {k:<18}{v:>5}")
    print("\nAFTER")
    for k, v in sorted(after.items(), key=lambda kv: -kv[1]):
        print(f"  {k:<18}{v:>5}")
    print(f"\nunbounded response size: before {unbounded_before}, after {unbounded_after}")
    cand = [r for r in rows if r["after"] == "candidate"]
    if cand:
        print(f"\n{len(cand)} candidate collection route(s) still without `paged(...)` or `bounded(...)`:")
        for r in cand:
            print(f"  {r['path']}   (params: {','.join(r['legacy']) or '-'})")
    if routes:
        print()
        for r in rows:
            print(f"{r['before']:<17} -> {r['after']:<16} {r['size']:<18} {r['path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
