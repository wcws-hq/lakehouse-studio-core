# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""AI Search indexes on LanceDB: build from a warehouse table or from uploaded documents, sync, query (vector, full-text or hybrid), delete.

One Lance table per index under `data_dir("vector", "lance")`. Every table has the same system columns; metadata columns of a table source are
stored with their own names and types so a query `filter` is plain SQL over them.
"""
import asyncio
import hashlib
import json
import logging
import re
import shutil
import time
from dataclasses import dataclass
from datetime import date, datetime, time as dtime
from decimal import Decimal
from pathlib import Path
from typing import Any

import lancedb
import pyarrow as pa
from lancedb.index import FTS

from app import notify
from app.agents.db import now_iso
from app.ai.context import list_tables, may_see, quote, require_unrestricted
from app.auth import data_access
from app.engines import EngineError, engine_names, get_engine
from app.governance.rewrite import DataPolicyDenied
from app.paths import data_dir
from app.stores import vector as store
from app.vector import chunking, embedding, parse

log = logging.getLogger(__name__)

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_]{1,62}$")
SYSTEM_COLUMNS = ["doc_key", "row_key", "doc_id", "source", "section", "chunk_text", "content_hash", "vector"]
HIDDEN_METADATA = {"doc_key", "row_key", "doc_id", "content_hash", "vector", "chunk_text"}
MAX_ROWS = 100_000
MAX_TEXT = 8000  # characters of one table row's text that go into chunking
ANN_THRESHOLD = 20_000  # below this a brute-force scan is exact and fast enough
MAX_UPLOAD = 50 * 1024 * 1024
MAX_DOC_CHUNKS = 20_000  # one uploaded file; a bigger one would keep the index busy for hours
BATCH = 64
STRING_TYPES = ("CHAR", "TEXT", "STRING", "VARCHAR", "CLOB")


class IndexOpError(Exception):
    """A user-facing failure; `status` is the HTTP status the router should answer with."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


_locks: dict[str, asyncio.Lock] = {}
_running: dict[str, set[asyncio.Task]] = {}  # index name -> its background builds, so deleting an index or a document can cancel them
_doc_tasks: dict[str, asyncio.Task] = {}  # document id -> its ingest


def _lock(name: str) -> asyncio.Lock:
    return _locks.setdefault(name, asyncio.Lock())


def _spawn(name: str, coro: Any, doc_id: str | None = None) -> None:
    t = asyncio.create_task(coro)
    _running.setdefault(name, set()).add(t)
    if doc_id:
        _doc_tasks[doc_id] = t

    def done(_: asyncio.Task) -> None:
        _running.get(name, set()).discard(t)
        if doc_id:
            _doc_tasks.pop(doc_id, None)
    t.add_done_callback(done)


async def _cancel(tasks: list[asyncio.Task]) -> None:
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def _lance() -> Any:
    return lancedb.connect(str(data_dir("vector", "lance")))


def _table(name: str) -> Any:
    try:
        return _lance().open_table(name)
    except Exception as e:  # noqa: BLE001 - lance raises plain ValueError/RuntimeError for a missing table
        raise IndexOpError(f"The vector data for '{name}' is missing: {e}", 500) from e


def _sql_str(v: str) -> str:
    return "'" + v.replace("'", "''") + "'"


def get(name: str) -> dict[str, Any]:
    idx = store.get_index(name)
    if idx is None:
        raise IndexOpError(f"Index '{name}' not found", 404)
    return idx


def _require_unrestricted(engine: str, schema: str, table: str) -> None:
    """An index holds the rows of its table as shared content: everyone who may use it gets them as they were when the index was built. So no row filter or column mask
    may apply to the person who builds it (or the index would be a filtered copy others rely on), or to the person who searches it (or the index would show them what the
    policy hides). Such a person queries the table with SQL instead."""
    try:
        require_unrestricted(engine, schema, table, "AI Search")
    except DataPolicyDenied as e:
        raise IndexOpError(str(e), 403) from e


def require_table(idx: dict[str, Any], level: str) -> None:
    """A table-backed index serves the rows of its table, so whoever lists, opens, syncs or searches it needs `level` on that table (an index of documents has none), and
    to read its rows (sync, search, preview) no policy of the table may apply to them."""
    src = idx["source"]
    if src["kind"] != "table":
        return
    if not may_see(src["engine"], src["schema"], src["table"], level):
        raise IndexOpError(f"You need {data_access.privilege_for('table', level)} on the table this index is built from", 403)
    if level == "CAN_READ":
        _require_unrestricted(src["engine"], src["schema"], src["table"])


def visible(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The indexes whose source table the caller may see (an index of documents is always listed). One table listing per engine."""
    tables: dict[str, set[tuple[str, str]] | None] = {}

    def listed(idx: dict[str, Any]) -> bool:
        src = idx["source"]
        if src["kind"] != "table":
            return True
        if src["engine"] not in tables:
            try:
                tables[src["engine"]] = {(t["schema"], t["name"]) for t in list_tables(src["engine"])}
            except EngineError:
                tables[src["engine"]] = None  # an engine that is gone serves no rows
        known = tables[src["engine"]]
        return known is None or (src["schema"], src["table"]) in known

    return [i for i in items if listed(i)]


def _json_value(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (datetime, date, dtime)):
        return v.isoformat()
    return str(v)


def _arrow_type(values: list[Any]) -> pa.DataType:
    kinds = {type(v) for v in values if v is not None}
    if kinds and kinds <= {bool}:
        return pa.bool_()
    if kinds and kinds <= {int}:
        return pa.int64()
    if kinds and kinds <= {int, float}:
        return pa.float64()
    return pa.string()


def _schema(dim: int, extra: list[tuple[str, pa.DataType]]) -> pa.Schema:
    fields = [pa.field(n, pa.string()) for n in SYSTEM_COLUMNS if n != "vector"]
    fields.append(pa.field("vector", pa.list_(pa.float32(), dim)))
    return pa.schema(fields + [pa.field(n, t) for n, t in extra])


# ---------- create ----------

async def create(*, name: str, description: str, source: dict[str, Any], embedding_model: str, hybrid: bool, chunk_size: int, chunk_overlap: int, user: str) -> dict[str, Any]:
    if not NAME_RE.match(name):
        raise IndexOpError("Names use lowercase letters, digits and underscores, start with a letter or digit, and are 2 to 63 characters")
    if not 200 <= chunk_size <= 4000 or not 0 <= chunk_overlap <= chunk_size // 2:
        raise IndexOpError("Chunk size is 200 to 4000 characters and the overlap at most half of it")
    if store.get_index(name):
        raise IndexOpError(f"An index named '{name}' already exists", 409)
    kind = source.get("kind")
    clean: dict[str, Any] = {"kind": kind, "engine": None, "schema": None, "table": None, "text_column": None, "id_column": None, "metadata_columns": []}
    extra_types: list[tuple[str, pa.DataType]] = []
    if kind == "table":
        clean = await asyncio.to_thread(_check_table_source, source)
    elif kind != "documents":
        raise IndexOpError("source.kind must be 'table' or 'documents'")
    try:
        spec = embedding.resolve(embedding_model)
        dim = len((await embedding.embed(spec, ["dimension probe"]))[0])
    except embedding.EmbeddingError as e:
        raise IndexOpError(str(e)) from e
    try:
        idx = store.create_index(name=name, description=description, source=clean, embedding=spec, dimension=dim, hybrid=hybrid, chunk_size=chunk_size,
                                 chunk_overlap=chunk_overlap, created_by=user)
    except store.Conflict as e:
        raise IndexOpError(str(e), 409) from e
    if kind == "documents":
        _lance().create_table(name, schema=_schema(dim, extra_types), mode="overwrite")
        store.update_index(name, status="ready", last_synced_at=None)
        return get(name)
    _spawn(name, _sync_table(name, first=True))
    return idx


def _check_table_source(source: dict[str, Any]) -> dict[str, Any]:
    engine, schema, table = source.get("engine"), source.get("schema"), source.get("table")
    text_col, id_col = source.get("text_column"), source.get("id_column") or None
    meta = [m for m in (source.get("metadata_columns") or []) if m]
    if engine not in engine_names():
        raise IndexOpError(f"Unknown engine '{engine}'")
    if not schema or not table or not text_col:
        raise IndexOpError("A table source needs schema, table and text_column")
    if not may_see(engine, schema, table, "CAN_READ"):
        raise IndexOpError(f"You need {data_access.privilege_for('table', 'CAN_READ')} on {schema}.{table} to build an index from it", 403)
    _require_unrestricted(engine, schema, table)
    cols = {c["name"]: c["type"] for c in get_engine(engine).columns(schema, table)}
    if not cols:
        raise IndexOpError(f"{schema}.{table} does not exist or has no columns")
    for c in [text_col, *([id_col] if id_col else []), *meta]:
        if c not in cols:
            raise IndexOpError(f"Column '{c}' is not in {schema}.{table}")
    if not any(t in cols[text_col].upper() for t in STRING_TYPES):
        raise IndexOpError(f"Column '{text_col}' is {cols[text_col]}, not text. Pick a text column.")
    bad = [m for m in meta if m in HIDDEN_METADATA or m in ("source", "section")]
    if bad:
        raise IndexOpError(f"Metadata column name(s) {', '.join(bad)} are reserved. Rename them in a view first.")
    return {"kind": "table", "engine": engine, "schema": schema, "table": table, "text_column": text_col, "id_column": id_col,
            "metadata_columns": [m for m in dict.fromkeys(meta) if m not in (text_col, id_col)]}


# ---------- build and sync (table sources) ----------

def _read_source(src: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    eng = src["engine"]
    cols = [src["text_column"], *([src["id_column"]] if src["id_column"] else []), *src["metadata_columns"]]
    sql = f"select {', '.join(quote(eng, c) for c in cols)} from {quote(eng, src['schema'])}.{quote(eng, src['table'])}"
    res = get_engine(eng).execute(sql, MAX_ROWS)
    rows = []
    for r in res.rows:
        d = {c: _json_value(v) for c, v in zip(res.columns, r)}
        if d.get(src["text_column"]) and str(d[src["text_column"]]).strip():
            rows.append(d)
    return rows, res.truncated


def _row_hash(text: str, meta: dict[str, Any]) -> str:
    return hashlib.sha1(json.dumps([text, meta], sort_keys=True, default=str).encode()).hexdigest()


def _plan_rows(idx: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """row_key -> {text, meta, hash}. Without an id column the key is derived from the content."""
    src = idx["source"]
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        text = str(r[src["text_column"]])[:MAX_TEXT]
        meta = {m: r.get(m) for m in src["metadata_columns"]}
        h = _row_hash(text, meta)
        key = str(r[src["id_column"]]) if src["id_column"] else h[:16]
        n = 0
        base = key
        while key in out:  # duplicate ids or identical rows
            n += 1
            key = f"{base}~{n}"
        out[key] = {"text": text, "meta": meta, "hash": h}
    return out


def _existing(tbl: Any) -> dict[str, str]:
    if tbl.count_rows() == 0:
        return {}
    t = tbl.search().select(["row_key", "content_hash"]).limit(tbl.count_rows()).to_arrow()
    return dict(zip(t.column("row_key").to_pylist(), t.column("content_hash").to_pylist()))


def _announce(name: str, owner: str | None, error: str | None) -> None:
    """Tell the index's creator that a build ended (the build runs in the background, long after the request returned)."""
    notify.emit("index.finished", {"title": f"Index {name} " + ("failed to build" if error else "is ready"), "kind": "failure" if error else "success",
                                   "body": error[:400] if error else "The build finished and the index can be queried.", "url": f"/compute/ai-search/{name}", "owner": owner})


async def _sync_table(name: str, first: bool = False) -> None:
    async with _lock(name):
        idx: dict[str, Any] = {}
        try:
            idx = get(name)
            store.update_index(name, status="building", error=None, progress=(0, 0))
            src, dim = idx["source"], idx["dimension"]
            rows, truncated = await asyncio.to_thread(_read_source, src)
            plan = _plan_rows(idx, rows)
            tbl = await asyncio.to_thread(_open_or_create, name, idx, plan)
            have = await asyncio.to_thread(_existing, tbl)
            gone = [k for k in have if k not in plan]
            changed = [k for k, v in plan.items() if k in have and have[k] != v["hash"]]
            added = [k for k in plan if k not in have]
            await asyncio.to_thread(_delete_keys, tbl, gone + changed)
            todo = changed + added
            pieces: list[tuple[str, int, str, str]] = []  # (row_key, n, chunk text, hash)
            for k in todo:
                p = plan[k]
                parts = chunking.chunk_text(p["text"], idx["chunk_size"], idx["chunk_overlap"]) if len(p["text"]) > idx["chunk_size"] else [{"text": p["text"], "section": ""}]
                pieces += [(k, i, c["text"], p["hash"]) for i, c in enumerate(parts)]
            store.update_index(name, progress=(0, len(pieces)))
            spec = idx["embedding"]
            for i in range(0, len(pieces), BATCH):
                batch = pieces[i:i + BATCH]
                vectors = await embedding.embed(spec, [b[2] for b in batch])
                await asyncio.to_thread(_add_rows, tbl, dim, src, plan, batch, vectors)
                store.update_index(name, progress=(min(i + BATCH, len(pieces)), len(pieces)))
            await asyncio.to_thread(_finish_table, tbl, idx)
            store.update_index(name, status="ready", error=("The source has more than %d rows; only the first %d were indexed." % (MAX_ROWS, MAX_ROWS)) if truncated else None,
                               progress=None, row_count=await asyncio.to_thread(tbl.count_rows), last_synced_at=now_iso())
            _announce(name, idx.get("created_by"), None)
        except (embedding.EmbeddingError, IndexOpError, EngineError) as e:
            store.update_index(name, status="error", error=str(e), progress=None)
            _announce(name, idx.get("created_by"), str(e))
        except Exception as e:  # noqa: BLE001 - a background job must record why it died
            log.exception("index build failed: %s", name)
            store.update_index(name, status="error", error=f"Unexpected error: {e}", progress=None)
            _announce(name, idx.get("created_by"), f"Unexpected error: {e}")


def _open_or_create(name: str, idx: dict[str, Any], plan: dict[str, dict[str, Any]]) -> Any:
    db = _lance()
    try:
        return db.open_table(name)
    except Exception:  # noqa: BLE001 - first build
        meta_cols = idx["source"]["metadata_columns"]
        extra = [(m, _arrow_type([p["meta"][m] for p in plan.values()])) for m in meta_cols]
        return db.create_table(name, schema=_schema(idx["dimension"], extra), mode="overwrite")


def _delete_keys(tbl: Any, keys: list[str]) -> None:
    for i in range(0, len(keys), 400):
        tbl.delete("row_key IN (" + ", ".join(_sql_str(k) for k in keys[i:i + 400]) + ")")


def _add_rows(tbl: Any, dim: int, src: dict[str, Any], plan: dict[str, dict[str, Any]], batch: list[tuple[str, int, str, str]], vectors: list[list[float]]) -> None:
    schema = tbl.schema
    records = []
    for (key, n, text, h), vec in zip(batch, vectors):
        rec: dict[str, Any] = {"doc_key": f"{key}#{n}", "row_key": key, "doc_id": "", "source": f"{src['schema']}.{src['table']}:{key}", "section": "",
                               "chunk_text": text, "content_hash": h, "vector": vec}
        rec.update(plan[key]["meta"])
        records.append(rec)
    tbl.add(_to_arrow(records, schema))


def _to_arrow(records: list[dict[str, Any]], schema: pa.Schema) -> pa.Table:
    cols = {}
    for f in schema:
        vals = [r.get(f.name) for r in records]
        if pa.types.is_string(f.type):
            vals = [None if v is None else str(v) for v in vals]
        cols[f.name] = pa.array(vals, type=f.type)
    return pa.table(cols, schema=schema)


def _finish_table(tbl: Any, idx: dict[str, Any]) -> None:
    n = tbl.count_rows()
    if n == 0:
        return
    if idx["hybrid"]:
        tbl.create_index("chunk_text", config=FTS(), replace=True)
    if n >= ANN_THRESHOLD:
        tbl.create_index(metric="cosine", vector_column_name="vector", replace=True)


async def sync(name: str) -> dict[str, Any]:
    idx = get(name)
    await asyncio.to_thread(require_table, idx, "CAN_READ")
    if idx["source"]["kind"] != "table":
        raise IndexOpError("Only indexes built from a table can be synced. Upload documents instead.")
    if idx["status"] == "building":
        raise IndexOpError("This index is already building", 409)
    store.update_index(name, status="building", error=None, progress=(0, 0))
    _spawn(name, _sync_table(name))
    return get(name)


# ---------- documents ----------

async def add_document(name: str, filename: str, data: bytes) -> dict[str, Any]:
    idx = get(name)
    if idx["source"]["kind"] != "documents":
        raise IndexOpError("This index is built from a table. Create a documents index to upload files.")
    suffix = Path(filename).suffix.lower()
    if suffix not in parse.SUPPORTED:
        raise IndexOpError(f"Unsupported file type '{suffix}'. Supported: {', '.join(parse.SUPPORTED)}")
    if not data or len(data) > MAX_UPLOAD:
        raise IndexOpError(f"Files must be between 1 byte and {MAX_UPLOAD // (1024 * 1024)} MB")
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(filename).name)[:120] or "document"
    directory = data_dir("vector", "uploads", name)
    doc = store.add_document(name, Path(filename).name, len(data), "")
    path = directory / f"{doc['id']}_{safe}"
    path.write_bytes(data)
    store.update_document(doc["id"], stored_path=str(path))
    store.update_index(name, status="building", error=None, progress=(0, 1))
    _spawn(name, _ingest(name, doc["id"], path), doc["id"])
    return store.get_document(name, doc["id"]) or doc


async def _discard_partial(name: str, doc_id: str) -> None:
    """Remove the chunks of a document whose processing failed half way, so the index never holds text of a file shown as an error."""
    try:
        tbl = await asyncio.to_thread(_table, name)
        await asyncio.to_thread(tbl.delete, f"doc_id = {_sql_str(doc_id)}")
        store.update_index(name, row_count=await asyncio.to_thread(tbl.count_rows))
    except Exception:  # noqa: BLE001 - the index may have been deleted meanwhile
        log.warning("could not discard partial chunks of %s in %s", doc_id, name)


def _settle_documents(name: str) -> None:
    """Back to ready once no uploaded file is left waiting; while some are, the index keeps showing as building."""
    if store.pending_documents(name):
        store.update_index(name, status="building", error=None, progress=None)
    else:
        store.update_index(name, status="ready", error=None, progress=None)


async def _ingest(name: str, doc_id: str, path: Path) -> None:
    async with _lock(name):
        try:
            idx = get(name)
            doc = store.get_document(name, doc_id)
            if doc is None:  # deleted while it waited for its turn
                _settle_documents(name)
                return
            store.update_index(name, status="building", error=None, progress=(0, 0))
            md = await parse.to_markdown(path)
            chunks = await asyncio.to_thread(chunking.chunk_text, md, idx["chunk_size"], idx["chunk_overlap"])
            if not chunks:
                raise IndexOpError("No text could be extracted from this file")
            if len(chunks) > MAX_DOC_CHUNKS:
                raise IndexOpError(f"This file is too large to index ({len(chunks):,} chunks; the limit is {MAX_DOC_CHUNKS:,}). Split it into smaller files.")
            tbl = await asyncio.to_thread(_table, name)
            store.update_index(name, progress=(0, len(chunks)))
            for i in range(0, len(chunks), BATCH):
                part = chunks[i:i + BATCH]
                vectors = await embedding.embed(idx["embedding"], [c["text"] for c in part])
                records = [{"doc_key": f"{doc_id}#{i + j}", "row_key": doc_id, "doc_id": doc_id, "source": doc["filename"], "section": c["section"],
                            "chunk_text": c["text"], "content_hash": hashlib.sha1(c["text"].encode()).hexdigest(), "vector": v}
                           for j, (c, v) in enumerate(zip(part, vectors))]
                await asyncio.to_thread(tbl.add, _to_arrow(records, tbl.schema))
                store.update_index(name, progress=(min(i + BATCH, len(chunks)), len(chunks)))
            await asyncio.to_thread(_finish_table, tbl, idx)
            store.update_document(doc_id, status="ready", chunks=len(chunks), error=None)
            store.update_index(name, row_count=await asyncio.to_thread(tbl.count_rows), last_synced_at=now_iso())
        except (embedding.EmbeddingError, IndexOpError, parse.ParseError) as e:
            await _discard_partial(name, doc_id)
            store.update_document(doc_id, status="error", error=str(e))
        except Exception as e:  # noqa: BLE001
            log.exception("document ingest failed: %s", doc_id)
            await _discard_partial(name, doc_id)
            store.update_document(doc_id, status="error", error=f"Unexpected error: {e}")
        _settle_documents(name)


async def delete_document(name: str, doc_id: str) -> None:
    get(name)
    doc = store.get_document(name, doc_id)
    if doc is None:
        raise IndexOpError("Document not found", 404)
    task = _doc_tasks.get(doc_id)
    if task is not None:  # still waiting or being processed: stop it instead of waiting for it to finish
        await _cancel([task])
    async with _lock(name):
        tbl = await asyncio.to_thread(_table, name)
        await asyncio.to_thread(tbl.delete, f"doc_id = {_sql_str(doc_id)}")
        if doc.get("stored_path"):
            Path(doc["stored_path"]).unlink(missing_ok=True)
        store.delete_document(doc_id)
        store.update_index(name, row_count=await asyncio.to_thread(tbl.count_rows))
        _settle_documents(name)


async def delete(name: str) -> None:
    get(name)
    await _cancel(list(_running.get(name, ())))  # stop builds and uploads still running instead of waiting for them
    async with _lock(name):
        try:
            _lance().drop_table(name)
        except Exception:  # noqa: BLE001 - the data may already be gone; the registry row must still be removable
            log.warning("vector data for %s was already missing", name)
        shutil.rmtree(data_dir("vector", "uploads", name), ignore_errors=True)
        store.delete_index(name)
    _locks.pop(name, None)
    _running.pop(name, None)


# ---------- query ----------

def _public(row: dict[str, Any], score: float) -> dict[str, Any]:
    meta = {k: v for k, v in row.items() if k not in HIDDEN_METADATA and not k.startswith("_") and k not in ("source",)}
    if not row.get("section"):
        meta.pop("section", None)
    return {"id": row["row_key"] if row.get("row_key") and not row.get("doc_id") else row["doc_key"], "text": row["chunk_text"], "score": round(float(score), 6),
            "metadata": meta, "source": row.get("source") or ""}


@dataclass(frozen=True)
class SearchColumn:
    """One column a search returns: `name` is how the SQL function and `columns` call it, `lance` the column of the Lance table (a filter is written over that one)."""
    name: str
    lance: str
    type: pa.DataType


_OWN_OUTPUT = ("id", "text", "source", "section", "score")  # what the SQL function names its own columns; a metadata column of that name is returned as metadata_<name>


def search_columns(idx: dict[str, Any]) -> list[SearchColumn]:
    """The columns a search of this index returns, in order: `id`, `text`, `source`, `section` (documents only) and the metadata columns of a table source with their own types.
    Never the vector or the internal keys."""
    documents = idx["source"]["kind"] == "documents"
    out = [SearchColumn("id", "doc_key" if documents else "row_key", pa.string()), SearchColumn("text", "chunk_text", pa.string()), SearchColumn("source", "source", pa.string())]
    if documents:
        out.append(SearchColumn("section", "section", pa.string()))
    for f in _table(idx["name"]).schema:
        if f.name not in SYSTEM_COLUMNS:
            out.append(SearchColumn(f"metadata_{f.name}" if f.name in _OWN_OUTPUT else f.name, f.name, f.type))
    return out


def flat_row(row: dict[str, Any], score: float, columns: list[SearchColumn]) -> dict[str, Any]:
    """A hit as one flat record of `columns` plus `score` (what `vector_search` returns)."""
    key = row["row_key"] if row.get("row_key") and not row.get("doc_id") else row["doc_key"]
    out = {c.name: key if c.name == "id" else row.get(c.lance) for c in columns}
    out["score"] = float(score)
    return out


def check_search(idx: dict[str, Any], *, text: str | None, vector: list[float] | None, mode: str) -> None:
    """The refusals every search shares, in the order a person should meet them. `vector` is a query vector the caller computed or was given."""
    if mode not in ("hybrid", "vector", "fulltext"):
        raise IndexOpError("mode must be hybrid, vector or fulltext")
    if mode != "vector" and not idx["hybrid"]:
        raise IndexOpError("This index has no full-text index. Use vector mode, or recreate it with hybrid search on.")
    if (mode != "vector" or vector is None) and not (text or "").strip():
        raise IndexOpError("The query is empty")
    if vector is not None and len(vector) != idx["dimension"]:
        raise IndexOpError(f"The query vector has {len(vector)} values, but index '{idx['name']}' has vectors of {idx['dimension']}")
    if idx["status"] == "building" and idx["row_count"] == 0:
        raise IndexOpError("The index is still building", 409)


async def embed_query(idx: dict[str, Any], text: str) -> list[float]:
    """The vector of `text` by the embedding model the index was built with, through the guarded gateway. Raises `embedding.EmbeddingError`."""
    return (await embedding.embed(idx["embedding"], [text]))[0]


def check_embedding(idx: dict[str, Any]) -> None:
    """Refuses with the setup message when the index's embedding model is not available now (removed, disabled or unreachable), before any query is embedded."""
    try:
        embedding.resolve(f"{idx['embedding']['source']}:{idx['embedding']['model']}")
    except embedding.EmbeddingError as e:
        raise IndexOpError(str(e)) from e


async def search_rows(idx: dict[str, Any], *, text: str | None, vector: list[float] | None, k: int, mode: str, flt: str | None = None) -> list[tuple[dict[str, Any], float]]:
    """The `k` best (row, score) pairs: `vector` (needed unless mode is fulltext) ranks by cosine similarity (score 1 - distance), `text` by full text. Callers have checked
    access (`require_table`) and the request (`check_search`); `flt` is a Lance predicate the caller has made safe."""
    tbl = await asyncio.to_thread(_table, idx["name"])
    if await asyncio.to_thread(tbl.count_rows) == 0:
        return []

    def run() -> list[tuple[dict[str, Any], float]]:
        if mode == "vector":
            q = tbl.search(vector).metric("cosine")
        elif mode == "fulltext":
            q = tbl.search(text, query_type="fts")
        else:
            q = tbl.search(query_type="hybrid").vector(vector).text(text).metric("cosine")
        if flt:
            q = q.where(flt)
        return [(r, (1 - r["_distance"]) if mode == "vector" else r.get("_score", r.get("_relevance_score", 0.0))) for r in q.limit(k).to_list()]

    try:
        return await asyncio.to_thread(run)
    except Exception as e:  # noqa: BLE001 - lance reports a bad filter or a missing FTS index as a generic error
        reason = re.sub(r",\s*/\S+.*$", "", str(e).splitlines()[0])  # lance appends the source path of its own library
        raise IndexOpError(f"Search failed: {reason[:300]}") from e


async def query(name: str, text: str, k: int = 5, mode: str = "hybrid", flt: str | None = None) -> dict[str, Any]:
    idx = get(name)
    await asyncio.to_thread(require_table, idx, "CAN_READ")
    check_search(idx, text=text, vector=None, mode=mode)
    k = max(1, min(k, 50))
    t0 = time.perf_counter()
    try:
        vec = await embed_query(idx, text) if mode != "fulltext" else None
    except embedding.EmbeddingError as e:
        raise IndexOpError(str(e)) from e
    rows = await search_rows(idx, text=text, vector=vec, k=k, mode=mode, flt=flt)
    return {"hits": [_public(r, s) for r, s in rows], "mode": mode, "elapsed_ms": round((time.perf_counter() - t0) * 1000)}


def preview(name: str, limit: int = 20) -> dict[str, Any]:
    idx = get(name)
    require_table(idx, "CAN_READ")
    tbl = _table(name)
    hidden = {"vector", "content_hash", "doc_key", "doc_id", *(("row_key",) if idx["source"]["kind"] == "documents" else ())}
    cols = [f.name for f in tbl.schema if f.name not in hidden]
    rows = tbl.search().select(cols).limit(max(1, min(limit, 200))).to_arrow().to_pylist()
    show = [c for c in cols if any(r.get(c) not in (None, "") for r in rows)] or cols
    return {"columns": show, "rows": [[r.get(c) for c in show] for r in rows]}


def recover() -> None:
    """After a restart: mark interrupted work and drop the chunks of files that were cut off half way."""
    for name, doc_id in store.mark_interrupted():
        try:
            tbl = _table(name)
            tbl.delete(f"doc_id = {_sql_str(doc_id)}")
            store.update_index(name, row_count=tbl.count_rows())
        except Exception:  # noqa: BLE001 - the index data may be gone; the document already shows its error
            log.warning("could not discard partial chunks of %s in %s", doc_id, name)
