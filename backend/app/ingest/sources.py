# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Builds dlt resources for each pipeline kind, plus the connection tests the wizards use.

Every resource appends to a local staging destination (see runner.py); how rows reach the target table is decided later,
in sink.py, from the pipeline's mode. dlt owns extraction, schema inference, nested-data flattening and incremental state.
"""
import os
import shutil
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import unquote, urlparse

import dlt
from dlt.common.configuration.exceptions import ConfigFieldMissingException
from dlt.destinations import filesystem
from sqlalchemy.engine import URL

from app import netsafe
from app.auth import rbac
from app.governance import write_access
from app.governance.context import current_principal
from app.ingest import capabilities, files
from app.ingest import plan as planning
from app.ingest.errors import IngestError
from app.ingest.models import check_glob
from app.paths import BACKEND_ROOT, DEFAULT_DATA_ROOT, control_dir, data_root
from app.stores.catalog import VOLUMES_ROOT

DIALECT_DRIVERS = {"postgresql": "postgresql+psycopg", "mysql": "mysql+pymysql", "sqlite": "sqlite"}


# ---------- what a source may reach ----------

def _require_volume_read(path: Path) -> None:
    """What a volume holds is read as the person the ingestion runs as: READ VOLUME on the volume, its schema or its catalog (the check Catalog > Permissions shows)."""
    parts = path.relative_to(VOLUMES_ROOT.resolve()).parts  # engine, catalog, schema, volume, then the path inside it
    if len(parts) >= 4:
        write_access.read_volume(".".join(parts[1:4]))
    elif write_access.is_limited():
        raise IngestError("Choose a folder inside one volume. This one holds several volumes, so table access cannot say whether you may read it.")


def server_path(path: Path, what: str) -> Path:
    """The resolved path of a file or folder the server will read for an ingestion. This workspace's own storage (secrets, identity, other
    environments, warehouse files) is refused; volumes inside it are fine for whoever may read the volume."""
    resolved = path.resolve()
    if resolved.is_relative_to(VOLUMES_ROOT.resolve()):
        _require_volume_read(resolved)
        return resolved
    if any(resolved.is_relative_to(root.resolve()) for root in (data_root(), DEFAULT_DATA_ROOT, control_dir(), BACKEND_ROOT)):
        raise IngestError(f"{what} is inside this workspace's own storage, which cannot be ingested from. Use a file or folder outside it, or a volume.")
    if not rbac.has_any(current_principal()["id"], "code.execute"):  # a file on the server's own disk is what code run on the server could read: only people who may run code, or volumes, which carry READ VOLUME
        raise IngestError("Reading a path on the server needs the permission to run code on the server (code.execute). Put the files in a volume and use that folder instead.")
    return resolved


def _reachable(host: str, port: int | None) -> str:
    """The address to connect to for a network source (resolved once and judged by app.netsafe; LAKEHOUSE_FETCH_ALLOW_HOSTS lists deliberate private hosts)."""
    try:
        return netsafe.resolve(host, port)[0]
    except netsafe.UnsafeTarget as e:
        raise IngestError(str(e)) from e


# ---------- database ----------

def db_url(cfg: dict[str, Any]) -> URL:
    dialect = next((d for d in capabilities.database_dialects() if d["value"] == cfg["dialect"]), None)
    if dialect is None or not dialect["available"]:
        raise IngestError(f"{cfg['dialect']} is not available: {dialect['hint'] if dialect else 'unknown dialect'}")
    if cfg["dialect"] == "sqlite":
        path = Path(cfg["database"]).expanduser()
        if not path.is_file():
            raise IngestError(f"SQLite file not found: {path}")
        return URL.create("sqlite", database=str(server_path(path, "The SQLite file")))
    address = _reachable(cfg["host"], cfg["port"])
    # Connect to the address that was judged: libpq takes it as hostaddr (the name still names the server for TLS), PyMySQL as the host.
    if cfg["dialect"] == "postgresql":
        return URL.create(DIALECT_DRIVERS[cfg["dialect"]], username=cfg["username"] or None, password=cfg["password"] or None,
                          host=cfg["host"], port=cfg["port"], database=cfg["database"], query={"hostaddr": address})
    return URL.create(DIALECT_DRIVERS[cfg["dialect"]], username=cfg["username"] or None, password=cfg["password"] or None,
                      host=address, port=cfg["port"], database=cfg["database"])


def _engine(cfg: dict[str, Any]):
    import sqlalchemy as sa

    return _read_only(sa.create_engine(db_url(cfg), connect_args=_connect_args(cfg)), cfg)


def list_db_tables(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Tables and views of the source database with their columns and primary keys."""
    import sqlalchemy as sa

    eng = _engine(cfg)
    try:
        insp = sa.inspect(eng)
        out = []
        schemas = [None] if cfg["dialect"] == "sqlite" else [s for s in insp.get_schema_names() if s not in ("information_schema", "pg_catalog", "pg_toast")]
        for schema in schemas:
            for name in sorted(insp.get_table_names(schema=schema)):
                cols = [{"name": c["name"], "type": str(c["type"])} for c in insp.get_columns(name, schema=schema)]
                pk = insp.get_pk_constraint(name, schema=schema).get("constrained_columns") or []
                out.append({"schema": schema, "name": name, "columns": cols, "primary_key": list(pk)})
        return out
    except sa.exc.SQLAlchemyError as e:
        raise IngestError(f"Could not read the source database: {str(e).splitlines()[0]}") from e
    finally:
        eng.dispose()


# Source connections. A reader of the pyarrow backend keeps its source connection until its run ends, and dlt's own parallelism setting does not bound that, so a run reads
# chunks in groups: one dlt run per group, every chunk of the group read at the same time in its own thread, and the connection pool sized for exactly that group
# (`database_engine`). The group size is the level of `adaptive.Controller`, so the source database never sees more than level + 1 connections from one run, whether it
# has 30 tables or 10,000. A chunk streams in batches of ROWS_PER_READ rows (memory stays flat).
ROWS_PER_READ = 50_000
# dlt keeps process-wide context (the active pipeline, config injection). Run one dlt pipeline at a time.
DLT_LOCK = threading.Lock()


def database_engine(cfg: dict[str, Any], level: int):
    """A source connection pool for `level` readers at once (one more connection serves the catalog queries that plan a table). Dispose it when the group is done."""
    import sqlalchemy as sa

    return _read_only(sa.create_engine(db_url(cfg), pool_size=level + 1, max_overflow=0, pool_timeout=120, pool_pre_ping=True, pool_recycle=1800,
                                       connect_args=_connect_args(cfg)), cfg)


SOURCE_QUERY_TIMEOUT_S = 1800  # no statement against the source runs longer than this: a chunk is at most about 256 MB


def _connect_args(cfg: dict[str, Any]) -> dict[str, Any]:
    """Every connection and statement has a timeout: connecting stops after 30 s, a statement after SOURCE_QUERY_TIMEOUT_S, and SQLite waits at most 30 s for a lock."""
    if cfg["dialect"] == "sqlite":
        return {"timeout": 30}
    if cfg["dialect"] == "postgresql":
        return {"connect_timeout": 30, "options": f"-c statement_timeout={SOURCE_QUERY_TIMEOUT_S * 1000} -c default_transaction_read_only=on"}
    return {"connect_timeout": 30, "read_timeout": SOURCE_QUERY_TIMEOUT_S, "init_command": "SET SESSION TRANSACTION READ ONLY"}


def _read_only(eng: Any, cfg: dict[str, Any]) -> Any:
    """A source is only ever read. PostgreSQL and MySQL sessions are made read-only in `_connect_args` (the database itself then refuses any write, whatever this code does);
    SQLite has no such session option, so every connection runs PRAGMA query_only. A production source database can therefore not be changed through an ingestion pipeline."""
    if cfg["dialect"] == "sqlite":
        from sqlalchemy import event

        @event.listens_for(eng, "connect")
        def _query_only(dbapi_conn, _record):
            dbapi_conn.execute("PRAGMA query_only = ON")
    return eng


@dataclass
class Probe:
    """What the source says about a table before it is read."""
    columns: set[str]
    rows: int | None  # an estimate (advisory): None when the source cannot say
    row_bytes: int
    cursor_kind: str | None  # numeric or temporal when the cursor column exists and can be ordered
    split: str | None  # the column key ranges are cut on (a numeric or temporal key, else the cursor)
    lo: Any  # smallest and largest value of `split`, read only when the table is big enough to be split
    hi: Any
    high_water: Any  # the largest value of the cursor right now


def column_kind(col: Any) -> str | None:
    """numeric or temporal for a column whose values can be ordered and cut into ranges, else None."""
    import sqlalchemy as sa

    t = col.type
    if isinstance(t, sa.Boolean):
        return None
    if isinstance(t, (sa.Integer, sa.Numeric, sa.Float)):
        return "numeric"
    if isinstance(t, (sa.DateTime, sa.Date)):
        return "temporal"
    return None


def _type_bytes(col: Any) -> int:
    import sqlalchemy as sa

    t = col.type
    if isinstance(t, (sa.Integer, sa.Float, sa.DateTime, sa.Date)):
        return 8
    if isinstance(t, sa.Numeric):
        return 16
    if isinstance(t, sa.Boolean):
        return 1
    if isinstance(t, sa.String):
        return min(int(t.length), 256) if t.length else 32
    if isinstance(t, sa.LargeBinary):
        return 64
    return 32


def _estimate(conn: Any, dialect: str, table: Any) -> tuple[int | None, int | None]:
    """(rows, average row bytes) from the source's catalog, or (None, None). Advisory: only used to decide whether and how to split a table; a wrong answer changes how a
    table is read, never what is loaded. SQLite is counted exactly."""
    import sqlalchemy as sa

    try:
        if dialect == "sqlite":
            return conn.execute(sa.select(sa.func.count()).select_from(table)).scalar_one(), None
        if dialect == "postgresql":
            r = conn.execute(sa.text("select c.reltuples::bigint, c.relpages from pg_class c join pg_namespace n on n.oid = c.relnamespace "
                                     "where n.nspname = coalesce(:s, current_schema()) and c.relname = :t"), {"s": table.schema, "t": table.name}).first()
            if r is None or r[0] <= 0:
                return None, None
            return int(r[0]), max(16, int(r[1] * 8192 / r[0]))
        r = conn.execute(sa.text("select table_rows, avg_row_length from information_schema.tables where table_schema = coalesce(:s, database()) and table_name = :t"),
                         {"s": table.schema, "t": table.name}).first()
        if r is None or not r[0]:
            return None, None
        return int(r[0]), max(16, int(r[1] or 0)) if r[1] else None
    except sa.exc.SQLAlchemyError:
        conn.rollback()  # a failed statement aborts the transaction on PostgreSQL; the estimate is optional
        return None, None


def probe(conn: Any, dialect: str, t: dict[str, Any], split_threshold: int) -> Probe:
    """Reflects one table and asks the source for what planning needs. Raises when the table cannot be read (dropped, no permission): the caller names it."""
    import sqlalchemy as sa

    table = sa.Table(t["name"], sa.MetaData(), schema=t.get("schema_name"), autoload_with=conn)
    cols = {c.name: c for c in table.columns}
    cursor = t.get("cursor")
    cursor_kind = column_kind(cols[cursor]) if cursor in cols else None
    candidates = ([t["primary_key"][0]] if t.get("primary_key") else []) + ([cursor] if cursor else [])
    split = next((n for n in candidates if n in cols and column_kind(cols[n])), None)
    rows, width = _estimate(conn, dialect, table)
    row_bytes = width or sum(_type_bytes(c) for c in cols.values()) + 24
    high_water = conn.execute(sa.select(sa.func.max(table.c[cursor]))).scalar() if cursor_kind else None
    lo = hi = None
    if split and rows is not None and rows >= split_threshold:
        lo, hi = conn.execute(sa.select(sa.func.min(table.c[split]), sa.func.max(table.c[split]))).one()
    return Probe(set(cols), rows, row_bytes, cursor_kind, split, lo, hi, high_water)


def _filters(table: Any, plan: dict[str, Any], lo: Any, hi: Any) -> list[Any]:
    """The WHERE conditions of one chunk: the rows newer than the high-water mark of the last pass (when it is a later pass), never past the high-water mark read when the
    table was planned (so a chunk that is retried reads the same rows), and the key range."""
    import sqlalchemy as sa

    out: list[Any] = []
    cursor = plan["cursor"]
    start, top = planning.decode(plan["start"]), planning.decode(plan["high_water"])
    if cursor and start is not None:
        c = table.c[cursor]
        out.append(c > start if plan["strict"] else c >= start)
        if top is not None:
            out.append(c <= top)
    elif cursor and top is not None:
        out.append(sa.or_(table.c[cursor] <= top, table.c[cursor].is_(None)))
    if plan["split"] and (lo is not None or hi is not None):
        s = table.c[plan["split"]]
        if lo is not None:
            out.append(s >= lo)
            if hi is not None:
                out.append(s < hi)
        else:
            out.append(sa.or_(s < hi, s.is_(None)))  # rows without a key value fall in the first range, so the ranges together cover the table
    return out


def database_resource(engine: Any, t: dict[str, Any], plan: dict[str, Any], lo: Any, hi: Any, name: str) -> Any:
    """The reader of one chunk of a table, staged as `name`. It runs in its own thread (`parallelize`)."""
    from dlt.sources.sql_database import sql_table

    def adapt(query: Any, table: Any) -> Any:
        conditions = _filters(table, plan, lo, hi)
        return query.where(*conditions) if conditions else query

    res = sql_table(credentials=engine, table=t["name"], schema=t.get("schema_name"), backend="pyarrow", chunk_size=ROWS_PER_READ, query_adapter_callback=adapt)
    res.apply_hints(table_name=name, write_disposition="append")
    return res.parallelize()


def extract_chunks(engine: Any, jobs: list[tuple[dict[str, Any], dict[str, Any], Any, Any, str]], work: Path, stage: Path, dataset: str) -> None:
    """Reads the chunks of one group at the same time and stages each as Parquet under `stage`/`dataset`/<its name>. A job is (table, plan, low bound, high bound, name). The dlt
    working directory `work` belongs to this group alone (no state outlives it: what a table has read is kept in the task store), so a group that fails leaves nothing behind
    but files the caller removes."""
    with DLT_LOCK:
        resources = [database_resource(engine, t, plan, lo, hi, name) for t, plan, lo, hi, name in jobs]
        os.environ["EXTRACT__WORKERS"] = os.environ["EXTRACT__MAX_PARALLEL_ITEMS"] = str(len(resources))
        pipeline = dlt.pipeline(pipeline_name="ingest_group", pipelines_dir=str(work), destination=filesystem(stage.resolve().as_uri()), dataset_name=dataset)
        pipeline.run(resources, loader_file_format="parquet")


# ---------- REST ----------

def _auth(a: dict[str, Any]):
    from dlt.sources.helpers.rest_client.auth import APIKeyAuth, BearerTokenAuth, HttpBasicAuth

    if a["type"] == "bearer":
        return BearerTokenAuth(token=a["token"])
    if a["type"] == "api_key":
        return APIKeyAuth(name=a["name"], api_key=a["api_key"], location=a["location"])
    if a["type"] == "basic":
        return HttpBasicAuth(username=a["username"], password=a["password"])
    return None


def _paginator(p: dict[str, Any]):
    from dlt.sources.helpers.rest_client import paginators as pg

    t = p["type"]
    if t == "auto":
        return None
    if t == "none":
        return pg.SinglePagePaginator()
    if t == "json_link":
        return pg.JSONLinkPaginator(next_url_path=p["next_url_path"] or "next")
    if t == "header_link":
        return pg.HeaderLinkPaginator()
    if t == "cursor":
        if not p["cursor_path"]:
            raise IngestError("Cursor pagination needs the JSON path of the next cursor, for example cursors.next")
        return pg.JSONResponseCursorPaginator(cursor_path=p["cursor_path"], cursor_param=p["cursor_param"] or "cursor")
    if t == "offset":
        return pg.OffsetPaginator(limit=p["limit"], offset_param=p["offset_param"], limit_param=p["limit_param"], total_path=p["total_path"] or None)
    if t == "page_number":
        return pg.PageNumberPaginator(base_page=p["base_page"], page_param=p["page_param"], total_path=p["total_path"] or None)
    raise IngestError(f"unknown paginator '{t}'")


def _session(cfg: dict[str, Any]):
    """requests session for a REST source: connections go to a validated address on every request and every pagination link, with a timeout and a few retries.
    The base URL is judged up front so the wizard can say why it is refused."""
    from urllib3.util import Retry

    try:
        netsafe.check_url(cfg["base_url"])
    except netsafe.Unresolvable:
        pass  # the request reports it
    except netsafe.UnsafeTarget as e:
        raise IngestError(str(e)) from e
    return netsafe.requests_session(timeout=(10, 60), retries=Retry(total=3, backoff_factor=1, status_forcelist=(429, 500, 502, 503, 504)))


def _rest_client(cfg: dict[str, Any]):
    from dlt.sources.helpers.rest_client import RESTClient

    return RESTClient(base_url=cfg["base_url"], headers=cfg["headers"] or None, auth=_auth(cfg["auth"]),
                      paginator=_paginator(cfg["paginator"]), data_selector=cfg["data_selector"] or None, session=_session(cfg))


def rest_first_page(cfg: dict[str, Any], limit: int = 20) -> dict[str, Any]:
    """Fetch the first page the same way the pipeline will, for the wizard's Test request button."""
    import requests

    client = _rest_client(cfg)
    try:
        page = next(iter(client.paginate(cfg["path"], method=cfg["method"], params=dict(cfg["params"]))))
    except StopIteration:
        return {"items": [], "count": 0, "paginator": None}
    except requests.exceptions.JSONDecodeError as e:
        raise IngestError("The response is not JSON. Check the URL and path: the server returned something else, such as an HTML page.") from e
    except requests.RequestException as e:
        detail = e.response.text[:300] if getattr(e, "response", None) is not None else ""
        raise IngestError(f"Request failed: {e} {detail}".strip()) from e
    except Exception as e:  # noqa: BLE001 - dlt raises its own types for bad selectors and paginator mismatches
        raise IngestError(f"Request failed: {e}") from e
    items = list(page)
    return {"items": items[:limit], "count": len(items), "paginator": type(page.paginator).__name__ if getattr(page, "paginator", None) else None}


def _cursor_value(text: str) -> int | float | str:
    """The start value is typed as text in the form. A numeric cursor (an id, an epoch) must be compared as a number."""
    for cast in (int, float):
        try:
            return cast(text)
        except ValueError:
            pass
    return text


def rest_resources(cfg: dict[str, Any], table: str, use_incremental: bool) -> list[Any]:
    from dlt.sources.rest_api import rest_api_resources

    endpoint: dict[str, Any] = {"path": cfg["path"] or "/", "method": cfg["method"]}
    if cfg["params"]:
        endpoint["params"] = dict(cfg["params"])
    if cfg["data_selector"]:
        endpoint["data_selector"] = cfg["data_selector"]
    pag = _paginator(cfg["paginator"])
    if pag is not None:
        endpoint["paginator"] = pag
    inc = cfg["incremental"]
    if inc and use_incremental:
        endpoint["incremental"] = {"cursor_path": inc["cursor_path"], "start_param": inc["start_param"],
                                   **({"initial_value": _cursor_value(inc["initial_value"])} if inc["initial_value"] else {})}
    client: dict[str, Any] = {"base_url": cfg["base_url"], "session": _session(cfg)}
    if cfg["headers"]:
        client["headers"] = dict(cfg["headers"])
    auth = _auth(cfg["auth"])
    if auth is not None:
        client["auth"] = auth
    resources = rest_api_resources({"client": client, "resources": [{"name": table, "endpoint": endpoint, "write_disposition": "append"}]})
    if cfg["max_pages"]:
        for r in resources:
            r.add_limit(cfg["max_pages"])
    return resources


# ---------- files (local folder, object storage) ----------

def bucket_url(kind: str, cfg: dict[str, Any]) -> str:
    loc = cfg["location"]
    if kind == "folder":
        p = Path(loc).expanduser()
        if not p.is_absolute():
            raise IngestError("Use an absolute folder path, for example /Users/me/incoming")
        if not p.is_dir():
            raise IngestError(f"Folder not found: {p}")
        return server_path(p, "The folder").as_uri()
    provider = capabilities.provider_for(loc)
    if provider is None:
        raise IngestError("Use a bucket URL such as s3://bucket/prefix, gs://bucket/prefix or az://container/prefix")
    if not provider["available"]:
        raise IngestError(f"{provider['label']} is not available: {provider['hint']}")
    return loc


def _credentials(kind: str, cfg: dict[str, Any]) -> Any:
    if kind != "cloud" or not cfg["location"].startswith("s3://"):
        return None
    c = cfg["credentials"]
    creds = {k: v for k, v in c.items() if v}
    if creds.get("endpoint_url"):
        try:
            netsafe.check_url(creds["endpoint_url"])  # s3fs opens its own connections, so this judges the name but cannot pin the address
        except netsafe.Unresolvable:
            pass
        except netsafe.UnsafeTarget as e:
            raise IngestError(f"The S3 endpoint is refused: {e}") from e
    return creds or None


def _file_source(kind: str, cfg: dict[str, Any]):
    from dlt.sources.filesystem import filesystem

    try:
        glob = check_glob(cfg["glob"] or "**/*")
    except ValueError as e:
        raise IngestError(str(e)) from e
    kwargs: dict[str, Any] = {"bucket_url": bucket_url(kind, cfg), "file_glob": glob}
    creds = _credentials(kind, cfg)
    if creds:
        kwargs["credentials"] = creds
    return filesystem(**kwargs)


def list_files(kind: str, cfg: dict[str, Any], limit: int = 100) -> dict[str, Any]:
    """Files the glob matches (first `limit`) and the schema of the first one."""
    out = []
    total = 0
    try:
        for item in _file_source(kind, cfg):
            total += 1
            if len(out) < limit:
                out.append({"path": item["relative_path"], "size": item["size_in_bytes"], "modified": item["modification_date"].isoformat()})
            if total >= 10_000:
                break
    except IngestError:
        raise
    except ConfigFieldMissingException as e:  # dlt's message lists its own config fields; the user needs to know what to enter
        raise IngestError("No credentials to read this bucket: enter the access key id and the secret access key, or set AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY on the server.") from e
    except Exception as e:  # noqa: BLE001 - fsspec backends raise many different errors for bad credentials or paths
        raise IngestError(f"Could not list files: {e}") from e
    return {"files": out, "total": total, "capped": total >= 10_000}


def _local_path(item: Any) -> tuple[str, str | None]:
    """Path of a matched file on this machine. Remote files are downloaded to a temp dir, returned so the caller can remove it."""
    url = urlparse(item["file_url"])
    if url.scheme == "file":
        return str(server_path(Path(unquote(url.path)), "A matched file")), None
    tmpdir = tempfile.mkdtemp(prefix="ingest-")
    path = str(Path(tmpdir) / Path(item["relative_path"]).name)
    with item.open() as src, open(path, "wb") as dst:
        shutil.copyfileobj(src, dst)
    return path, tmpdir


def files_resource(kind: str, cfg: dict[str, Any], table: str, use_incremental: bool, seen: list[str]) -> Any:
    """One resource reading every matched file through DuckDB. `seen` collects the relative paths of the files read."""
    source = _file_source(kind, cfg)
    if cfg["incremental"] and use_incremental:
        source.apply_hints(incremental=dlt.sources.incremental("modification_date"))
    fmt, delimiter, header, sheet = cfg["format"], cfg["delimiter"], cfg["header"], cfg["sheet"]

    @dlt.transformer(name=table, write_disposition="append")
    def read(items: Iterator[Any]) -> Iterator[Any]:
        for item in items:
            path, tmpdir = _local_path(item)
            try:
                modified = datetime.fromisoformat(item["modification_date"].isoformat())
                extra = {"_source_file": item["relative_path"], "_source_modified": modified}
                yield from files.arrow_batches(path, fmt, delimiter, header, sheet, None, extra)
                seen.append(item["relative_path"])
            finally:
                if tmpdir:
                    shutil.rmtree(tmpdir, ignore_errors=True)

    return source | read()


def preview_files(kind: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """Match the glob, then infer the schema from the first matching file."""
    listing = list_files(kind, cfg, limit=20)
    if not listing["files"]:
        return {**listing, "columns": [], "sample": None, "row_count": None}
    first = next(iter(_file_source(kind, cfg)))
    path, tmpdir = _local_path(first)
    try:
        info = files.inspect(path, cfg["format"], cfg["delimiter"], cfg["header"], cfg["sheet"], sample=10)
    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)
    return {**listing, **info, "inspected_file": first["relative_path"]}


# ---------- uploaded file ----------

def upload_resource(cfg: dict[str, Any], paths: list[str], table: str) -> Any:
    """The saved copies of the uploaded files, appended in order, with the user's column choices applied."""
    cols = [c for c in cfg["columns"]]

    @dlt.resource(name=table, write_disposition="append")
    def read() -> Iterator[Any]:
        for path in paths:
            yield from files.arrow_batches(path, cfg["format"], cfg["delimiter"], cfg["header"], cfg["sheet"], cols)

    return read()
