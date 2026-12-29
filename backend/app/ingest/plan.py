# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""How one table of a database pipeline is read in one pass: its mode, where reading starts, and the key ranges it is cut into.

Pure decisions, no source or target access: `sources.probe` brings what the source says, `decide` turns it into a plan that is stored with the table's task and never changes
during the pass (a chunk that is retried reads exactly the rows it read before).

Modes, chosen per table and recorded with its task:

* `incremental`: the table has a cursor column the reader can order. The first load reads everything up to the cursor's high-water mark seen when the table was planned and
  records that mark; later passes read only rows past it. With merge a small overlap window is re-read and merged by primary key, so rows that committed late (an `updated_at`
  stamped a minute before the commit) are not missed: 5 minutes for a timestamp or date cursor, none for a number (a number is re-read from the mark itself). With append the
  next pass starts strictly after the mark, because re-reading would repeat rows; a row that appears later with exactly the mark's value is not seen.
* `full`: no cursor, a cursor the reader cannot order, or replace mode. Every pass reads the whole table. Merge upserts it by key; append adds it again; replace rebuilds it.

A table in append mode without a primary key can only be appended (by cursor, or in full). Nothing is ever deduplicated without a key.

A cursor that went backwards (the source table was dropped or recreated) and an owner's full reload rebuild the target table from the source instead of adding to it.
A table estimated above the split threshold is read in key ranges when it is read from the start: a numeric or temporal primary key (else the cursor) is cut into ranges of
about `chunk_rows` rows or `chunk_bytes` bytes, whichever is fewer rows. Estimates are advisory; the ranges together always cover the whole key space.
"""
import hashlib
import json
import math
import secrets
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from app.ingest.errors import IngestError

OVERLAP = timedelta(minutes=5)
MAX_CHUNKS = 20_000
UNKNOWN_CHUNK_BYTES = 64 * 1024 * 1024  # what a table whose size the source cannot tell is assumed to stage per chunk, for the disk budget only

Chunks = list[tuple[int, Any, Any]]


def signature(t: dict[str, Any]) -> str:
    """What a table's high-water mark depends on: change any of it and the table starts over."""
    return hashlib.sha1(json.dumps([t.get("schema_name"), t["name"], t.get("cursor"), list(t.get("primary_key") or [])]).encode()).hexdigest()[:16]


def encode(v: Any) -> Any:
    """A cursor or key value as JSON (numbers as they are; dates, times and decimals tagged)."""
    if v is None or (isinstance(v, (int, float)) and not isinstance(v, bool)):
        return v
    if isinstance(v, Decimal):
        return {"t": "decimal", "v": str(v)}
    if isinstance(v, datetime):
        return {"t": "datetime", "v": v.isoformat()}
    if isinstance(v, date):
        return {"t": "date", "v": v.isoformat()}
    raise IngestError(f"A cursor or key value of type {type(v).__name__} cannot be used to order or split a table")


def decode(j: Any) -> Any:
    if not isinstance(j, dict):
        return j
    return {"decimal": Decimal, "datetime": datetime.fromisoformat, "date": date.fromisoformat}[j["t"]](j["v"])


def show(v: Any) -> str | None:
    """A value as the status table shows it."""
    if v is None:
        return None
    return v.isoformat(sep=" ") if isinstance(v, datetime) else str(v)


def boundaries(lo: Any, hi: Any, n: int) -> list[Any]:
    """Up to n - 1 increasing cut points between lo and hi: chunk i holds the keys from the previous cut point (the first chunk from the start) up to the next (the last chunk
    to the end). Fewer when the span is too small to cut that many times."""
    if n < 2 or lo is None or hi is None or not lo < hi:
        return []
    if isinstance(lo, int) and isinstance(hi, int):
        span = hi - lo + 1
        points = [lo + span * i // n for i in range(1, n)]
    elif isinstance(lo, (datetime, date)):
        delta = hi - lo
        points = [lo + delta * i / n for i in range(1, n)] if isinstance(lo, datetime) else [lo + timedelta(days=delta.days * i // n) for i in range(1, n)]
    else:
        points = [lo + (hi - lo) * i / n for i in range(1, n)]
    out: list[Any] = []
    for p in points:
        if lo < p <= hi and (not out or p > out[-1]):
            out.append(p)
    return out


def decide(t: dict[str, Any], probe: Any, watermark: Any, *, target_mode: str, force_full: bool, threshold: int, chunk_rows: int, chunk_bytes: int) -> tuple[dict[str, Any], Chunks]:
    """The plan of one table and its chunks (index, low bound, high bound as JSON; None is an open end). `watermark` is the table's recorded high-water mark, decoded, or
    None. Raises IngestError for a table the pipeline's mode cannot load."""
    name = t["name"]
    cursor = t.get("cursor") or None
    has_key = bool(t.get("primary_key"))
    notes: list[str] = []
    mode = "full"
    if target_mode == "merge" and not has_key:
        raise IngestError(f"Merge into '{name}' needs key columns. Set the primary key for this table.")
    if target_mode == "replace":
        notes.append("Replace mode reloads the whole table every run.")
    elif not cursor:
        notes.append("No cursor column: every run reads the whole table.")
    elif cursor not in probe.columns:
        notes.append(f"Cursor column {cursor} is not in the source table: every run reads the whole table.")
    elif probe.cursor_kind is None:
        notes.append(f"Cursor column {cursor} has a type that cannot be ordered: every run reads the whole table.")
    else:
        mode = "incremental"
    if target_mode == "append" and not has_key:
        notes.append("No primary key: rows cannot be matched, so this table is only appended" + (" by cursor, and changed rows are not detected." if mode == "incremental"
                                                                                               else " in full on every run, which adds rows already loaded again."))
    top = probe.high_water
    reset = target_mode == "replace" or force_full
    if force_full:
        notes.append("Full reload requested: the table is rebuilt from the source.")
    start, skip = None, False
    if mode == "incremental" and watermark is not None and not force_full:
        try:
            backwards = top is not None and top < watermark
        except TypeError as e:
            raise IngestError(f"The cursor of '{name}' now returns values that cannot be compared with the last one read ({type(top).__name__} and {type(watermark).__name__})") from e
        if backwards:
            reset = True
            notes.append("The cursor went backwards (the source table was dropped or recreated), so the table is reloaded in full and rebuilt.")
        elif target_mode != "replace":
            overlap = OVERLAP if target_mode == "merge" and probe.cursor_kind == "temporal" else None
            start = watermark - overlap if overlap else watermark
            skip = top is not None and top == watermark and (target_mode == "append" or probe.cursor_kind == "numeric")
    elif mode == "incremental" and not reset:
        notes.append("First load: reads the whole table; later runs read only rows past the cursor.")
    chunks: Chunks = []
    cut: list[Any] = []
    if (start is None and not skip and probe.split and probe.rows is not None and probe.rows >= threshold and probe.lo is not None and probe.hi is not None):
        per = max(1, min(chunk_rows, chunk_bytes // max(1, probe.row_bytes)))
        cut = boundaries(probe.lo, probe.hi, min(MAX_CHUNKS, max(1, math.ceil(probe.rows / per))))
    if not skip:
        edges = [None, *cut, None]
        chunks = [(i, encode(edges[i]), encode(edges[i + 1])) for i in range(len(edges) - 1)]
    per_chunk_rows = min(probe.rows, math.ceil(probe.rows / max(1, len(chunks)))) if probe.rows is not None and chunks else None
    plan = {"cursor": cursor if probe.cursor_kind else None, "start": encode(start), "strict": target_mode == "append", "high_water": encode(top), "split": probe.split if len(cut) else None,
            "reset": reset, "skip": skip, "rows": probe.rows, "row_bytes": probe.row_bytes, "uid": secrets.token_hex(4), "build": None,
            "chunk_bytes": per_chunk_rows * probe.row_bytes if per_chunk_rows is not None else UNKNOWN_CHUNK_BYTES}
    return {**plan, "mode": mode, "note": " ".join(notes)}, chunks


def commit_mode(plan: dict[str, Any], target_mode: str) -> str:
    """What the write of a chunk of this table is: a table rebuilt in one piece is replaced, a table rebuilt from key ranges is written to its build table (the sink treats a
    build write as an append and the swap as a replace), anything else is the pipeline's own mode."""
    return "replace" if plan["reset"] and not plan["build"] else target_mode


def commit_id(pipeline_id: int, generation: int, plan: dict[str, Any], table: str, chunk: int) -> str:
    """Names one write for the target's marker table: the same pass, plan, table and chunk always give the same id."""
    return f"p{pipeline_id}:g{generation}:{plan['uid']}:{table}:{chunk}"
