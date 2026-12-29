#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check of the Marketplace install of a shared table: it never loads the table into memory and it has a size limit. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_marketplace_install.py

Runs the real app in-process (FastAPI TestClient, API tokens, LAKEHOUSE_AUTH=enabled) against a throwaway LAKEHOUSE_HOME and a stub Delta Sharing provider on 127.0.0.1 that
serves generated parquet files (several million rows) and, where a case needs it, lies about their size, stalls or drops the connection. What it pins (Delta Sharing protocol,
"Read Data from a Table": file `size` and `stats.numRecords`, `limitHint` is a best-effort hint; Databricks mounts a share without copying it, this workspace copies):

  limit      over the size or row ceiling (LAKEHOUSE_MAX_INSTALL_MB, LAKEHOUSE_MAX_INSTALL_ROWS) the install is refused with 413 BEFORE any file is requested, and the message names the
             size, the ceiling and how to fit (row_limit or the settings); an explicit row_limit still means a cap that truncates and counts only the files that hold those rows
  streaming  a within-limit install of a multi-million row table keeps the Arrow and process memory far below the size of the data
  lying      a provider that reports less than it sends is cut off at the ceiling (bytes and rows), not at what it said, and nothing is written
  atomic     a failed install (dropped connection, missing file) keeps the previous table and leaves no new table and no staging folder behind
  concurrent a second install or refresh into a target that is being installed is 409 and downloads nothing; a different target is not blocked
  idempotent create twice is 409 the second time; replace and refresh twice leave one table and one install row
  shape      partition columns, columns a file lacks and an empty table come through; open datasets obey the row ceiling
  delta      a table served in the Delta response format (read by the delta-kernel library) is streamed, row_limit and the ceilings apply to it too
  access     a Viewer is refused before anything is requested; a provider is known to its adder and administrators only
"""
import atexit
import json
import os
import re
import resource
import shutil
import sys
import tempfile
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HOME = tempfile.mkdtemp(prefix="lh-marketinstall-")
atexit.register(shutil.rmtree, HOME, True)
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "LAKEHOUSE_IDENTITY_DB", "LAKEHOUSE_MAX_INSTALL_MB", "LAKEHOUSE_MAX_INSTALL_ROWS"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["LAKEHOUSE_FETCH_ALLOW_HOSTS"] = "127.0.0.1"  # the stub provider runs on this machine
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import duckdb  # noqa: E402
import numpy as np  # noqa: E402
import pyarrow as pa  # noqa: E402
import pyarrow.parquet as pq  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.paths import data_dir  # noqa: E402
from app.routers import marketplace  # noqa: E402
from app.stores import marketplace as market_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []
MB = 1024 * 1024
BIG_FILES, BIG_FILE_ROWS = 3, 2_000_000  # 6 million rows in three files
CHUNK = 250_000


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


# ---------------------------------------------------------------- data

POOL = np.array([f"label-{i:05d}-{'x' * 16}" for i in range(5000)])


def write_big(path: Path, rows: int, offset: int = 0) -> None:
    """A parquet file of `rows` rows written a chunk at a time (so generating it does not hold it either): id, x, label."""
    rng = np.random.default_rng(offset or 1)
    schema = pa.schema([("id", pa.int64()), ("x", pa.float64()), ("label", pa.string())])
    with pq.ParquetWriter(path, schema) as writer:
        for start in range(0, rows, CHUNK):
            n = min(CHUNK, rows - start)
            writer.write_table(pa.table({"id": np.arange(offset + start, offset + start + n, dtype=np.int64), "x": rng.random(n),
                                         "label": pa.array(POOL[rng.integers(0, len(POOL), n)])}, schema=schema))


def write_constant(path: Path, rows: int) -> None:
    """Many rows in very few bytes: the rows ceiling is reached long before the bytes ceiling."""
    schema = pa.schema([("id", pa.int64()), ("x", pa.float64()), ("label", pa.string())])
    with pq.ParquetWriter(path, schema) as writer:
        for start in range(0, rows, CHUNK):
            n = min(CHUNK, rows - start)
            writer.write_table(pa.table({"id": np.zeros(n, dtype=np.int64), "x": np.zeros(n), "label": pa.array(["same"] * n)}, schema=schema))


def schema_json(fields: list[tuple[str, str]]) -> str:
    return json.dumps({"type": "struct", "fields": [{"name": n, "type": t, "nullable": True, "metadata": {}} for n, t in fields]})


BASE_FIELDS = [("id", "long"), ("x", "double"), ("label", "string")]


# ---------------------------------------------------------------- stub Delta Sharing provider

class Stub:
    """A Delta Sharing server. `tables[name]` = {"files": [{"name","path","size","rows","partition"}], "fields": [...], "partitions": [...],
    "cut_after": bytes, "gate": bool, "missing": bool}. `size` and `rows` are what the listing CLAIMS, whatever the file really is."""

    def __init__(self) -> None:
        self.tables: dict[str, dict[str, Any]] = {}
        self.gets: Counter[str] = Counter()
        self.sent: Counter[str] = Counter()
        self.started = threading.Event()
        self.release = threading.Event()
        stub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a: Any) -> None:
                return

            def _body(self, lines: list[dict[str, Any]], headers: dict[str, str]) -> None:
                data = "".join(json.dumps(x) + "\n" for x in lines).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def _url(self, table: str, f: dict[str, Any]) -> str:
                return f"http://127.0.0.1:{stub.port}/files/{table}/{f['name']}"

            def do_GET(self) -> None:
                if self.path.startswith("/files/"):
                    return self._file()
                m = re.match(r"^/delta-sharing/shares/[^/]+/schemas/[^/]+/tables/([^/]+)/metadata$", self.path)
                spec = stub.tables.get(m.group(1)) if m else None
                if spec is None:
                    return self._missing()
                headers = {"delta-table-version": "1"}
                self._body([{"protocol": {"minReaderVersion": 1}}, {"metaData": stub.metadata(spec)}], headers)

            def do_POST(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                m = re.match(r"^/delta-sharing/shares/[^/]+/schemas/[^/]+/tables/([^/]+)/query$", self.path)
                spec = stub.tables.get(m.group(1)) if m else None
                if spec is None:
                    return self._missing()
                table = m.group(1)
                lines = [{"protocol": {"minReaderVersion": 1}}, {"metaData": stub.metadata(spec)}]
                for f in spec["files"]:
                    lines.append({"file": {"url": self._url(table, f), "id": f["name"], "partitionValues": f.get("partition", {}), "size": f["size"],
                                           "stats": json.dumps({"numRecords": f["rows"]})}})
                self._body(lines, {"delta-table-version": "1"})

            def _missing(self) -> None:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _file(self) -> None:
                _, _, table, name = self.path.split("/", 3)
                spec = stub.tables.get(table)
                f = next((x for x in spec["files"] if x["name"] == name), None) if spec else None
                if f is None or spec.get("missing"):
                    return self._missing()
                stub.gets[table] += 1
                if spec.get("gate"):
                    stub.started.set()
                    stub.release.wait(30)
                size = os.path.getsize(f["path"])
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(size))
                self.end_headers()
                cut = spec.get("cut_after")
                try:
                    with open(f["path"], "rb") as src:
                        while chunk := src.read(64 * 1024):
                            if cut is not None and stub.sent[table] >= cut:
                                self.close_connection = True
                                return
                            self.wfile.write(chunk)
                            stub.sent[table] += len(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    self.close_connection = True

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @staticmethod
    def metadata(spec: dict[str, Any]) -> dict[str, Any]:
        return {"id": "stub", "format": {"provider": "parquet"}, "schemaString": schema_json(spec.get("fields", BASE_FIELDS)), "partitionColumns": spec.get("partitions", [])}

    def add(self, name: str, files: list[dict[str, Any]], **spec: Any) -> None:
        self.tables[name] = {"files": files, **spec}

    def file(self, name: str, path: Path, *, rows: int | None = None, size: int | None = None, partition: dict[str, str] | None = None) -> dict[str, Any]:
        real_rows = pq.ParquetFile(path).metadata.num_rows
        return {"name": name, "path": str(path), "size": os.path.getsize(path) if size is None else size, "rows": real_rows if rows is None else rows, "partition": partition or {}}

    def stop(self) -> None:
        self.release.set()
        self.httpd.shutdown()


# ---------------------------------------------------------------- the app

def headers_for(p: dict) -> dict[str, str]:
    return {"Authorization": "Bearer " + settings_store.create_token(p["id"], creator=p, comment="marketplace install check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]}


def person(username: str, role: str) -> tuple[dict[str, str], dict]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    principal = settings_store.create_principal("user", username, username, [role_id], [])
    return headers_for(principal), principal


class World:
    def __init__(self, client: TestClient, stub: Stub) -> None:
        self.c, self.stub = client, stub
        settings_store.update_token_policy({"allow_admin_scopes": True})
        self.owner = headers_for(settings_store.owner())
        self.eve, self.eve_p = person("eve@example.com", "Editor")
        self.vic, self.vic_p = person("vic@example.com", "Viewer")
        for fqn, privileges in ((marketplace.CATALOG, ["USE CATALOG", "CREATE SCHEMA"]), (f"{marketplace.CATALOG}.main", ["USE SCHEMA", "CREATE TABLE"])):
            r = client.post("/api/catalog/grants", headers=self.owner, json={"fqn": fqn, "principals": ["eve@example.com"], "privileges": privileges})
            assert r.status_code == 200, r.text
        self.pid = self.provider("check provider", settings_store.owner()["username"])
        self.eve_pid = self.provider("eve provider", "eve@example.com")
        self.staging = data_dir("marketplace", "staging")

    def provider(self, name: str, added_by: str) -> str:
        profile = {"shareCredentialsVersion": 1, "endpoint": f"http://127.0.0.1:{self.stub.port}/delta-sharing", "bearerToken": f"token-for-{name}-check"}
        pid = market_store.new_provider_id()
        market_store.write_profile(pid, profile)
        market_store.add_provider(pid, name, profile["endpoint"], "bearer_token", None, added_by)
        return pid

    def install(self, table: str, target: str, *, who: dict[str, str] | None = None, pid: str | None = None, mode: str = "create", row_limit: int | None = None,
                client: TestClient | None = None) -> Any:
        body: dict[str, Any] = {"share": "s", "schema": "sc", "table": table, "target_schema": "main", "target_table": target, "mode": mode}
        if row_limit:
            body["row_limit"] = row_limit
        return (client or self.c).post(f"/api/marketplace/providers/{pid or self.pid}/install", headers=who or self.owner, json=body)

    def scalar(self, statement: str) -> Any:
        r = self.c.post("/api/sql/execute", headers=self.owner, json={"statement": statement})
        return r.json()["rows"][0][0] if r.status_code == 200 and r.json()["rows"] else None

    def rows(self, target: str) -> Any:
        return self.scalar(f"select count(*) from {marketplace.CATALOG}.main.{target}")

    def exists(self, target: str) -> bool:
        return self.scalar(f"select count(*) from information_schema.tables where table_schema = 'main' and table_name = '{target}'") == 1

    def installs(self, target: str) -> int:
        return len([i for i in market_store.list_installed() if i["local_schema"] == "main" and i["local_table"] == target])

    def clean_staging(self) -> bool:
        return not list(self.staging.glob("install-*"))

    def downloads(self) -> int:
        return sum(self.stub.gets.values())


# ---------------------------------------------------------------- checks

def stage_data(w: World, folder: Path) -> None:
    stub = w.stub
    big = []
    for n in range(BIG_FILES):
        path = folder / f"big{n}.parquet"
        write_big(path, BIG_FILE_ROWS, n * BIG_FILE_ROWS)
        big.append(stub.file(f"big{n}.parquet", path))
    stub.add("big", big)
    decoded = BIG_FILES * BIG_FILE_ROWS * (8 + 8 + len(POOL[0]) + 4)  # int64, double, the string and its offset, as Arrow holds them (pandas holds more)
    print(f"data: {BIG_FILES * BIG_FILE_ROWS:,} rows, {sum(f['size'] for f in big) / MB:,.0f} MB on the wire, {decoded / MB:,.0f} MB decoded in memory")
    w.big_decoded = decoded

    one = folder / "one.parquet"
    write_big(one, 50)
    stub.add("small", [stub.file("one.parquet", one)])
    stub.add("huge", [stub.file("huge.parquet", one, size=10 * 1024 * MB, rows=50)])  # claims 10 GB
    stub.add("manyrows", [stub.file("manyrows.parquet", one, size=1000, rows=80_000_000)])  # claims 80 million rows in 1 KB
    write_constant(folder / "constant.parquet", 3_000_000)
    stub.add("liar_rows", [stub.file("liar_rows.parquet", folder / "constant.parquet", size=1000, rows=10)])
    stub.add("liar_bytes", [stub.file("liar_bytes.parquet", folder / "big0.parquet", size=1024, rows=10)])  # a 1 KB file that is really tens of MB
    stub.add("slow", [stub.file("one.parquet", one)], gate=True)
    stub.add("broken", [stub.file("one.parquet", folder / "big0.parquet")], cut_after=1 * MB)
    stub.add("gone", [stub.file("one.parquet", one)], missing=True)
    stub.add("empty", [], fields=BASE_FIELDS)

    parted_a, parted_b = folder / "pa.parquet", folder / "pb.parquet"
    pq.write_table(pa.table({"id": pa.array([1, 2], pa.int64()), "label": ["a", "b"]}), parted_a)  # no region column: it is the partition value; no x either
    pq.write_table(pa.table({"label": ["c"], "id": pa.array([3], pa.int64()), "x": [0.5]}), parted_b)  # another column order
    stub.add("parts", [stub.file("pa.parquet", parted_a, partition={"region": "eu"}), stub.file("pb.parquet", parted_b, partition={"region": ""})],
             fields=[("id", "long"), ("x", "double"), ("label", "string"), ("region", "string")], partitions=["region"])


def limit_checks(w: World) -> None:
    before = w.downloads()
    r = w.install("huge", "t_huge")
    detail = r.json().get("detail", "") if r.status_code != 200 else ""
    check("a table that reports 10 GB is refused with 413", r.status_code == 413, f"{r.status_code} {r.text[:200]}")
    check("... naming its size, the ceiling and the settings that raise it", all(s in detail for s in ("10,240.0 MB", "2,048 MB", "50,000,000 rows", "LAKEHOUSE_MAX_INSTALL_MB", "row_limit")), detail)
    check("... before any file is requested", w.downloads() == before)
    check("... and writes nothing: no table, no install row, no staging folder", not w.exists("t_huge") and w.installs("t_huge") == 0 and w.clean_staging())
    r = w.install("manyrows", "t_rows")
    check("a table that reports 80 million rows is refused with 413 naming the rows", r.status_code == 413 and "80,000,000 rows" in r.text and w.downloads() == before, r.text[:200])
    r = w.install("huge", "t_huge", row_limit=100)
    check("row_limit does not hide one file that is over the ceiling (413, and the advice is to lower it or raise the setting)",
          r.status_code == 413 and "Lower row_limit" in r.text and w.downloads() == before, r.text[:200])
    os.environ["LAKEHOUSE_MAX_INSTALL_MB"] = "20000"
    try:
        r = w.install("huge", "t_huge", row_limit=100)
        check("raising LAKEHOUSE_MAX_INSTALL_MB lets it through, and row_limit still truncates (the real file has 50 rows)", r.status_code == 200 and w.rows("t_huge") == 50, r.text[:200])
    finally:
        del os.environ["LAKEHOUSE_MAX_INSTALL_MB"]
    check("the refusal is a JSON detail the interface shows as it is", isinstance(w.install("huge", "t_huge2").json().get("detail"), str))
    os.environ["LAKEHOUSE_MAX_INSTALL_MB"] = "64"  # the table is about 100 MB, one file about 35 MB
    try:
        before = w.downloads()
        r = w.install("big", "t_big_small_limit")
        check("a lower LAKEHOUSE_MAX_INSTALL_MB applies to the next install (413 for the 100 MB table)", r.status_code == 413 and "64 MB" in r.text and w.downloads() == before, r.text[:200])
        r = w.install("big", "t_big_limited", row_limit=1000)
        files = w.stub.gets["big"]
        check("... but row_limit 1000 needs only the first file, which fits (200, 1000 rows, one file requested)", r.status_code == 200 and w.rows("t_big_limited") == 1000 and files == 1, f"{r.status_code} {r.text[:160]} files={files}")
    finally:
        del os.environ["LAKEHOUSE_MAX_INSTALL_MB"]
    os.environ["LAKEHOUSE_MAX_INSTALL_ROWS"] = "1000000"
    try:
        r = w.install("big", "t_big_rows")
        check("a rows ceiling applies the same way (6 million rows over 1,000,000: 413)", r.status_code == 413 and "1,000,000 rows" in r.text, r.text[:200])
        r = w.install("big", "t_big_rows", row_limit=500_000)
        check("... and row_limit 500,000 fits it", r.status_code == 200 and w.rows("t_big_rows") == 500_000, f"{r.status_code} {r.text[:160]}")
    finally:
        del os.environ["LAKEHOUSE_MAX_INSTALL_ROWS"]
    check("none of the refusals left a staging folder", w.clean_staging())
    from app.limits import install_limits

    os.environ.update(LAKEHOUSE_MAX_INSTALL_MB="lots", LAKEHOUSE_MAX_INSTALL_ROWS="many")
    try:
        check("a setting that is not a number falls back to the default", install_limits() == (2048 * MB, 50_000_000), str(install_limits()))
    finally:
        del os.environ["LAKEHOUSE_MAX_INSTALL_MB"], os.environ["LAKEHOUSE_MAX_INSTALL_ROWS"]


def streaming_checks(w: World) -> None:
    import tracemalloc

    pool = pa.default_memory_pool()
    rss_before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    rss_unit = 1 if sys.platform == "darwin" else 1024
    arrow_before = pool.max_memory()
    tracemalloc.start()
    phases: dict[str, int] = {}

    def timed(fn: Any, label: str) -> Any:
        def run(*a: Any, **k: Any) -> Any:
            try:
                return fn(*a, **k)
            finally:
                phases[label] = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - rss_before) * rss_unit
        return run

    real_stage, real_write = marketplace._stage_share, marketplace._write_warehouse_table
    marketplace._stage_share, marketplace._write_warehouse_table = timed(real_stage, "staging"), timed(real_write, "load")  # type: ignore[assignment]
    try:
        r = w.install("big", "t_big")
    finally:
        marketplace._stage_share, marketplace._write_warehouse_table = real_stage, real_write  # type: ignore[assignment]
    python_peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    rss_growth = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - rss_before) * rss_unit
    arrow_peak = pool.max_memory()
    total = BIG_FILES * BIG_FILE_ROWS
    check("a 6 million row table installs within the default limits (200)", r.status_code == 200 and r.json()["rows"] == total, f"{r.status_code} {r.text[:200]}")
    check("... every row arrived", w.rows("t_big") == total and w.scalar(f"select sum(id) from {marketplace.CATALOG}.main.t_big") == total * (total - 1) // 2)
    print(f"memory: arrow pool peak {arrow_peak / MB:,.0f} MB (before {arrow_before / MB:,.0f}), python peak {python_peak / MB:,.0f} MB, process peak grew {rss_growth / MB:,.0f} MB; "
          f"data {w.big_decoded / MB:,.0f} MB decoded")
    check("... Arrow never held more than a fifth of the data at once", arrow_peak < w.big_decoded / 5, f"{arrow_peak / MB:,.0f} MB of {w.big_decoded / MB:,.0f} MB")
    check("... and Python never held more than a fifth of the data at once", python_peak < w.big_decoded / 5, f"{python_peak / MB:,.0f} MB")
    print(f"process peak after staging +{phases['staging'] / MB:,.0f} MB, after DuckDB loaded the file +{phases['load'] / MB:,.0f} MB")
    check("... the process peak after downloading and staging grew by less than a fifth of the data", phases["staging"] < w.big_decoded / 5, f"{phases['staging'] / MB:,.0f} MB")
    check("... the staging folder is gone", w.clean_staging())
    check("... one install row records it", w.installs("t_big") == 1)


def idempotence_checks(w: World) -> None:
    first = w.install("small", "t_twice")
    second = w.install("small", "t_twice")
    check("create twice: 200 then 409 and one table", first.status_code == 200 and second.status_code == 409 and w.rows("t_twice") == 50 and w.installs("t_twice") == 1, f"{first.status_code} {second.status_code}")
    replaced = [w.install("small", "t_twice", mode="replace").status_code for _ in range(2)]
    check("replace twice: 200 and 200, still 50 rows and one install row", replaced == [200, 200] and w.rows("t_twice") == 50 and w.installs("t_twice") == 1, str(replaced))
    install_id = first.json()["id"]
    refreshed = [w.c.post(f"/api/marketplace/installed/{install_id}/refresh", headers=w.owner).status_code for _ in range(2)]
    check("refresh twice: 200 and 200 with the same rows", refreshed == [200, 200] and w.rows("t_twice") == 50, str(refreshed))
    limited = w.install("small", "t_limited", row_limit=10)
    bigger = w.install("small", "t_all", row_limit=1000)
    check("row_limit 10 copies 10 rows; a row_limit above the table copies all 50", limited.status_code == 200 and w.rows("t_limited") == 10 and bigger.status_code == 200 and w.rows("t_all") == 50, f"{limited.text[:120]}")
    refresh_limited = w.c.post(f"/api/marketplace/installed/{limited.json()['id']}/refresh", headers=w.owner)
    check("a refresh keeps the row_limit it was installed with", refresh_limited.status_code == 200 and w.rows("t_limited") == 10)
    check("no staging folder is left", w.clean_staging())


def lying_checks(w: World) -> None:
    os.environ["LAKEHOUSE_MAX_INSTALL_MB"] = "10"
    try:
        before = w.stub.sent["liar_bytes"]
        r = w.install("liar_bytes", "t_liar")
        sent = w.stub.sent["liar_bytes"] - before
        check("a provider that reports 1 KB and sends tens of MB is cut off at the ceiling (413)", r.status_code == 413 and "grew past" in r.text and "10 MB" in r.text, f"{r.status_code} {r.text[:200]}")
        check("... it was not read to the end (the ceiling plus what the socket had buffered)", sent < 10 * MB + 12 * MB, f"{sent / MB:,.1f} MB sent")
        check("... and nothing was written", not w.exists("t_liar") and w.installs("t_liar") == 0 and w.clean_staging())
    finally:
        del os.environ["LAKEHOUSE_MAX_INSTALL_MB"]
    os.environ["LAKEHOUSE_MAX_INSTALL_ROWS"] = "500000"
    try:
        r = w.install("liar_rows", "t_liar_rows")
        check("a provider that reports 10 rows and sends 3 million is cut off at the row ceiling (413)", r.status_code == 413 and "grew past" in r.text and "500,000 rows" in r.text, f"{r.status_code} {r.text[:200]}")
        check("... and nothing was written", not w.exists("t_liar_rows") and w.clean_staging())
        r = w.install("liar_rows", "t_liar_rows", row_limit=1000)
        check("... a row_limit under the ceiling stops reading first and installs (200, 1000 rows)", r.status_code == 200 and w.rows("t_liar_rows") == 1000, f"{r.status_code} {r.text[:160]}")
    finally:
        del os.environ["LAKEHOUSE_MAX_INSTALL_ROWS"]


def failure_checks(w: World) -> None:
    kept = w.install("small", "t_keep")
    check("setup: a table to keep", kept.status_code == 200 and w.rows("t_keep") == 50)
    for broken, label in (("broken", "the connection drops half way through a file"), ("gone", "a file is gone (404)")):
        r = w.install(broken, "t_keep", mode="replace")
        check(f"replace when {label}: 502 with the reason", r.status_code == 502 and "Could not read the shared table" in r.text, f"{r.status_code} {r.text[:200]}")
        check("... the previous table is untouched (50 rows)", w.rows("t_keep") == 50 and w.installs("t_keep") == 1)
        r = w.install(broken, f"t_new_{broken}")
        check(f"create when {label}: 502, no table, no install row", r.status_code == 502 and not w.exists(f"t_new_{broken}") and w.installs(f"t_new_{broken}") == 0, f"{r.status_code} {r.text[:120]}")
        check("... no staging folder is left", w.clean_staging())
    install_id = kept.json()["id"]
    os.environ["LAKEHOUSE_MAX_INSTALL_ROWS"] = "10"
    try:
        gets = w.downloads()
        r = w.c.post(f"/api/marketplace/installed/{install_id}/refresh", headers=w.owner)
        check("a refresh of a table that is now over the ceiling is 413, before any download, and keeps the table (50 rows)",
              r.status_code == 413 and "10 rows" in r.text and w.downloads() == gets and w.rows("t_keep") == 50, f"{r.status_code} {r.text[:160]}")
    finally:
        del os.environ["LAKEHOUSE_MAX_INSTALL_ROWS"]
    bad = w.install("small", "t_keep", mode="replace", pid="no-such-provider")
    check("an unknown provider is 404 and the table is untouched", bad.status_code == 404 and w.rows("t_keep") == 50)
    original = marketplace.write_access.create_table

    def deny(*a: Any, **k: Any) -> None:
        raise marketplace.HTTPException(403, "denied for the check")

    marketplace.write_access.create_table = deny  # type: ignore[assignment]  # the person lost the right while the files were downloading
    try:
        r = w.c.post(f"/api/marketplace/installed/{install_id}/refresh", headers=w.owner)
    finally:
        marketplace.write_access.create_table = original  # type: ignore[assignment]
    check("a refusal at the final write leaves the table and no staging folder", r.status_code == 403 and w.rows("t_keep") == 50 and w.clean_staging(), f"{r.status_code} {r.text[:120]}")


def concurrency_checks(w: World) -> None:
    stub = w.stub
    stub.started.clear()
    stub.release.clear()
    result: dict[str, Any] = {}
    worker = threading.Thread(target=lambda: result.update(r=w.install("slow", "t_race", client=TestClient(app))))
    worker.start()
    started = stub.started.wait(30)
    check("setup: the first install is downloading", started)
    gets = w.downloads()
    second = w.install("slow", "t_race")
    again = w.install("slow", "t_race", mode="replace")
    check("a second install into the same target is 409 and says so", second.status_code == 409 and "already running" in second.text, f"{second.status_code} {second.text[:160]}")
    check("... also a replace, and the same name in other letters", again.status_code == 409 and w.install("slow", "T_RACE").status_code == 409)
    check("... and neither downloaded anything", w.downloads() == gets)
    other = w.install("small", "t_not_blocked")
    check("a different target is not blocked", other.status_code == 200, other.text[:160])
    stub.release.set()
    worker.join(60)
    first = result.get("r")
    check("the first install finishes with 200 and one table", first is not None and first.status_code == 200 and w.rows("t_race") == 50 and w.installs("t_race") == 1, str(first and first.text[:160]))
    check("... and the target is free again (replace is 200)", w.install("slow", "t_race", mode="replace").status_code == 200)
    check("... no staging folder is left", w.clean_staging())


def shape_checks(w: World) -> None:
    r = w.install("parts", "t_parts")
    got = sorted(w.c.post("/api/sql/execute", headers=w.owner, json={"statement": f"select id, x, label, region from {marketplace.CATALOG}.main.t_parts order by id"}).json()["rows"], key=lambda x: x[0])
    check("partition values and columns a file lacks come through (region eu, then null; x null, then 0.5)", r.status_code == 200 and got == [[1, None, "a", "eu"], [2, None, "b", "eu"], [3, 0.5, "c", None]], f"{r.status_code} {got}")
    r = w.install("empty", "t_empty")
    cols = w.c.post("/api/sql/execute", headers=w.owner, json={"statement": f"select * from {marketplace.CATALOG}.main.t_empty"}).json()
    check("a table with no files installs as an empty table with its columns", r.status_code == 200 and w.rows("t_empty") == 0 and cols.get("columns") and [c if isinstance(c, str) else c["name"] for c in cols["columns"]] == ["id", "x", "label"], f"{r.status_code} {r.text[:160]}")
    check("... no staging folder is left", w.clean_staging())


def delta_format_checks(w: World, folder: Path) -> None:
    """The Delta response format (deletion vectors, column mapping) is read by the delta-kernel library. A real Delta table on disk stands in for the provider's files; the
    provider's REST answers are faked because the app only lets the library fetch http and https URLs."""
    from types import SimpleNamespace

    from deltalake import write_deltalake
    from delta_sharing.protocol import Table
    from delta_sharing.rest_client import DataSharingRestClient

    from app import marketplace_stage as stage

    root = folder / "deltatable"
    for start in (0, 5000):
        write_deltalake(str(root), pa.table({"id": np.arange(start, start + 5000, dtype=np.int64), "label": ["v"] * 5000}), mode="append")
    protocol = metadata = None
    adds: list[dict[str, Any]] = []
    for log in sorted((root / "_delta_log").glob("*.json")):
        for line in log.read_text().splitlines():
            action = json.loads(line)
            protocol = action.get("protocol", protocol)
            metadata = action.get("metaData", metadata)
            if "add" in action:
                adds.append({**action["add"], "path": "file://" + str(root / action["add"]["path"])})

    def lines(claimed_rows: int | None = None) -> list[str]:
        out = [{"protocol": {"deltaProtocol": protocol}}, {"metaData": {"deltaMetadata": metadata}}]
        for a in adds:
            stats = {"numRecords": claimed_rows} if claimed_rows is not None else json.loads(a["stats"])
            out.append({"file": {"id": a["path"], "deltaSingleAction": {"add": {**a, "stats": json.dumps(stats)}}}})
        return [json.dumps(x) for x in out]

    class FakeRest:
        def __init__(self, listed: list[str]) -> None:
            self.listed = listed

        def autoresolve_query_format(self, table: Table) -> str:
            return DataSharingRestClient.DELTA_FORMAT

        def set_delta_format_header(self) -> None:
            pass

        def remove_delta_format_header(self) -> None:
            pass

        def list_files_in_table(self, table: Table, **kw: Any) -> Any:
            return SimpleNamespace(lines=list(self.listed))

    table = Table(name="dv", share="s", schema="sc")
    roomy = stage.Limits(max_bytes=2048 * MB, max_rows=50_000_000)

    def run(listed: list[str], row_limit: int | None, limits: stage.Limits) -> tuple[int | None, str]:
        out = Path(tempfile.mkdtemp(prefix="stage-", dir=folder)) / "table.parquet"
        try:
            rows = stage.copy_table(FakeRest(listed), table, row_limit, out, limits)  # type: ignore[arg-type]
            return rows, f"{pq.ParquetFile(out).metadata.num_rows} {len(list(out.parent.glob('delta-*')))}"
        except stage.Refused as e:
            return None, f"{e.status} {e} {len(list(out.parent.glob('delta-*')))}"

    rows, detail = run(lines(), None, roomy)
    check("a Delta-format table is streamed to one parquet file (10,000 rows, no kernel folder left)", rows == 10_000 and detail == "10000 0", f"{rows} {detail}")
    rows, detail = run(lines(), 100, roomy)
    check("... row_limit 100 stops after the first file (100 rows)", rows == 100 and detail == "100 0", f"{rows} {detail}")
    rows, detail = run(lines(), None, stage.Limits(max_bytes=1000, max_rows=50_000_000))
    check("... a table over the byte ceiling is refused before the kernel reads it", rows is None and detail.startswith("413 ") and "too large to install" in detail and detail.endswith(" 0"), detail[:200])
    rows, detail = run(lines(claimed_rows=1), None, stage.Limits(max_bytes=2048 * MB, max_rows=2000))
    check("... a provider that reports 1 row per file and sends 5000 is cut off at the row ceiling", rows is None and detail.startswith("413 ") and "grew past" in detail and detail.endswith(" 0"), detail[:200])


def dataset_checks(w: World, folder: Path) -> None:
    csv = folder / "dataset.csv"
    csv.write_text("id,label\n" + "".join(f"{i},v{i}\n" for i in range(5)))
    dataset = next(d for d in marketplace.DATASETS if d["id"] == "palmer-penguins")
    original = (dataset["url"], marketplace._http_connection)
    dataset["url"] = str(csv)
    marketplace._http_connection = lambda: duckdb.connect(":memory:")  # type: ignore[assignment]
    os.environ["LAKEHOUSE_MAX_INSTALL_ROWS"] = "3"
    try:
        url = "/api/marketplace/datasets/palmer-penguins/install"
        r = w.c.post(url, headers=w.owner, json={"target_schema": "main", "target_table": "d_over"})
        check("an open dataset over the row ceiling is refused with 413 and the way out", r.status_code == 413 and "row_limit" in r.text and "LAKEHOUSE_MAX_INSTALL_ROWS" in r.text and not w.exists("d_over"), f"{r.status_code} {r.text[:200]}")
        r = w.c.post(url, headers=w.owner, json={"target_schema": "main", "target_table": "d_ok", "row_limit": 2})
        check("... row_limit 2 installs 2 rows", r.status_code == 200 and w.rows("d_ok") == 2, f"{r.status_code} {r.text[:160]}")
    finally:
        del os.environ["LAKEHOUSE_MAX_INSTALL_ROWS"]
        dataset["url"], marketplace._http_connection = original  # type: ignore[assignment]
    check("no staging folder is left", w.clean_staging())


def access_checks(w: World) -> None:
    before = w.downloads()
    shown = [w.c.get("/api/marketplace/limits", headers=who) for who in (w.owner, w.vic)]
    check("the install ceilings are readable by anyone signed in, for the dialog", all(r.status_code == 200 and r.json() == {"max_mb": 2048, "max_rows": 50_000_000} for r in shown), str([r.text for r in shown]))
    os.environ["LAKEHOUSE_MAX_INSTALL_MB"] = "100"
    try:
        check("... and follow LAKEHOUSE_MAX_INSTALL_MB", w.c.get("/api/marketplace/limits", headers=w.owner).json()["max_mb"] == 100)
    finally:
        del os.environ["LAKEHOUSE_MAX_INSTALL_MB"]
    check("a Viewer is refused before anything is requested (403)", w.install("small", "t_viewer", who=w.vic).status_code == 403 and w.downloads() == before)
    check("an Editor does not know the owner's provider (404, not a leak)", w.install("small", "t_eve", who=w.eve).status_code == 404 and w.downloads() == before)
    r = w.install("small", "t_eve", who=w.eve, pid=w.eve_pid)
    check("the Editor installs from the provider they added", r.status_code == 200 and w.rows("t_eve") == 50, f"{r.status_code} {r.text[:160]}")
    over = w.install("huge", "t_eve_huge", who=w.eve, pid=w.eve_pid)
    check("the ceiling applies to an Editor too (413)", over.status_code == 413 and w.downloads() == before + 1)
    admin_override = w.install("big", "t_eve_big", who=w.eve, pid=w.eve_pid, row_limit=10)
    check("... and row_limit works for them (200, 10 rows)", admin_override.status_code == 200 and w.rows("t_eve_big") == 10, f"{admin_override.status_code} {admin_override.text[:160]}")


def main() -> int:
    stub = Stub()
    folder = Path(tempfile.mkdtemp(prefix="lh-marketinstall-data-"))
    atexit.register(shutil.rmtree, folder, True)
    try:
        client = TestClient(app)
        w = World(client, stub)
        stage_data(w, folder)
        for section in (limit_checks, streaming_checks, idempotence_checks, lying_checks, failure_checks, concurrency_checks, shape_checks, access_checks):
            print(f"\n== {section.__name__}")
            section(w)
        for section in (delta_format_checks, dataset_checks):
            print(f"\n== {section.__name__}")
            section(w, folder)
    finally:
        stub.stop()
        shutil.rmtree(folder, ignore_errors=True)
    return 1 if failures else 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        shutil.rmtree(HOME, ignore_errors=True)
    print("\nFAILED: " + ", ".join(failures) if failures else "\nall checks passed")
    sys.exit(code)
