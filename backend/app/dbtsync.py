# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Loads the dbt graph and folds the latest dbt run results into the catalog store."""
from app import dbtmeta
from app.stores import catalog as store


def load_synced(force: bool = False) -> tuple[dbtmeta.Graph | None, str | None]:
    """Return (graph, error). Run results are recorded as history events and test results; the call is idempotent."""
    try:
        g = dbtmeta.load_graph(force)
    except dbtmeta.ManifestError as e:
        return None, str(e)
    run = dbtmeta.load_run_results()
    if run:
        generated = run.get("metadata", {}).get("generated_at", "")
        for res in run.get("results", []):
            node = g.nodes.get(res.get("unique_id", ""))
            if not node:
                continue
            ts = dbtmeta.result_time(res) or generated
            if node["type"] == "test":
                failures = res.get("failures")
                store.upsert_test_result(node["id"], res["status"], failures, res.get("message"), res.get("execution_time"), ts)
            elif node["fqn"] and node["type"] in {"model", "seed", "snapshot"}:
                op = "dbt seed" if node["type"] == "seed" else f"dbt run ({node['materialized']})"
                msg = f": {res['message']}" if res.get("message") else ""
                detail = f"{res['status']}{msg} in {res.get('execution_time', 0):.2f}s"
                store.add_event(node["fqn"], op, "dbt", detail, ts, f"dbt:{node['id']}:{ts}", res["status"])
    return g, None


def nodes_with_status(g: dbtmeta.Graph) -> list[dict]:
    """Graph nodes with the latest dbt run or test status and timestamp."""
    tests = store.test_results()
    runs = store.last_status([n["fqn"] for n in g.nodes.values() if n["fqn"] and n["type"] != "source"])
    out = []
    for n in g.nodes.values():
        if n["type"] == "test":
            r = tests.get(n["id"])
            status, ts = (r["status"], r["executed_at"]) if r else (None, None)
        elif n["fqn"] and n["fqn"] in runs:
            status, ts = runs[n["fqn"]]["status"], runs[n["fqn"]]["ts"]
        else:
            status, ts = None, None
        out.append({**n, "status": status, "last_run": ts})
    return out


def record_owners(results: list[dict], owner: str, schemas_before: set[tuple[str, str]] | None = None) -> None:
    """The person a dbt run acts as owns the tables, views and seeds it built (an existing owner is kept), so table access lets them read what they made.
    With `schemas_before` (the (catalog, schema) pairs that existed before the run) they also own each schema the run created."""
    try:
        g = dbtmeta.load_graph()
    except dbtmeta.ManifestError:
        return
    for r in results:
        node = g.nodes.get(r.get("unique_id", ""))
        if node and node["fqn"] and node["type"] in {"model", "seed", "snapshot"} and r.get("status") == "success":
            store.set_owner_if_new(node["fqn"], owner)
            catalog, schema = node["fqn"].lower().split(".")[:2]
            if schemas_before is not None and (catalog, schema) not in schemas_before:
                store.set_owner_if_new(f"{catalog}.{schema}", owner)
