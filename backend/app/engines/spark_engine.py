# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Apache Spark with Delta Lake in local mode (pyspark + delta-spark).

Tables are Delta by default (spark.sql.sources.default=delta). Table metadata lives in an embedded Derby Hive
metastore and data under backend/data/spark/warehouse, so both survive restarts. Derby admits one JVM at a time,
so another process, for example a dbt run using the session method, cannot use the same metastore while this
engine's session is running; stop the engine first.

Requires: Java 17 or newer that includes the jdk.incubator.vector module (pyspark 4.x passes --add-modules for it).
"""
import importlib.util
from importlib import metadata
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from app import diagnostics, workers
from app.engines import EngineError, QueryResult, register
from app.engines._util import json_safe
from app.engines.admin import Health
from app.paths import data_dir
from app.stores import compute

DATA_ROOT = data_dir("spark")
WAREHOUSE_DIR = DATA_ROOT / "warehouse"
METASTORE_DIR = DATA_ROOT / "metastore"
IVY_DIR = DATA_ROOT / "ivy"
IVY_SETTINGS = DATA_ROOT / "ivysettings.xml"

# Resolve jars from Maven Central only. Spark's default settings also read ~/.m2, where a pom without its jar
# makes dependency download fail.
IVY_SETTINGS_XML = """<ivysettings>
  <settings defaultResolver="central"/>
  <resolvers><ibiblio name="central" m2compatible="true"/></resolvers>
</ivysettings>
"""

FIELDS = [
    {"key": "master", "label": "Master", "type": "string", "help": "Local mode only, for example local[*] or local[4]."},
    {"key": "driver_memory", "label": "Driver memory", "type": "string", "help": "For example 2g or 4g. Applied when the session starts."},
    {"key": "shuffle_partitions", "label": "Shuffle partitions", "type": "int", "help": "spark.sql.shuffle.partitions. Small values suit local data."},
]
DEFAULTS = {"master": "local[*]", "driver_memory": "2g", "shuffle_partitions": 8}

_session_lock = threading.Lock()
_session: Any = None
_java_home: str | None = None
_java_checked = False


def _has_vector_module(java_home: str) -> bool:
    java = Path(java_home) / "bin" / "java"
    if not java.exists():
        return False
    try:
        out = subprocess.run([str(java), "--list-modules"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "jdk.incubator.vector" in out


def _find_java_home() -> str | None:
    global _java_home, _java_checked
    if _java_checked:
        return _java_home
    candidates: list[str] = []
    if os.environ.get("JAVA_HOME"):
        candidates.append(os.environ["JAVA_HOME"])
    which = shutil.which("java")
    if which:
        candidates.append(str(Path(which).resolve().parents[1]))
    for pat in ("/Library/Java/JavaVirtualMachines/*/Contents/Home", "/usr/lib/jvm/*"):
        candidates += [str(p) for p in sorted(Path("/").glob(pat.lstrip("/")), reverse=True)]
    _java_home = next((c for c in dict.fromkeys(candidates) if _has_vector_module(c)), None)
    _java_checked = True
    return _java_home


def _prerequisite_error() -> str | None:
    if importlib.util.find_spec("pyspark") is None or importlib.util.find_spec("delta") is None:
        return "Python packages pyspark and delta-spark are not installed. Run: uv add pyspark delta-spark"
    if _find_java_home() is None:
        return ("Java 17 or newer with the jdk.incubator.vector module was not found. Install a JDK, for example "
                "brew install --cask temurin@17, or set JAVA_HOME to one.")
    return None


def _delta_package() -> str:
    """Maven coordinate that delta-spark's own helper would add for the installed pyspark and delta-spark."""
    spark_minor = ".".join(metadata.version("pyspark").split(".")[:2])
    return f"io.delta:delta-spark_{spark_minor}_2.13:{metadata.version('delta-spark')}"


def _clean(msg: str) -> str:
    msg = re.sub(r"\s*JVM stacktrace:.*", "", msg, flags=re.S)
    msg = re.sub(r"\n'[A-Z][\s\S]*$", "", msg)  # unresolved logical plan appended to analysis errors
    return msg.strip()


def _split_statements(sql: str) -> list[str]:
    """Split on semicolons outside quotes and comments. spark.sql runs one statement at a time."""
    out: list[str] = []
    buf: list[str] = []
    i, n = 0, len(sql)
    quote = ""
    while i < n:
        ch, nxt = sql[i], sql[i + 1] if i + 1 < n else ""
        if quote:
            buf.append(ch)
            if ch == "\\" and quote != "`":
                buf.append(nxt)
                i += 1
            elif ch == quote:
                quote = ""
        elif ch in "'\"`":
            quote = ch
            buf.append(ch)
        elif ch == "-" and nxt == "-":
            end = sql.find("\n", i)
            end = n if end < 0 else end
            buf.append(sql[i:end])
            i = end - 1
        elif ch == "/" and nxt == "*":
            end = sql.find("*/", i + 2)
            end = n if end < 0 else end + 2
            buf.append(sql[i:end])
            i = end - 1
        elif ch == ";":
            out.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    out.append("".join(buf))
    return [s.strip() for s in out if s.strip()]


class SparkEngine:
    name = "spark"
    kind = "spark"
    label = "Apache Spark with Delta Lake"
    description = "Local-mode Spark SQL. Tables are Delta by default, with a persistent metastore."
    can_lifecycle = True
    fields = FIELDS

    # ----- config -----

    def _cfg(self) -> dict[str, Any]:
        return {**DEFAULTS, **(compute.get_engine_config(self.name) or {})}

    def get_config(self) -> dict[str, Any]:
        return {**self._cfg(), "warehouse_dir": str(WAREHOUSE_DIR)}

    def _validated(self, patch: dict[str, Any]) -> dict[str, Any]:
        cfg = {**self._cfg(), **{k: v for k, v in patch.items() if k in DEFAULTS}}
        if not isinstance(cfg["master"], str) or not re.fullmatch(r"local(\[(\*|\d+)(,\d+)?\])?", cfg["master"].strip()):
            raise EngineError("master must be local, local[N] or local[*]; this engine runs in local mode only")
        cfg["master"] = cfg["master"].strip()
        if not isinstance(cfg["driver_memory"], str) or not re.fullmatch(r"\d+[mMgG]", cfg["driver_memory"].strip()):
            raise EngineError("driver memory must look like 512m or 2g")
        cfg["driver_memory"] = cfg["driver_memory"].strip()
        sp = cfg["shuffle_partitions"]
        if isinstance(sp, bool) or not isinstance(sp, int) or not 1 <= sp <= 2000:
            raise EngineError("shuffle partitions must be a whole number between 1 and 2000")
        return cfg

    def configure(self, patch: dict[str, Any]) -> None:
        compute.save_engine_config(self.name, self._validated(patch))
        self.stop()  # settings apply when the next session starts

    # ----- session -----

    def _spark(self) -> Any:
        global _session
        with _session_lock:
            if _session is not None:
                return _session
            workers.require_primary("the Spark session")
            err = _prerequisite_error()
            if err:
                raise EngineError(err)
            cfg = self._cfg()
            os.environ["JAVA_HOME"] = _find_java_home()  # type: ignore[assignment]
            for d in (WAREHOUSE_DIR, METASTORE_DIR.parent, IVY_DIR):
                d.mkdir(parents=True, exist_ok=True)
            IVY_SETTINGS.write_text(IVY_SETTINGS_XML)
            from delta import configure_spark_with_delta_pip
            from pyspark.sql import SparkSession
            builder = (
                SparkSession.builder.master(cfg["master"]).appName("lakehouse-studio")
                .config("spark.driver.memory", cfg["driver_memory"])
                .config("spark.driver.host", "127.0.0.1").config("spark.driver.bindAddress", "127.0.0.1")
                .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
                .config("spark.sql.catalog.spark_catalog", "org.apache.spark.sql.delta.catalog.DeltaCatalog")
                .config("spark.sql.sources.default", "delta")
                .config("spark.sql.warehouse.dir", str(WAREHOUSE_DIR))
                .config("spark.hadoop.javax.jdo.option.ConnectionURL", f"jdbc:derby:;databaseName={METASTORE_DIR};create=true")
                .config("spark.sql.shuffle.partitions", str(cfg["shuffle_partitions"]))
                .config("spark.databricks.delta.snapshotPartitions", "2")
                .config("spark.sql.session.timeZone", "UTC")
                .config("spark.jars.ivySettings", str(IVY_SETTINGS)).config("spark.jars.ivy", str(IVY_DIR))
                .config("spark.ui.enabled", "false").config("spark.ui.showConsoleProgress", "false")
                .enableHiveSupport()
            )
            try:
                _session = configure_spark_with_delta_pip(builder).getOrCreate()
                _session.sparkContext.setLogLevel("ERROR")
                diagnostics.succeeded("sidecar:spark", "sidecar:spark")
            except Exception as e:  # pyspark raises PySparkRuntimeError, py4j errors and OSError depending on the failure
                diagnostics.capture("background", e, source="sidecar:spark", group="sidecar:spark", context={"stage": "start"})
                raise EngineError(f"could not start Spark: {_clean(str(e))}") from e
            return _session

    # ----- Engine protocol -----

    def execute(self, statement: str, row_limit: int = 1000) -> QueryResult:
        spark = self._spark()
        statements = _split_statements(statement)
        if not statements:
            return QueryResult([], [], False)
        from py4j.protocol import Py4JError
        from pyspark.errors import PySparkException
        try:
            for stmt in statements[:-1]:
                spark.sql(stmt)
            df = spark.sql(statements[-1])
            if not df.columns:
                return QueryResult([], [], False)
            rows = df.limit(row_limit + 1).collect()
        except (PySparkException, Py4JError) as e:
            raise EngineError(_clean(str(e))) from e
        return QueryResult(list(df.columns), [[json_safe(v) for v in r] for r in rows[:row_limit]], len(rows) > row_limit)

    def schemas(self) -> list[dict[str, str]]:
        return [{"catalog": "spark_catalog", "schema": d.name} for d in self._spark().catalog.listDatabases()]

    def tables(self, schema: str) -> list[dict[str, str]]:
        spark = self._spark()
        if schema not in {d.name for d in spark.catalog.listDatabases()}:
            return []
        return [{"name": t.name, "type": "VIEW" if t.tableType == "VIEW" else "BASE TABLE"}
                for t in sorted(spark.catalog.listTables(schema), key=lambda t: t.name)]

    def columns(self, schema: str, table: str) -> list[dict[str, str]]:
        from pyspark.errors import PySparkException
        try:
            cols = self._spark().catalog.listColumns(table, schema)
        except PySparkException as e:
            raise EngineError(_clean(str(e))) from e
        return [{"name": c.name, "type": c.dataType} for c in cols]

    # ----- admin -----

    def health(self) -> Health:
        err = _prerequisite_error()
        if err:
            return {"status": "unavailable", "detail": err, "version": None, "latency_ms": None}
        if _session is None:
            return {"status": "stopped", "version": None, "latency_ms": None,
                    "detail": "Session not started. It starts on the first query, which takes several seconds."}
        t0 = time.perf_counter()
        try:
            _session.sql("select 1").collect()
        except Exception as e:  # a dead JVM surfaces as various py4j/pyspark errors
            return {"status": "unreachable", "detail": _clean(str(e)), "version": None, "latency_ms": None}
        cfg = self._cfg()
        return {"status": "ready", "detail": f"{cfg['master']}, Delta Lake enabled", "version": f"Spark {_session.version}",
                "latency_ms": round((time.perf_counter() - t0) * 1000)}

    def test(self, patch: dict[str, Any]) -> Health:
        self._validated(patch)
        return self.health()

    def is_ready(self) -> bool:
        return _session is not None

    def start(self) -> None:
        self._spark()

    def stop(self) -> None:
        global _session
        with _session_lock:
            if _session is not None:
                _session.stop()
                _session = None

    def dbt_profile(self) -> str:
        c = self._cfg()
        return ("lakehouse:\n  outputs:\n    spark:\n      type: spark\n      method: session\n"
                "      schema: analytics\n      host: NA\n      threads: 1\n"
                "      server_side_parameters:\n"
                f"        \"spark.jars.packages\": \"{_delta_package()}\"\n"
                f"        \"spark.jars.ivySettings\": \"{IVY_SETTINGS}\"\n"
                f"        \"spark.jars.ivy\": \"{IVY_DIR}\"\n"
                "        \"spark.sql.extensions\": \"io.delta.sql.DeltaSparkSessionExtension\"\n"
                "        \"spark.sql.catalog.spark_catalog\": \"org.apache.spark.sql.delta.catalog.DeltaCatalog\"\n"
                "        \"spark.sql.sources.default\": \"delta\"\n"
                f"        \"spark.sql.warehouse.dir\": \"{WAREHOUSE_DIR}\"\n"
                f"        \"spark.hadoop.javax.jdo.option.ConnectionURL\": \"jdbc:derby:;databaseName={METASTORE_DIR};create=true\"\n"
                f"        \"spark.sql.shuffle.partitions\": \"{c['shuffle_partitions']}\"\n")


register("spark", SparkEngine())
