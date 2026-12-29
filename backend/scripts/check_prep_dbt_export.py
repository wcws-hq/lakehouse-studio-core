#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for Visual Data Prep: the dbt model export and filter conditions. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_prep_dbt_export.py

Runs the real app in-process (FastAPI TestClient, API token) against a throwaway LAKEHOUSE_HOME. Checks that:

  export          a flow reading an undeclared table exports a model whose stub declares that table as a source
  export again    exporting the same flow again succeeds and keeps the source declared (the stub the first export wrote must not be read back as a foreign source
                  and then dropped when the file is rewritten, which left the model pointing at a source that no longer existed)
  another flow    a model name taken by another flow, and a model named like a table the flow reads, are refused with a readable message
  filter value    a text value compared with a numeric column is refused on the step with a plain sentence, not by the engine's cast error at preview time
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-prep-dbt-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.env import clone  # noqa: E402
from app.main import app  # noqa: E402
from app.paths import dbt_dir, duckdb_file  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool) -> None:
    print(("ok    " if ok else "FAIL  ") + name)
    if not ok:
        failures.append(name)


def graph(table: str) -> dict:
    return {"nodes": [{"id": "s", "type": "source", "config": {"schema": "main", "table": "prep_src"}},
                      {"id": "o", "type": "output", "config": {"schema": "main", "table": table, "materialization": "table"}}],
            "edges": [{"source": "s", "target": "o"}]}


def main() -> int:
    client = TestClient(app)
    settings_store.update_token_policy({"allow_admin_scopes": True})
    owner = settings_store.owner()
    token = settings_store.create_token(owner["id"], creator=owner, comment="prep dbt check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]
    h = {"Authorization": f"Bearer {token}"}
    project = dbt_dir()
    clone.provision_dbt(project)
    (project / "profiles.yml").write_text(f"lakehouse:\n  target: dev\n  outputs:\n    dev:\n      type: duckdb\n      path: {duckdb_file()}\n      schema: main\n")
    client.post("/api/sql/execute", headers=h, json={"statement": "create table main.prep_src as select 1 as id"})

    def export(flow_id: int, model: str):
        return client.post("/api/prep/export-dbt", headers=h, json={"engine": "duckdb", "graph": graph(model), "node_id": "o", "flow_id": flow_id, "flow_name": "f"})

    first = client.post("/api/prep/flows", headers=h, json={"name": "one", "graph": graph("prep_model")}).json()["id"]
    second = client.post("/api/prep/flows", headers=h, json={"name": "two", "graph": graph("prep_model")}).json()["id"]
    a = export(first, "prep_model")
    check("export: the first export succeeds" + ("" if a.status_code == 200 else f" ({a.text[:300]})"), a.status_code == 200)
    check("export: the table the dbt project did not know is declared as a source", a.status_code == 200 and a.json()["declared_sources"] == ["main.prep_src"])
    b = export(first, "prep_model")
    check("export again: the same flow exports again", b.status_code == 200)
    check("export again: the source stays declared", b.status_code == 200 and b.json()["declared_sources"] == ["main.prep_src"])
    check("another flow: a model name taken by another flow is refused", export(second, "prep_model").status_code == 400)
    check("another flow: a model named like a table the flow reads is refused", export(first, "prep_src").status_code == 400)
    bad = client.post("/api/prep/preview", headers=h, json={"engine": "duckdb", "node_id": "f", "graph": {"nodes": [
        {"id": "s", "type": "source", "config": {"schema": "main", "table": "prep_src"}},
        {"id": "f", "type": "filter", "config": {"conditions": [{"column": "id", "op": ">=", "value": "abc"}]}}], "edges": [{"source": "s", "target": "f"}]}})
    check("filter value: a text value on a numeric column is a plain sentence", bad.status_code == 400 and "is not a number" in bad.text and "CAST_INVALID_INPUT" not in bad.text)
    return 1 if failures else 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        shutil.rmtree(HOME, ignore_errors=True)
    print(f"{len(failures)} failed" if failures else "all passed")
    sys.exit(code)
