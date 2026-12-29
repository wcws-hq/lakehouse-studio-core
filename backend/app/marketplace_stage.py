# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Copy a shared table out of a Delta Sharing provider into one local parquet file, a batch at a time, so installing it never holds the table in memory.

Databricks mounts a share without copying it. This workspace copies the table into its warehouse, so the copy is bounded twice (limits in app/limits.py):

* Before anything is downloaded, the files the provider lists (their `size` and `stats.numRecords`, Delta Sharing protocol "Read Data from a Table") are added up. Over either
  ceiling the install is refused with 413 and the numbers. With `row_limit` only the leading files that hold that many rows count, which is what is downloaded.
* While the files stream in, the bytes that arrive and the rows that are read are counted against the same ceilings, so a provider that reports less than it sends is cut
  off at the ceiling, not at what it said.

Each data file goes to a temporary file in the staging folder (bytes counted as they arrive), is read in record batches of a few thousand rows, conformed to the table schema (partition
values added, missing columns null) and appended to one staging parquet file. The warehouse then loads that file with DuckDB, which streams it too. Peak memory is one batch
plus one row group of the provider's files, however large the table is. Nothing here touches the warehouse, so a failure at any point leaves the previous table as it was.

Tables served in the Delta response format (deletion vectors, column mapping) are read by the delta-kernel library the client ships, which hands back a record batch reader;
those files are downloaded by the library, so only the listed sizes and the rows read are bounded, not the bytes on the wire.
"""
import json
import os
import shutil
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import delta_kernel_rust_sharing_wrapper as kernel
import pyarrow as pa
import pyarrow.parquet as pq
from delta_sharing.protocol import Table
from delta_sharing.rest_client import DataSharingRestClient

from app import netsafe
from app.limits import install_limits

BATCH_ROWS = 16_384
CONNECT_SECONDS, READ_SECONDS = 10, 60
CHUNK_BYTES = 1 << 20
MAX_REDIRECTS = 4


class Refused(Exception):
    """The install is over a ceiling. `status` is the HTTP answer (413) and the message names the size, the ceiling and what to do."""

    def __init__(self, message: str, status: int = 413) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Limits:
    max_bytes: int
    max_rows: int

    @staticmethod
    def current() -> "Limits":
        return Limits(*install_limits())

    def describe(self) -> str:
        return f"{self.max_bytes // (1024 * 1024):,} MB and {self.max_rows:,} rows"


def _mb(n: int) -> str:
    return f"{n / (1024 * 1024):,.1f} MB"


def _how_to_fit(row_limit: int | None) -> str:
    first = "Lower row_limit" if row_limit else "Set row_limit to copy only the first rows"
    return f"{first}, or raise LAKEHOUSE_MAX_INSTALL_MB and LAKEHOUSE_MAX_INSTALL_ROWS on the server."


def _records(stats: Any) -> int | None:
    """numRecords of a file's stats (a JSON string), None when the provider gave none."""
    try:
        value = json.loads(stats)["numRecords"]
    except (TypeError, ValueError, KeyError):
        return None
    return int(value) if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def plan(entries: list[tuple[int, int | None]], row_limit: int | None) -> tuple[int, int, int | None]:
    """(how many leading files to read, their size, their rows or None when a file has no statistics) for the (size, numRecords) of every listed file. With `row_limit`
    reading stops at the first file that brings the known rows to it; a file without statistics keeps every later file in, because its rows are unknown."""
    taken = size = rows = 0
    known = True
    for file_size, file_rows in entries:
        if row_limit is not None and known and rows >= row_limit:
            break
        taken += 1
        size += max(0, file_size)
        if file_rows is None:
            known = False
        else:
            rows += file_rows
    if not known:
        return taken, size, None
    return taken, size, min(rows, row_limit) if row_limit is not None else rows


def check_declared(name: str, files: int, size: int, rows: int | None, limits: Limits, row_limit: int | None) -> None:
    """Refuse before downloading when what the provider reports is over a ceiling."""
    if size <= limits.max_bytes and (rows is None or rows <= limits.max_rows):
        return
    shown = f"{_mb(size)} in {files:,} file{'s' if files != 1 else ''}" + (f" and {rows:,} rows" if rows is not None else "")
    raise Refused(f"{name} is too large to install here: the provider reports {shown}, and the limit is {limits.describe()}. {_how_to_fit(row_limit)}")


class Budget:
    """Counts what arrives against the ceilings while a copy runs."""

    def __init__(self, name: str, limits: Limits, row_limit: int | None) -> None:
        self.name, self.limits, self.row_limit = name, limits, row_limit
        self.bytes = 0
        self.rows = 0

    def _over(self, what: str) -> Refused:
        return Refused(f"{self.name} grew past the install limit of {self.limits.describe()} while it was being copied ({what}), so nothing was installed. "
                       f"The provider reported less than it sent. {_how_to_fit(self.row_limit)}")

    def add_bytes(self, n: int) -> None:
        self.bytes += n
        if self.bytes > self.limits.max_bytes:
            raise self._over(f"more than {_mb(self.limits.max_bytes)} received")

    def add_rows(self, n: int) -> None:
        self.rows += n
        if self.rows > self.limits.max_rows:
            raise self._over(f"more than {self.limits.max_rows:,} rows read")


# ---------------------------------------------------------------- schema

_PRIMITIVE: dict[str, pa.DataType] = {
    "boolean": pa.bool_(), "byte": pa.int8(), "short": pa.int16(), "integer": pa.int32(), "long": pa.int64(), "float": pa.float32(), "double": pa.float64(),
    "string": pa.string(), "binary": pa.binary(), "date": pa.date32(), "timestamp": pa.timestamp("us", tz="UTC"), "timestamp_ntz": pa.timestamp("us"),
}


def arrow_type(spark: Any) -> pa.DataType:
    """The Arrow type of a Spark SQL JSON type, for a column no file carries (a partition column, or one added after the first files were written)."""
    if isinstance(spark, str):
        if spark in _PRIMITIVE:
            return _PRIMITIVE[spark]
        if spark.startswith("decimal"):
            precision, scale = (spark[len("decimal"):].strip("()") or "10,0").split(",")
            return pa.decimal128(int(precision), int(scale))
    elif isinstance(spark, dict):
        kind = spark.get("type")
        if kind == "array":
            return pa.list_(arrow_type(spark["elementType"]))
        if kind == "map":
            return pa.map_(arrow_type(spark["keyType"]), arrow_type(spark["valueType"]))
        if kind == "struct":
            return pa.struct([pa.field(f["name"], arrow_type(f["type"])) for f in spark.get("fields", [])])
    raise ValueError(f"Could not parse the column type {spark!r}")


def target_schema(fields: list[dict[str, Any]], physical: pa.Schema | None) -> pa.Schema:
    """The columns of the table in the provider's order. A column the first file carries keeps that file's type (what pandas gave before); any other takes the Spark type."""
    seen = {name.lower(): physical.field(i).type for i, name in enumerate(physical.names)} if physical is not None else {}
    return pa.schema([pa.field(f["name"], seen.get(f["name"].lower()) or arrow_type(f["type"])) for f in fields])


def _constant(value: Any, kind: pa.DataType, n: int) -> pa.Array:
    if value is None or value == "":
        return pa.nulls(n, kind)
    return pa.repeat(pa.scalar(str(value), pa.string()).cast(kind), n)


def conform(batch: pa.RecordBatch, partition_values: dict[str, Any], schema: pa.Schema) -> pa.RecordBatch:
    """The batch of one file as the columns of the table: a column the file lacks is its partition value, or null; one of another type is cast."""
    present = {name.lower(): i for i, name in enumerate(batch.schema.names)}
    partitions = {k.lower(): v for k, v in (partition_values or {}).items()}
    columns = []
    for field in schema:
        i = present.get(field.name.lower())
        if i is not None:
            column = batch.column(i)
            columns.append(column if column.type == field.type else column.cast(field.type))
        elif field.name.lower() in partitions:
            columns.append(_constant(partitions[field.name.lower()], field.type, batch.num_rows))
        else:
            columns.append(pa.nulls(batch.num_rows, field.type))
    return pa.RecordBatch.from_arrays(columns, schema=schema)


# ---------------------------------------------------------------- copy

def _download(session: Any, url: str, dest: Path, budget: Budget) -> None:
    """One data file to `dest`, in chunks, counted against the ceiling as they arrive."""
    with session.get(url, stream=True, timeout=(CONNECT_SECONDS, READ_SECONDS)) as r:
        r.raise_for_status()
        with open(dest, "wb") as out:
            for chunk in r.iter_content(CHUNK_BYTES):
                budget.add_bytes(len(chunk))
                out.write(chunk)


def _parquet_batches(files: list[Any], fields: list[dict[str, Any]], budget: Budget, folder: Path) -> Iterator[pa.RecordBatch]:
    """The record batches of the listed files, one file on disk at a time, as the columns of the table."""
    schema: pa.Schema | None = None
    session = netsafe.requests_session(timeout=(CONNECT_SECONDS, READ_SECONDS))
    session.max_redirects = MAX_REDIRECTS
    try:
        for n, f in enumerate(files):
            part = folder / f"file{n}.parquet"
            try:
                _download(session, f.url, part, budget)
                parquet = pq.ParquetFile(part)
                if schema is None:
                    schema = target_schema(fields, parquet.schema_arrow)
                for batch in parquet.iter_batches(batch_size=BATCH_ROWS):
                    yield conform(batch, f.partition_values, schema)
                parquet.close()
            finally:
                part.unlink(missing_ok=True)
    finally:
        session.close()


def _limited(batches: Iterable[pa.RecordBatch], budget: Budget, row_limit: int | None) -> Iterator[pa.RecordBatch]:
    """The batches up to `row_limit` rows (all of them without one), counted against the ceiling; the source is closed when the limit stops it."""
    with closing(batches) as source:  # type: ignore[type-var]
        for batch in source:
            if row_limit is not None:
                batch = batch.slice(0, row_limit - budget.rows)
            budget.add_rows(batch.num_rows)
            yield batch
            if row_limit is not None and budget.rows >= row_limit:
                return


def _write(dest: Path, batches: Iterable[pa.RecordBatch], empty: pa.Schema) -> None:
    """Append the batches to the parquet file `dest`; with none, a file of the schema alone."""
    writer: pq.ParquetWriter | None = None
    try:
        for batch in batches:
            writer = writer or pq.ParquetWriter(dest, batch.schema)
            writer.write_batch(batch)
    finally:
        if writer is not None:
            writer.close()
    if writer is None:
        pq.write_table(empty.empty_table(), dest)


def _copy_parquet(rest: DataSharingRestClient, table: Table, row_limit: int | None, limits: Limits, name: str, dest: Path) -> int:
    response = rest.list_files_in_table(table, limitHint=row_limit)
    files = response.add_files
    taken, size, rows = plan([(f.size, _records(f.stats)) for f in files], row_limit)
    check_declared(name, taken, size, rows, limits, row_limit)
    fields = json.loads(response.metadata.schema_string)["fields"]
    budget = Budget(name, limits, row_limit)
    _write(dest, _limited(_parquet_batches(files[:taken], fields, budget, dest.parent), budget, row_limit), target_schema(fields, None))
    return budget.rows


def _delta_entry(line: str) -> tuple[int, int | None]:
    try:
        add = json.loads(line)["file"]["deltaSingleAction"]["add"]
        return int(add.get("size") or 0), _records(add.get("stats"))
    except (ValueError, KeyError, TypeError):
        return 0, None


def _snapshot(folder: str, lines: list[str]) -> str:
    """The Delta log the kernel reads: protocol, metadata and one add action per file, from the delta-format lines of the response."""
    log_dir = os.path.join(folder, "_delta_log")
    os.makedirs(log_dir)
    protocol, metadata, *files = [json.loads(line) for line in lines]
    with open(os.path.join(log_dir, "0".zfill(20) + ".json"), "w") as out:
        for action in ({"protocol": protocol["protocol"]["deltaProtocol"]}, {"metaData": metadata["metaData"]["deltaMetadata"]}, *(f["file"]["deltaSingleAction"] for f in files)):
            out.write(json.dumps(action) + "\n")
    return "file:///" + folder


def _copy_delta(rest: DataSharingRestClient, table: Table, row_limit: int | None, limits: Limits, name: str, dest: Path) -> int:
    rest.set_delta_format_header()
    try:
        response = rest.list_files_in_table(table, limitHint=row_limit)
    finally:
        rest.remove_delta_format_header()
    head, files = list(response.lines[:2]), list(response.lines[2:])
    taken, size, rows = plan([_delta_entry(line) for line in files], row_limit)
    check_declared(name, taken, size, rows, limits, row_limit)
    budget = Budget(name, limits, row_limit)
    folder = tempfile.mkdtemp(prefix="delta-", dir=dest.parent)
    try:
        path = _snapshot(folder, head + files[:taken])
        interface = kernel.PythonInterface(path)
        reader = kernel.ScanBuilder(kernel.Table(path).snapshot(interface)).build().execute(interface)
        _write(dest, _limited(reader, budget, row_limit), reader.schema)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return budget.rows


def copy_table(rest: DataSharingRestClient, table: Table, row_limit: int | None, dest: Path, limits: Limits | None = None) -> int:
    """Write the rows of a shared table (at most `row_limit`) to the parquet file `dest` and return how many. Raises Refused when the table is over a ceiling, before any file
    is downloaded when the provider's listing already shows it. `rest` is the guarded REST client of the provider."""
    name = f"{table.share}.{table.schema}.{table.name}"
    limits = limits or Limits.current()
    copy = _copy_delta if rest.autoresolve_query_format(table) == DataSharingRestClient.DELTA_FORMAT else _copy_parquet
    return copy(rest, table, row_limit, limits, name, dest)
