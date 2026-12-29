#!/usr/bin/env bash
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

# Verification of installed worker components. Prints "@@CHECK ok|fail <name> @@ <detail>" lines (no tabs: a pty may expand them).
# Environment: LH_COMPONENTS (space separated subset of duckdb postgres spark), LH_PG_PORT and LH_PG_PWFILE (postgres),
# LH_SPARK_MODE and LH_SPARK_MASTER (spark). Always exits 0; the checks carry the verdicts.
LH_COMPONENT=verify
. "$(dirname "$0")/prelude.sh"
LH_PWFILE="${LH_PG_PWFILE:-}"

check() { # name ok|fail detail
    local d
    d="$(printf '%s' "$3" | tr '\t\r\n' '   ' | cut -c1-300)"
    printf '@@CHECK %s %s @@ %s\n' "$2" "$1" "$d"
}

detect_env
for comp in ${LH_COMPONENTS:-}; do
    case "$comp" in
        duckdb)
            step "Verify duckdb"
            if [ ! -x "$PY" ]; then
                check "duckdb: select 42" fail "worker environment $VENV is missing"
                check "dbt: --version" fail "worker environment $VENV is missing"
                continue
            fi
            if out="$("$PY" -c "import duckdb; print(duckdb.connect(':memory:').execute('select 42').fetchone()[0])" 2>&1)" && [ "$out" = "42" ]; then
                check "duckdb: select 42" ok "duckdb $("$PY" -c 'import duckdb; print(duckdb.__version__)') returned 42"
            else
                check "duckdb: select 42" fail "$out"
            fi
            if out="$("$VENV/bin/dbt" --version 2>&1)"; then
                check "dbt: --version" ok "$(printf '%s\n' "$out" | grep -i 'installed' | head -n1 | sed 's/^ *//')"
            else
                check "dbt: --version" fail "$out"
            fi
            ;;
        postgres)
            step "Verify postgres"
            port="${LH_PG_PORT:-5432}"
            find_pg_bin "" || { check "postgres: select version()" fail "psql was not found on the host"; continue; }
            if [ -z "${LH_PWFILE}" ] || [ ! -r "$LH_PWFILE" ]; then
                check "postgres: select version()" fail "internal error: password file was not provided"
                continue
            fi
            IFS= read -r pw < "$LH_PWFILE"
            if out="$(PGPASSWORD="$pw" PGCONNECT_TIMEOUT=8 "$PSQL" -X -q -h 127.0.0.1 -p "$port" -U lakehouse -d lakehouse -tAc 'select version()' 2>&1)"; then
                check "postgres: select version()" ok "$out"
            else
                check "postgres: select version()" fail "$out"
            fi
            if out="$(PGPASSWORD="$pw" PGCONNECT_TIMEOUT=8 "$PSQL" -X -q -h 127.0.0.1 -p "$port" -U lakehouse -d lakehouse -tAc 'show listen_addresses' 2>&1)" && [ "$out" = "127.0.0.1" ]; then
                check "postgres: listens on loopback only" ok "listen_addresses = $out, port $port"
            else
                check "postgres: listens on loopback only" fail "listen_addresses = $out"
            fi
            pw=""
            ;;
        spark)
            step "Verify spark"
            if [ ! -x "$PY" ] || ! "$PY" -c 'import pyspark' >/dev/null 2>&1; then
                check "spark: range(5).count()" fail "pyspark is not installed in $VENV"
                continue
            fi
            if ! find_java; then
                check "spark: range(5).count()" fail "no JDK 17+ with jdk.incubator.vector was found"
                continue
            fi
            export JAVA_HOME="$LH_JAVA_HOME" SPARK_LOCAL_IP=127.0.0.1 PYSPARK_PYTHON="$PY"
            master="local[1]"
            if [ "${LH_SPARK_MODE:-local}" = "standalone" ]; then master="${LH_SPARK_MASTER:-spark://127.0.0.1:7077}"; fi
            if out="$("$PY" - "$master" 2>&1 <<'PYEOF'
import sys
from pyspark.sql import SparkSession

master = sys.argv[1]
b = SparkSession.builder.master(master).appName("lakehouse-verify").config("spark.ui.enabled", "false").config("spark.ui.showConsoleProgress", "false")
if master.startswith("spark://"):
    b = b.config("spark.cores.max", "1").config("spark.driver.host", "127.0.0.1")
s = b.getOrCreate()
try:
    print(s.range(5).count())
finally:
    s.stop()
PYEOF
)" && [ "$(printf '%s\n' "$out" | tr -d '\r ' | tail -n1)" = "5" ]; then
                check "spark: range(5).count()" ok "count = 5 on $master (Java $LH_JAVA_MAJOR)"
            else
                check "spark: range(5).count()" fail "$(printf '%s\n' "$out" | grep -v -E 'WARN|^[[:space:]]*at |^[[:space:]]*$' | grep -i -E 'exception|error|refused|failed' | head -n 2)"
            fi
            ;;
    esac
done
LH_DONE=1
exit 0
