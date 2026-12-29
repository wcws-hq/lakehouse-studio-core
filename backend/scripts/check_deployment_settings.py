# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Check self-hosted deployment settings in a temporary home without starting a server.

    cd backend && .venv/bin/python scripts/check_deployment_settings.py

  * LAKEHOUSE_EXECUTION_SANDBOX: the default `execution_sandbox` of an environment without a saved policy (app/sandbox/store.py);
  * LAKEHOUSE_DUCKDB_MEMORY_LIMIT, LAKEHOUSE_DUCKDB_THREADS, LAKEHOUSE_DUCKDB_TEMP_DIR: DuckDB engine settings (app/engines/duckdb_engine.py duckdb_config);
  * LAKEHOUSE_PG_TUNING_FILE: a postgresql.conf fragment every Managed PostgreSQL cluster includes (app/lakebase/confd.py ensure_include).
"""
import os
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-deployment-settings-")
os.environ["LAKEHOUSE_HOME"] = HOME
for key in ("LAKEHOUSE_EXECUTION_SANDBOX", "LAKEHOUSE_DUCKDB_MEMORY_LIMIT", "LAKEHOUSE_DUCKDB_THREADS", "LAKEHOUSE_DUCKDB_TEMP_DIR", "LAKEHOUSE_PG_TUNING_FILE"):
    os.environ.pop(key, None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import duckdb  # noqa: E402

from app.engines import duckdb_engine  # noqa: E402
from app.lakebase import confd  # noqa: E402
from app.sandbox import store  # noqa: E402

FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'}  {name}{'' if ok else ': ' + detail}")
    if not ok:
        FAILED.append(name)


def sandbox_default() -> None:
    print("sandbox default")
    check("unset means auto", store.defaults()["execution_sandbox"] == "auto")
    for value, want in (("required", "required"), (" REQUIRED ", "required"), ("best_effort", "best_effort"), ("yolo", "auto"), ("", "auto")):
        os.environ["LAKEHOUSE_EXECUTION_SANDBOX"] = value
        check(f"LAKEHOUSE_EXECUTION_SANDBOX={value!r} gives {want}", store.defaults()["execution_sandbox"] == want, str(store.defaults()["execution_sandbox"]))
    os.environ["LAKEHOUSE_EXECUTION_SANDBOX"] = "required"
    store.path().unlink(missing_ok=True)
    check("a missing policy file reads as the env default", store.load()[0]["execution_sandbox"] == "required")
    store.update({"execution_sandbox": "best_effort"})
    check("a saved policy wins over the env default", store.load()[0]["execution_sandbox"] == "best_effort")
    store.path().unlink(missing_ok=True)
    os.environ.pop("LAKEHOUSE_EXECUTION_SANDBOX")


def duckdb_settings() -> None:
    print("duckdb settings")
    check("unset gives no setting", duckdb_engine.duckdb_config() == {})
    os.environ.update(LAKEHOUSE_DUCKDB_MEMORY_LIMIT="1GB", LAKEHOUSE_DUCKDB_THREADS="2", LAKEHOUSE_DUCKDB_TEMP_DIR=str(Path(HOME) / "spill"))
    cfg = duckdb_engine.duckdb_config()
    check("valid values pass through", cfg == {"memory_limit": "1GB", "threads": "2", "temp_directory": str(Path(HOME) / "spill")}, str(cfg))
    con = duckdb.connect(":memory:", config=cfg)
    row = con.execute("select current_setting('threads'), current_setting('temp_directory')").fetchone()
    check("DuckDB accepts them", row == (2, str(Path(HOME) / "spill")), str(row))
    mem = con.execute("select current_setting('memory_limit')").fetchone()[0]
    check("the memory limit is in force", mem.startswith("953") or mem.startswith("1"), mem)
    os.environ.update(LAKEHOUSE_DUCKDB_MEMORY_LIMIT="lots", LAKEHOUSE_DUCKDB_THREADS="0", LAKEHOUSE_DUCKDB_TEMP_DIR="relative/dir")
    check("values that do not parse are ignored", duckdb_engine.duckdb_config() == {}, str(duckdb_engine.duckdb_config()))
    os.environ.update(LAKEHOUSE_DUCKDB_MEMORY_LIMIT="60%", LAKEHOUSE_DUCKDB_THREADS="8")
    check("a percentage is a valid memory limit", duckdb_engine.duckdb_config() == {"memory_limit": "60%", "threads": "8"})
    for key in ("LAKEHOUSE_DUCKDB_MEMORY_LIMIT", "LAKEHOUSE_DUCKDB_THREADS", "LAKEHOUSE_DUCKDB_TEMP_DIR"):
        os.environ.pop(key)


def pg_tuning_include() -> None:
    print("postgresql tuning include")
    cluster = Path(HOME) / "cluster"
    cluster.mkdir()
    (cluster / "postgresql.conf").write_text("shared_buffers = 128MB\n")
    confd.ensure_include(cluster)
    text = (cluster / "postgresql.conf").read_text()
    check("without the variable only the Managed PostgreSQL include is added", text.count(confd.INCLUDE_LINE) == 1 and "operator tuning" not in text)
    tuning = Path(HOME) / "tier.conf"
    tuning.write_text("work_mem = 8MB\n")
    os.environ["LAKEHOUSE_PG_TUNING_FILE"] = str(tuning)
    confd.ensure_include(cluster)
    confd.ensure_include(cluster)
    text = (cluster / "postgresql.conf").read_text()
    line = f"include_if_exists = '{tuning}'"
    check("the tuning include is added once, and the Managed PostgreSQL include stays once", text.count(line) == 1 and text.count(confd.INCLUDE_LINE) == 1, text)
    check("the tuning include comes after the Managed PostgreSQL include (the features' own settings are not overridden by order)", text.index(confd.INCLUDE_LINE) < text.index(line))
    other = Path(HOME) / "cluster2"
    other.mkdir()
    (other / "postgresql.conf").write_text("")
    for bad in ("relative.conf", "/tmp/it's.conf", "/tmp/a\nb.conf"):
        os.environ["LAKEHOUSE_PG_TUNING_FILE"] = bad
        confd.ensure_include(other)
    check("a relative path or one with a quote or a line break is ignored", "operator tuning" not in (other / "postgresql.conf").read_text())
    os.environ.pop("LAKEHOUSE_PG_TUNING_FILE")


if __name__ == "__main__":
    sandbox_default()
    duckdb_settings()
    pg_tuning_include()
    print()
    if FAILED:
        print(f"{len(FAILED)} check(s) FAILED")
        sys.exit(1)
    print("all deployment settings checks passed")
