#!/usr/bin/env bash
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

# Worker component: Apache Spark (pyspark) in the worker venv, local mode or a standalone master and worker on loopback.
# Environment: LH_SPARK_MODE = local | standalone (default local), LH_PYSPARK_SPEC = pip requirement (set by bootstrap.py),
# LH_SPARK_MASTER_PORT (default 7077). Requires JDK 17+ with the jdk.incubator.vector module.
LH_COMPONENT=spark
. "$(dirname "$0")/prelude.sh"

detect_env
MODE="${LH_SPARK_MODE:-local}"
case "$MODE" in local | standalone) ;; *) fail "unknown spark mode: $MODE (use local or standalone)" ;; esac
MASTER_PORT="${LH_SPARK_MASTER_PORT:-7077}"

step "Locate Java 17 or newer"
if ! find_java; then
    if [ "$LH_OS" = "Darwin" ]; then
        fail "No JDK 17+ was found. Lakehouse never installs system packages on macOS. Install one with: brew install openjdk@17"
    fi
    if can_install_packages; then
        step "Install a JDK with sudo -n"
        pkg_install "openjdk-17-jre-headless -- java-17-openjdk-headless" || fail "installing a JDK failed (see output above)"
        find_java || fail "a JDK was installed but no JDK 17+ with jdk.incubator.vector was found"
    else
        case "$LH_PM" in
            apt) HOWTO="sudo apt-get install -y openjdk-17-jre-headless" ;;
            dnf | yum) HOWTO="sudo $LH_PM install -y java-17-openjdk-headless" ;;
            *) HOWTO="install a JDK 17 or newer with your package manager" ;;
        esac
        fail "No JDK 17+ was found and passwordless sudo is not available to install one. Run on the host as an administrator: $HOWTO  then retry."
    fi
fi
info "JAVA_HOME=$LH_JAVA_HOME (Java $LH_JAVA_MAJOR)"
export JAVA_HOME="$LH_JAVA_HOME"

ensure_uv
ensure_venv

step "Install pyspark into the worker environment"
SPEC="${LH_PYSPARK_SPEC:-pyspark}"
"$UV" pip install --python "$PY" "$SPEC" || fail "pip install failed for: $SPEC. Check that the host can reach pypi.org."
SPARK_VERSION="$("$PY" -c 'import pyspark; print(pyspark.__version__)')" || fail "pyspark cannot be imported after installation"
SPARK_HOME="$("$PY" -c 'import os, pyspark; print(os.path.dirname(pyspark.__file__))')"
export SPARK_HOME SPARK_LOCAL_IP=127.0.0.1 PYSPARK_PYTHON="$PY"
info "pyspark $SPARK_VERSION at $SPARK_HOME"

SPARK_STATE="$LH_ROOT/spark"
MASTER_URL=""
if [ "$MODE" = "standalone" ]; then
    step "Start a standalone master and worker on 127.0.0.1"
    mkdir -p "$SPARK_STATE/logs" "$SPARK_STATE/pids" "$SPARK_STATE/work"
    export SPARK_LOG_DIR="$SPARK_STATE/logs"
    # The pip package of pyspark has bin/spark-class but not sbin/start-master.sh, so the daemons are started directly.
    [ -x "$SPARK_HOME/bin/spark-class" ] || fail "$SPARK_HOME/bin/spark-class is missing from the pyspark package"
    MASTER_URL="spark://127.0.0.1:$MASTER_PORT"
    alive() { [ -f "$1" ] && kill -0 "$(cat "$1")" 2>/dev/null; }
    if alive "$SPARK_STATE/pids/master.pid" && port_in_use "$MASTER_PORT"; then
        info "master is already running on $MASTER_URL"
    else
        if port_in_use "$MASTER_PORT"; then
            fail "TCP port $MASTER_PORT on 127.0.0.1 is already in use by another process; the Spark master cannot start. Use a different spark_master_port."
        fi
        nohup "$SPARK_HOME/bin/spark-class" org.apache.spark.deploy.master.Master --host 127.0.0.1 --port "$MASTER_PORT" \
            --webui-port "$((MASTER_PORT + 1000))" > "$SPARK_STATE/logs/master.out" 2>&1 < /dev/null &
        echo $! > "$SPARK_STATE/pids/master.pid"
        for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do port_in_use "$MASTER_PORT" && break; sleep 1; done
        port_in_use "$MASTER_PORT" || { tail -n 20 "$SPARK_STATE/logs/master.out" 2>/dev/null; fail "the Spark master did not open port $MASTER_PORT; log tail above"; }
    fi
    if alive "$SPARK_STATE/pids/worker.pid"; then
        info "worker is already running"
    else
        nohup "$SPARK_HOME/bin/spark-class" org.apache.spark.deploy.worker.Worker "$MASTER_URL" --host 127.0.0.1 \
            --work-dir "$SPARK_STATE/work" --webui-port "$((MASTER_PORT + 1001))" > "$SPARK_STATE/logs/worker.out" 2>&1 < /dev/null &
        echo $! > "$SPARK_STATE/pids/worker.pid"
        sleep 2
        alive "$SPARK_STATE/pids/worker.pid" || { tail -n 20 "$SPARK_STATE/logs/worker.out" 2>/dev/null; fail "the Spark worker exited right after starting; log tail above"; }
    fi
    info "master: $MASTER_URL (log: $SPARK_STATE/logs)"
else
    MASTER_URL="local[1]"
fi

step "Verify: spark.range(5).count()"
"$PY" - "$MASTER_URL" <<'PYEOF' || fail "the Spark verification job failed (see output above)"
import sys
from pyspark.sql import SparkSession

master = sys.argv[1]
builder = SparkSession.builder.master(master).appName("lakehouse-bootstrap-check").config("spark.ui.enabled", "false").config("spark.ui.showConsoleProgress", "false")
if master.startswith("spark://"):
    builder = builder.config("spark.cores.max", "1").config("spark.driver.host", "127.0.0.1")
spark = builder.getOrCreate()
try:
    n = spark.range(5).count()
finally:
    spark.stop()
if n != 5:
    raise SystemExit(f"spark.range(5).count() returned {n}")
print("    spark.range(5).count() = 5")
PYEOF

fact spark.version "$SPARK_VERSION"
fact spark.mode "$MODE"
fact spark.path "$SPARK_HOME"
fact spark.java_home "$LH_JAVA_HOME"
fact spark.master "$MASTER_URL"
fact spark.master_port "$MASTER_PORT"
ok
