#!/usr/bin/env bash
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

# Worker component: DuckDB + dbt (duckdb and postgres adapters) in a user-local Python environment at $HOME/.lakehouse/worker/venv.
# Environment: LH_DUCKDB_PINS = space separated pip requirements (set by bootstrap.py).
# Idempotent: re-running reuses the venv and reinstalls to the pinned versions.
LH_COMPONENT=duckdb
. "$(dirname "$0")/prelude.sh"

detect_env
ensure_uv
ensure_venv

step "Install duckdb, dbt-core, dbt-duckdb and dbt-postgres into the worker environment"
PINS="${LH_DUCKDB_PINS:-dbt-core dbt-duckdb dbt-postgres duckdb}"
set -f
# shellcheck disable=SC2086
"$UV" pip install --python "$PY" $PINS || fail "pip install failed for: $PINS. Check that the host can reach pypi.org."
set +f

step "Create the worker DuckDB database"
DB="$LH_ROOT/worker/warehouse.duckdb"
"$PY" - "$DB" <<'PYEOF' || fail "could not open or create $DB with duckdb"
import sys
import duckdb

con = duckdb.connect(sys.argv[1])
con.execute("select 1").fetchone()
con.execute("checkpoint")
con.close()
PYEOF
[ -f "$DB" ] || fail "DuckDB did not create $DB"
chmod 600 "$DB" 2>/dev/null
info "database: $DB"

step "Report versions"
"$PY" - <<'PYEOF'
import importlib.metadata as md

for dist, key in (("duckdb", "duckdb.version"), ("dbt-core", "dbt.version"), ("dbt-duckdb", "dbt_duckdb.version")):
    try:
        print(f"@@FACT {key}={md.version(dist)}")
    except md.PackageNotFoundError:
        print(f"ERROR {dist} is not installed after the pip step")
        raise SystemExit(1)
PYEOF
[ $? -eq 0 ] || fail "installed packages are incomplete"
DBT="$VENV/bin/dbt"
[ -x "$DBT" ] || fail "$DBT was not created by dbt-core"
"$DBT" --version 2>&1 | sed 's/^/    /'
fact duckdb.python "$PY"
fact duckdb.venv "$VENV"
fact duckdb.dbt "$DBT"
fact duckdb.database "$DB"
fact duckdb.python_version "$("$PY" -c 'import platform; print(platform.python_version())')"
ok
