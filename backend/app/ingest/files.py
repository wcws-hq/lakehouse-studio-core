# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tabular file readers on top of DuckDB: schema inference, previews and Arrow batches for dlt.

Each file is read by a short-lived in-memory DuckDB connection. Nothing here touches warehouse.duckdb.
"""
import codecs
import re
from pathlib import Path
from typing import Any, Iterator

import dlt
import duckdb
import pyarrow as pa

from app.ingest.errors import IngestError

FORMAT_BY_SUFFIX = {".csv": "csv", ".tsv": "tsv", ".txt": "csv", ".json": "json", ".jsonl": "jsonl", ".ndjson": "jsonl",
                    ".parquet": "parquet", ".xlsx": "xlsx"}
_COMPRESSION = {".gz", ".zst"}
NESTED = re.compile(r"^(STRUCT|MAP|UNION)\b|\[\]$|\[\d+\]$")
BATCH_ROWS = 100_000
_MAX_ROW_BYTES = 268_435_456
_MAX_ROW_BYTES_ENCODED = 134_217_727


def detect_format(filename: str) -> str:
    p = Path(filename.lower())
    if p.suffix in _COMPRESSION:
        p = Path(p.stem)
    fmt = FORMAT_BY_SUFFIX.get(p.suffix)
    if fmt is None:
        if p.suffix == ".xls":
            raise IngestError("Old .xls workbooks are not supported. Save the file as .xlsx or CSV and upload it again.")
        raise IngestError(f"Unsupported file type '{p.suffix or filename}'. Upload CSV, TSV, JSON, JSON Lines, Parquet or Excel (.xlsx) files.")
    return fmt


def _lit(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _connect(fmt: str) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    if fmt == "xlsx":
        try:
            con.execute("INSTALL excel")
            con.execute("LOAD excel")
        except duckdb.Error as e:
            con.close()
            raise IngestError(f"Excel files need DuckDB's excel extension, which could not be loaded ({e}). "
                              "Run `INSTALL excel` once while online, or save the workbook as CSV.") from e
    return con


def _csv_encoding(path: str) -> str | None:
    """DuckDB reads UTF-8 by default. UTF-16 files (by their byte order mark) and legacy single-byte files (text that is not valid UTF-8) need an explicit encoding."""
    if Path(path.lower()).suffix in _COMPRESSION:
        return None
    with open(path, "rb") as f:
        head = f.read(1 << 20)
    if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head, final=False)
    except UnicodeDecodeError:
        return "latin-1"
    return None


def relation(path: str, fmt: str, delimiter: str | None, header: bool, sheet: str | None) -> str:
    """SQL table function reading one file."""
    p = _lit(path)
    if fmt in ("csv", "tsv"):
        delim = delimiter or ("\t" if fmt == "tsv" else None)
        encoding = _csv_encoding(path)
        # DuckDB's default row limit is 2 MB; Spark reads rows of any length. A transcoded file (encoding=) fails to open with "Invalid argument" at 128 MiB or more, so it gets one byte less.
        opts = [f"header={'true' if header else 'false'}", "auto_detect=true", "sample_size=-1", "null_padding=true", f"max_line_size={_MAX_ROW_BYTES_ENCODED if encoding else _MAX_ROW_BYTES}"]
        if delim:
            opts.append(f"delim={_lit(delim)}")
        if encoding:
            opts.append(f"encoding={_lit(encoding)}")
        return f"read_csv({p}, {', '.join(opts)})"
    if fmt == "jsonl":
        return f"read_json({p}, format='newline_delimited', auto_detect=true)"
    if fmt == "json":
        return f"read_json({p}, format='array', auto_detect=true)"
    if fmt == "parquet":
        return f"read_parquet({p})"
    if fmt == "xlsx":
        opts = [f"header={'true' if header else 'false'}"]
        if sheet:
            opts.append(f"sheet={_lit(sheet)}")
        return f"read_xlsx({p}, {', '.join(opts)})"
    raise IngestError(f"unsupported format '{fmt}'")


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


_PATH_IN_ERROR = re.compile(r"/[^\s\"']*/(?:\d{2}_)?([^/\s\"']+)")


def _wrap(e: duckdb.Error, what: str) -> IngestError:
    """DuckDB errors name the staged file by its absolute path; show only the file name."""
    message = _PATH_IN_ERROR.sub(r"\1", str(e).splitlines()[0])
    return IngestError(f"Could not read {what}: {message}")


def inspect(path: str, fmt: str, delimiter: str | None, header: bool, sheet: str | None, sample: int = 50) -> dict[str, Any]:
    """Inferred columns, a sample of rows and the total row count."""
    con = _connect(fmt)
    try:
        rel = relation(path, fmt, delimiter, header, sheet)
        try:
            desc = con.execute(f"DESCRIBE SELECT * FROM {rel}").fetchall()
            cur = con.execute(f"SELECT * FROM {rel} LIMIT {int(sample)}")
            names = [d[0] for d in cur.description]
            rows = cur.fetchall()
            total = con.execute(f"SELECT count(*) FROM {rel}").fetchone()[0]
        except duckdb.Error as e:
            if fmt == "json" and "array" in str(e).lower():
                raise IngestError("This JSON file is not an array of objects. If it has one object per line, upload it as .jsonl.") from e
            raise _wrap(e, "the file") from e
    finally:
        con.close()
    if fmt in ("json", "jsonl") and total == 0:
        raise IngestError("The file has no records to load.")
    columns = [{"source": d[0], "name": d[0], "type": d[1], "nested": bool(NESTED.search(d[1]))} for d in desc]
    return {"columns": columns, "sample": {"columns": names, "rows": [[_json(v) for v in r] for r in rows]}, "row_count": total}


def _json(v: Any) -> Any:
    from app.engines._util import json_safe

    return json_safe(v)


def select_sql(rel: str, columns: list[dict[str, Any]] | None, src_types: dict[str, str] | None) -> str:
    """SELECT over a relation applying the user's column choices: include, rename, cast."""
    if not columns:
        return f"SELECT * FROM {rel}"
    parts = []
    for c in columns:
        if not c["include"]:
            continue
        src = _q(c["source"])
        stype = (src_types or {}).get(c["source"], "")
        if c["type"] == "JSON":
            expr = f"to_json({src})::VARCHAR" if NESTED.search(stype) else f"CAST({src} AS VARCHAR)"
        elif NESTED.search(stype):
            expr = f"to_json({src})::VARCHAR"
        else:
            expr = f"CAST({src} AS {c['type']})"
        parts.append(f"{expr} AS {_q(c['name'])}")
    return f"SELECT {', '.join(parts)} FROM {rel}"


def source_types(con: duckdb.DuckDBPyConnection, rel: str) -> dict[str, str]:
    return {d[0]: d[1] for d in con.execute(f"DESCRIBE SELECT * FROM {rel}").fetchall()}


def _keep_naive_timestamps(table: pa.Table) -> Any:
    """dlt reads a timestamp column without a time zone as UTC and writes TIMESTAMPTZ. The hint keeps it a plain TIMESTAMP."""
    naive = {f.name: {"data_type": "timestamp", "timezone": False} for f in table.schema if pa.types.is_timestamp(f.type) and f.type.tz is None}
    return dlt.mark.with_hints(table, dlt.mark.make_hints(columns=naive)) if naive else table


def arrow_batches(path: str, fmt: str, delimiter: str | None, header: bool, sheet: str | None,
                  columns: list[dict[str, Any]] | None = None, extra: dict[str, Any] | None = None) -> Iterator[pa.Table]:
    """Read a file as Arrow tables, optionally applying column specs and adding constant columns."""
    con = _connect(fmt)
    try:
        rel = relation(path, fmt, delimiter, header, sheet)
        try:
            sql = select_sql(rel, columns, source_types(con, rel) if columns else None)
            reader = con.execute(sql).to_arrow_reader(BATCH_ROWS)
            for batch in reader:
                table = pa.Table.from_batches([batch])
                for k, v in (extra or {}).items():
                    table = table.append_column(k, pa.array([v] * table.num_rows))
                yield _keep_naive_timestamps(table)
        except duckdb.Error as e:
            raise _wrap(e, Path(path).name) from e
    finally:
        con.close()
