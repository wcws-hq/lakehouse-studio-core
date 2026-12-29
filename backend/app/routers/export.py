# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Downloads of query results as CSV, TSV, Excel, JSON and Parquet.

* `POST /api/export/query` re-runs a statement WITHOUT the editor's display limit and answers with the file. It goes through the same
  governed engine path as `/api/sql/execute` (data policy masks and row filters, read-only environment rules, authentication, the query
  history with source `Export`, the audit log), so a download can never show more than the screen could. Only statements that read are
  exported: re-running an INSERT to download it would write twice.
* `POST /api/export/rows` writes rows the caller already has on screen (the grid's filtered, sorted, visible columns) in any format,
  which is how Excel and Parquet "displayed rows" downloads work without a spreadsheet library in the browser.
* Rows are fetched from the engine in batches and parked in an unnamed temporary file under the environment's data directory. The
  warehouse lock is held for the query and that fetch only; the download is streamed from the temporary file afterwards, so a slow
  client never blocks dbt or other queries, and memory stays flat whatever the size.
* `GET /api/export/jobs/{id}` reports rows fetched so far and `POST /api/export/jobs/{id}/cancel` stops a run between batches, for the
  progress toast. The id is chosen by the client (`export_id`).

Cells that a spreadsheet would read as a formula (text starting with = + - @, tab or carriage return) are written with a leading
single quote in CSV, TSV and Excel. Numbers, dates and other typed values are never touched.

LAKEHOUSE_EXPORT_MAX_ROWS (default 1,000,000) is both the default and the ceiling of `max_rows`; a result that has more rows is cut at
the cap, and the response says so in `X-Export-Truncated`. Excel sheets hold 1,048,575 data rows, so a larger result (only possible with
a raised cap) continues on extra sheets with the header repeated.
"""
import asyncio
import csv
import importlib.util
import io
import json
import math
import os
import pickle
import re
import tempfile
import threading
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Iterator, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import AliasChoices, BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app import workspace_settings
from app.engines import EngineError, default_engine_name
from app.env import sqlguard
from app.governance.rewrite import DataPolicyDenied
from app.paths import data_dir
from app.routers import warehouses
from app.ops import hooks, quotas
from app.pagination_routes import bounded
from app.routers.settings import audit, current_principal, store_errors
from app.routers.sql import ParamValue, _json_value, bind_params, run_batches_and_log
from app.stores import compute

router = APIRouter(prefix="/api/export", tags=["export"])

EXPORT_SOURCE = "Export"
BATCH_ROWS = 5000
CHUNK_BYTES = 1 << 20
XLSX_SHEET_ROWS = 1_048_575  # Excel allows 1,048,576 rows per sheet, one of them the header
XLSX_MAX_COLUMNS = 16_384
DEFAULT_MAX_ROWS = 1_000_000

Format = Literal["csv", "tsv", "xlsx", "json", "parquet"]
_FORMATS: dict[str, tuple[str, str, str]] = {  # id: (label, extension, content type)
    "csv": ("CSV", "csv", "text/csv; charset=utf-8"),
    "tsv": ("TSV", "tsv", "text/tab-separated-values; charset=utf-8"),
    "xlsx": ("Excel", "xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    "json": ("JSON", "json", "application/json"),
    "parquet": ("Parquet", "parquet", "application/vnd.apache.parquet"),
}


def max_rows_ceiling() -> int:
    try:
        return max(1, int(os.environ.get("LAKEHOUSE_EXPORT_MAX_ROWS", DEFAULT_MAX_ROWS)))
    except ValueError:
        return DEFAULT_MAX_ROWS


def parquet_available() -> bool:
    return importlib.util.find_spec("pyarrow") is not None


def _tmp_dir() -> str:
    return str(data_dir("tmp", "export"))


class ExportCancelled(EngineError):
    """The user stopped the export (or closed the connection) before all rows were fetched."""


# ------------------------------------------------------------------------------------------------ request models

class ExportQuery(BaseModel):
    statement: str
    engine: str | None = None
    warehouse_id: str | None = None  # run on this SQL warehouse (its engine, permissions and query log) instead of a bare engine
    schema_name: str | None = Field(None, validation_alias=AliasChoices("schema_name", "schema"))
    params: dict[str, ParamValue] = {}
    format: Format = "csv"
    filename: str | None = Field(None, max_length=200)
    max_rows: int | None = Field(None, ge=1)
    bom: bool = False  # UTF-8 byte order mark for CSV and TSV, so Excel opens non-ASCII text correctly
    sheet: str | None = Field(None, max_length=60)
    export_id: str | None = Field(None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class ExportColumn(BaseModel):
    name: str
    type: str | None = None


class ExportRows(BaseModel):
    columns: list[ExportColumn]
    rows: list[list[Any]]
    format: Format = "csv"
    filename: str | None = Field(None, max_length=200)
    bom: bool = False
    sheet: str | None = Field(None, max_length=60)


# ------------------------------------------------------------------------------------------------ values and cells

_NUMBER_TEXT = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
INT64_MIN, INT64_MAX = -(2 ** 63), 2 ** 63 - 1
EXCEL_EXACT_INT = 2 ** 53
_ILLEGAL_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f]")


def guard(text: str) -> str:
    """Text a spreadsheet would run as a formula gets a leading single quote. Plain numbers cannot be formulas and stay as they are."""
    if text and text[0] in "=+-@\t\r" and not _NUMBER_TEXT.fullmatch(text):
        return "'" + text
    return text


def text_of(v: Any, guarded: bool) -> str:
    """The text of one cell in CSV, TSV and Excel text columns; `guarded` adds the formula guard (not wanted for JSON or Parquet)."""
    if v is None:
        return ""
    if isinstance(v, str):
        s = v
    elif isinstance(v, bool):
        s = "true" if v else "false"
    elif isinstance(v, int):
        s = str(v)
    elif isinstance(v, float):
        s = "NaN" if v != v else "Infinity" if v == float("inf") else "-Infinity" if v == float("-inf") else repr(v)
    elif isinstance(v, Decimal):
        s = format(v, "f") if v.is_finite() else str(v)
    elif isinstance(v, datetime):
        s = v.isoformat(sep=" ")
    elif isinstance(v, (date, dtime)):
        s = v.isoformat()
    elif isinstance(v, (bytes, bytearray)):
        s = "0x" + bytes(v).hex()
    elif isinstance(v, (list, tuple, dict)):
        s = json.dumps(_json_value(v), ensure_ascii=False)
    else:
        s = str(v)
    return guard(s) if guarded else s


# ------------------------------------------------------------------------------------------------ frames

class Frame:
    """Column names plus rows that can be read more than once, in batches (the Excel and Parquet writers profile before they write)."""

    def __init__(self, columns: list[str], batches: Callable[[], Iterator[list[list[Any]]]], rows: int, close: Callable[[], None] = lambda: None) -> None:
        self.columns, self.batches, self.rows, self.close = columns, batches, rows, close


class Spool:
    """Rows fetched from an engine, written as pickled batches to an unnamed temporary file (our own data, read back by us only)."""

    def __init__(self) -> None:
        self._file = tempfile.TemporaryFile(dir=_tmp_dir())
        self.columns: list[str] = []
        self.rows = 0

    def add(self, columns: list[str], rows: list[list[Any]]) -> None:
        self.columns = columns
        pickle.dump(rows, self._file, protocol=pickle.HIGHEST_PROTOCOL)
        self.rows += len(rows)

    def _batches(self) -> Iterator[list[list[Any]]]:
        self._file.seek(0)
        while True:
            try:
                yield pickle.load(self._file)
            except EOFError:
                return

    def frame(self) -> Frame:
        return Frame(self.columns, self._batches, self.rows, self._file.close)

    def close(self) -> None:
        self._file.close()


def memory_frame(columns: list[str], rows: list[list[Any]]) -> Frame:
    def batches() -> Iterator[list[list[Any]]]:
        for i in range(0, len(rows), BATCH_ROWS):
            yield rows[i:i + BATCH_ROWS]
    return Frame(columns, batches, len(rows))


# ------------------------------------------------------------------------------------------------ column types

@dataclass
class ColumnProfile:
    kinds: set[str] = field(default_factory=set)
    scale: int = 0  # most decimal places seen
    int_digits: int = 1  # most digits before the decimal point seen
    aware: bool = False  # some timestamp carries a time zone
    big: bool = False  # some integer does not fit 64 bits
    width: int = 8  # characters, for the Excel column width

    @property
    def kind(self) -> str:
        k = self.kinds
        if not k:
            return "text"
        if len(k) == 1:
            only = next(iter(k))
            if only == "decimal" and self.int_digits + self.scale > 38:
                return "text"
            if only == "int" and self.big and self.int_digits > 38:
                return "text"
            return only
        if k == {"int", "float"} or k == {"float", "decimal"}:
            return "float"
        if k == {"int", "decimal"}:
            return "decimal" if self.int_digits + self.scale <= 38 else "text"
        if k == {"date", "datetime"}:
            return "datetime"
        return "text"


def _kind_of_type(t: type) -> str | None:
    if t is type(None):
        return None
    if issubclass(t, bool):
        return "bool"
    if issubclass(t, int):
        return "int"
    if issubclass(t, float):
        return "float"
    if issubclass(t, Decimal):
        return "decimal"
    if issubclass(t, str):
        return "text"
    if issubclass(t, datetime):
        return "datetime"
    if issubclass(t, date):
        return "date"
    if issubclass(t, dtime):
        return "time"
    if issubclass(t, (bytes, bytearray)):
        return "binary"
    if issubclass(t, (list, tuple, dict)):
        return "json"
    return "text"


def profile(frame: Frame, sample_widths: int = 1000) -> list[ColumnProfile]:
    """One pass over the rows: the value kinds in every column (so Excel and Parquet get real column types) and a width estimate."""
    infos = [ColumnProfile(width=min(60, max(8, len(c) + 2))) for c in frame.columns]
    seen = 0
    for batch in frame.batches():
        for info, col in zip(infos, zip(*batch)):
            types = set(map(type, col))
            for t in types:
                kind = _kind_of_type(t)
                if kind:
                    info.kinds.add(kind)
            if int in types:
                widest = max(abs(v) for v in col if type(v) is int)
                info.big = info.big or widest > INT64_MAX
                info.int_digits = max(info.int_digits, len(str(widest)))
            if "decimal" in info.kinds:
                for v in col:
                    if type(v) is Decimal and v.is_finite():
                        _, digits, exp = v.as_tuple()
                        info.scale = max(info.scale, -int(exp))
                        info.int_digits = max(info.int_digits, len(digits) + int(exp))
            if "datetime" in info.kinds and not info.aware:
                info.aware = any(isinstance(v, datetime) and v.tzinfo is not None for v in col)
        if seen < sample_widths:
            for info, col in zip(infos, zip(*batch[:sample_widths - seen])):
                info.width = min(60, max(info.width, *(len(text_of(v, False)) + 2 for v in col)))
            seen += len(batch)
    return infos


# ------------------------------------------------------------------------------------------------ writers: text formats

def _csv_chunks(frame: Frame, delimiter: str, bom: bool) -> Iterator[bytes]:
    try:
        if bom:
            yield b"\xef\xbb\xbf"
        buf = io.StringIO()
        out = csv.writer(buf, delimiter=delimiter, lineterminator="\r\n")
        out.writerow([guard(c) for c in frame.columns])
        for batch in frame.batches():
            for row in batch:
                out.writerow([text_of(v, True) for v in row])
            yield buf.getvalue().encode("utf-8", "replace")
            buf.seek(0)
            buf.truncate(0)
        if buf.tell():
            yield buf.getvalue().encode("utf-8", "replace")
    finally:
        frame.close()


def _unique(names: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    out = []
    for n in names:
        seen[n] = seen.get(n, 0) + 1
        out.append(n if seen[n] == 1 else f"{n}_{seen[n]}")
    return out


def _json_chunks(frame: Frame) -> Iterator[bytes]:
    try:
        names = _unique(frame.columns)
        yield b"["
        first = True
        for batch in frame.batches():
            parts = [json.dumps({n: _json_value(v) for n, v in zip(names, row)}, ensure_ascii=False) for row in batch]
            if parts:
                yield (("\n" if first else ",\n") + ",\n".join(parts)).encode("utf-8", "replace")
                first = False
        yield b"\n]\n"
    finally:
        frame.close()


# ------------------------------------------------------------------------------------------------ writers: Excel

def _sheet_title(name: str | None, taken: set[str]) -> str:
    base = re.sub(r"[\[\]:*?/\\]+", " ", name or "").strip().strip("'") or "Results"
    base = base[:31]
    title, n = base, 1
    while title.lower() in taken:
        n += 1
        suffix = f" ({n})"
        title = base[:31 - len(suffix)] + suffix
    taken.add(title.lower())
    return title


def _excel_time(v: Any) -> Any:
    """Excel has no time zones and no dates before 1900: aware values become UTC, earlier ones return None (written as text)."""
    if isinstance(v, datetime):
        if v.tzinfo is not None:
            v = v.astimezone(timezone.utc).replace(tzinfo=None)
        return v if v.year >= 1900 else None
    if isinstance(v, date):
        return v if v.year >= 1900 else None
    return v


def write_xlsx(frame: Frame, out: Any, sheet: str | None) -> None:
    import xlsxwriter

    if len(frame.columns) > XLSX_MAX_COLUMNS:
        raise HTTPException(status_code=400, detail=f"Excel sheets hold {XLSX_MAX_COLUMNS:,} columns at most and this result has {len(frame.columns):,}. "
                                                    "Choose CSV or Parquet, or select fewer columns.")
    infos = profile(frame)
    kinds = [i.kind for i in infos]
    wb = xlsxwriter.Workbook(out, {"constant_memory": True, "tmpdir": _tmp_dir(), "strings_to_formulas": False, "strings_to_urls": False,
                                   "strings_to_numbers": False, "use_zip64": True})
    try:
        head = wb.add_format({"bold": True, "bg_color": "#EEF1F5", "bottom": 1, "valign": "top"})
        fmt_datetime = wb.add_format({"num_format": "yyyy-mm-dd hh:mm:ss"})
        fmt_date = wb.add_format({"num_format": "yyyy-mm-dd"})
        fmt_time = wb.add_format({"num_format": "hh:mm:ss"})
        fmt_decimal = {i: wb.add_format({"num_format": "0" + ("." + "0" * info.scale if info.scale else "")}) for i, info in enumerate(infos) if kinds[i] == "decimal"}
        taken: set[str] = set()
        state: dict[str, Any] = {"ws": None, "row": 0}

        def finish_sheet() -> None:
            ws = state["ws"]
            if ws is not None and frame.columns:
                ws.autofilter(0, 0, max(state["row"] - 1, 0), len(frame.columns) - 1)

        def start_sheet() -> None:
            finish_sheet()
            ws = wb.add_worksheet(_sheet_title(sheet, taken))
            for c, name in enumerate(frame.columns):
                ws.write_string(0, c, _excel_text(guard(name)), head)
                ws.set_column(c, c, infos[c].width)
            ws.freeze_panes(1, 0)
            state["ws"], state["row"] = ws, 1

        start_sheet()
        for batch in frame.batches():
            for row in batch:
                if state["row"] > XLSX_SHEET_ROWS:
                    start_sheet()
                ws, r = state["ws"], state["row"]
                for c, v in enumerate(row):
                    if v is None:
                        continue
                    k = kinds[c]
                    number = _excel_number(v) if k in ("int", "float", "decimal") else None
                    moment = _excel_time(v) if k in ("datetime", "date", "time") and isinstance(v, (datetime, date, dtime)) else None
                    if number is not None:
                        ws.write_number(r, c, number, fmt_decimal.get(c))
                    elif k == "bool" and isinstance(v, bool):
                        ws.write_boolean(r, c, v)
                    elif moment is not None:
                        ws.write_datetime(r, c, moment, fmt_datetime if isinstance(moment, datetime) else fmt_date if isinstance(moment, date) else fmt_time)
                    else:
                        ws.write_string(r, c, _excel_text(text_of(v, True)))
                state["row"] = r + 1
        finish_sheet()
    finally:
        wb.close()


def _excel_number(v: Any) -> float | None:
    """The number to write for a numeric cell, or None when Excel's 15 significant digits would change it (it is then written as text)."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return float(v) if -EXCEL_EXACT_INT <= v <= EXCEL_EXACT_INT else None
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, Decimal):
        return float(v) if v.is_finite() and len(v.as_tuple().digits) <= 15 else None
    return None


def _excel_text(s: str) -> str:
    """Control characters are not allowed in sheet XML."""
    return _ILLEGAL_XML.sub("", s)


# ------------------------------------------------------------------------------------------------ writers: Parquet

def write_parquet(frame: Frame, out: Any) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq

    infos = profile(frame)
    types: list[Any] = []
    makers: list[Callable[[Any], Any]] = []
    for info in infos:
        k = info.kind
        if k == "bool":
            types.append(pa.bool_()); makers.append(lambda v: v)
        elif k == "int":
            if info.big:
                types.append(pa.decimal128(38, 0)); makers.append(Decimal)
            else:
                types.append(pa.int64()); makers.append(lambda v: v)
        elif k == "float":
            types.append(pa.float64()); makers.append(lambda v: float(v))
        elif k == "decimal":
            types.append(pa.decimal128(max(1, min(38, info.int_digits + info.scale)), info.scale)); makers.append(_to_decimal)
        elif k == "datetime":
            types.append(pa.timestamp("us", tz="UTC" if info.aware else None)); makers.append(_to_datetime(info.aware))
        elif k == "date":
            types.append(pa.date32()); makers.append(lambda v: v)
        elif k == "time":
            types.append(pa.time64("us")); makers.append(lambda v: v)
        elif k == "binary":
            types.append(pa.binary()); makers.append(bytes)
        elif k == "json":
            types.append(pa.string()); makers.append(lambda v: json.dumps(_json_value(v), ensure_ascii=False))
        else:
            types.append(pa.string()); makers.append(lambda v: text_of(v, False))
    names = _unique(frame.columns)
    schema = pa.schema([pa.field(n, t) for n, t in zip(names, types)])
    with pq.ParquetWriter(out, schema, compression="zstd") as writer:
        for batch in frame.batches():
            cols = list(zip(*batch)) if batch else [()] * len(names)
            arrays = [pa.array([None if v is None else m(v) for v in col], type=t) for col, m, t in zip(cols, makers, types)]
            writer.write_table(pa.Table.from_arrays(arrays, schema=schema))


def _to_decimal(v: Any) -> Decimal | None:
    d = v if isinstance(v, Decimal) else Decimal(str(v))
    return d if d.is_finite() else None


def _to_datetime(aware: bool) -> Callable[[Any], Any]:
    def convert(v: Any) -> Any:
        if not isinstance(v, datetime):
            v = datetime(v.year, v.month, v.day)
        if aware:
            return v.replace(tzinfo=timezone.utc) if v.tzinfo is None else v.astimezone(timezone.utc)
        return v
    return convert


# ------------------------------------------------------------------------------------------------ responses

def safe_filename(name: str | None, fmt: str, default: str = "export") -> str:
    ext = _FORMATS[fmt][1]
    base = unicodedata.normalize("NFKC", name or "")
    base = re.sub(r"[\x00-\x1f\x7f/\\:*?\"<>|]+", "_", base)
    base = re.sub(r"\s+", " ", base).strip(" .")
    base = re.sub(r"\.(csv|tsv|xlsx|json|parquet)$", "", base, flags=re.I).strip(" .")
    return f"{base[:120] or default}.{ext}"


def _disposition(filename: str) -> str:
    ascii_name = re.sub(r"[^\x20-\x7e]", "_", filename).replace('"', "'")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"


def _file_chunks(f: Any) -> Iterator[bytes]:
    try:
        while chunk := f.read(CHUNK_BYTES):
            yield chunk
    finally:
        f.close()


def _build_file(frame: Frame, fmt: str, sheet: str | None) -> tuple[Any, int]:
    """Excel and Parquet cannot be written as a forward-only stream, so they are built in a temporary file whose size is then known."""
    f = tempfile.TemporaryFile(dir=_tmp_dir())
    try:
        if fmt == "xlsx":
            write_xlsx(frame, f, sheet)
        else:
            write_parquet(frame, f)
        size = f.tell()
        f.seek(0)
        return f, size
    except BaseException:
        f.close()
        raise
    finally:
        frame.close()


async def _respond(frame: Frame, fmt: str, filename: str | None, bom: bool, sheet: str | None, extra: dict[str, str]) -> StreamingResponse:
    name = safe_filename(filename, fmt)
    headers = {"Content-Disposition": _disposition(name), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
               "X-Export-Rows": str(frame.rows), **extra}
    if fmt in ("csv", "tsv"):
        body: Iterator[bytes] = _csv_chunks(frame, "," if fmt == "csv" else "\t", bom)
    elif fmt == "json":
        body = _json_chunks(frame)
    else:
        try:
            f, size = await run_in_threadpool(_build_file, frame, fmt, sheet)
        except ModuleNotFoundError as e:
            raise HTTPException(status_code=400, detail=f"{_FORMATS[fmt][0]} export needs the {e.name} package, which is not installed") from e
        headers["Content-Length"] = str(size)
        body = _file_chunks(f)
    return StreamingResponse(hooks.counted(body, fmt, frame.rows), media_type=_FORMATS[fmt][2], headers=headers)  # size and rows of the download feed the export metrics


def _check_format(fmt: str) -> None:
    if fmt == "parquet" and not parquet_available():
        raise HTTPException(status_code=400, detail="Parquet export needs the pyarrow package, which is not installed")


# ------------------------------------------------------------------------------------------------ running exports

@dataclass
class _Job:
    owner: str | None
    cancel: threading.Event = field(default_factory=threading.Event)
    rows: int = 0
    phase: str = "fetching"


_jobs: dict[str, _Job] = {}


def _spool_query(req: ExportQuery, statement: str, job: _Job, max_rows: int, p: dict[str, Any]) -> tuple[Spool, dict[str, Any]]:
    """Runs the export statement and parks its rows on disk. Returns the spool and the run result."""
    spool = Spool()

    def on_batch(columns: list[str], rows: list[list[Any]]) -> None:
        if job.cancel.is_set():
            raise ExportCancelled("Export cancelled")
        spool.add(columns, rows)
        job.rows = spool.rows

    try:
        if req.warehouse_id:
            with store_errors():
                w = warehouses.wake_warehouse(warehouses.open_warehouse(req.warehouse_id, p))
                with compute.query_slot(w["id"], statement, p["username"]) as info:
                    result = run_batches_and_log(statement, engine=w["engine"], schema_name=req.schema_name, max_rows=max_rows, source=EXPORT_SOURCE, on_batch=on_batch)
                    info["rows"] = result["row_count"]
        else:
            result = run_batches_and_log(statement, engine=req.engine, schema_name=req.schema_name, max_rows=max_rows, source=EXPORT_SOURCE, on_batch=on_batch)
    except BaseException:
        spool.close()
        raise
    if not spool.columns:
        spool.columns = list(result["columns"])  # a result with no rows never reaches on_batch, but it still has its header
    return spool, result


async def _until_done(request: Request, job: _Job, fn: Callable[[], Any]) -> Any:
    """Runs blocking `fn` in a worker thread; a client that goes away (or an explicit cancel) stops the fetch at the next batch."""
    task = asyncio.ensure_future(run_in_threadpool(fn))
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=0.5)
            if done:
                return task.result()
            if await request.is_disconnected():
                job.cancel.set()
    except asyncio.CancelledError:
        job.cancel.set()
        raise


@router.get("/formats", **bounded("the fixed set of export formats defined in code (_FORMATS)"))
def formats(p: dict[str, Any] = Depends(current_principal)):
    """The formats this server can write and the row cap, so the UI offers only what works."""
    return {"formats": [{"id": k, "label": v[0], "extension": v[1]} for k, v in _FORMATS.items() if k != "parquet" or parquet_available()],
            "max_rows": max_rows_ceiling(), "xlsx_sheet_rows": XLSX_SHEET_ROWS}


@router.post("/query")
async def export_query(req: ExportQuery, request: Request, p: dict[str, Any] = Depends(current_principal)):
    workspace_settings.require_enabled(workspace_settings.RESULTS_DOWNLOAD)
    if not req.statement.strip():
        raise HTTPException(status_code=400, detail="Statement is empty")
    _check_format(req.format)
    try:
        statement = bind_params(req.statement, req.params, req.engine or default_engine_name())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    kind = sqlguard.write_kind(statement)
    if kind is not None:
        raise HTTPException(status_code=400, detail=f"Only statements that read data can be downloaded. This one ({kind.upper()}) would change data; run it in the editor instead.")
    ceiling = max_rows_ceiling()
    max_rows = min(req.max_rows or ceiling, ceiling)
    quotas.check("export_rows_per_day")
    room = quotas.remaining("export_rows_per_day")
    if room is not None:
        max_rows = max(1, min(max_rows, int(room)))  # the download stops at what is left of today's row quota
    job = _Job(owner=p.get("id"))
    if req.export_id:
        _jobs[req.export_id] = job
    try:
        spool, result = await _until_done(request, job, lambda: _spool_query(req, statement, job, max_rows, p))
    except DataPolicyDenied as e:
        _audit(p, req, None, "denied", error=str(e))
        raise HTTPException(status_code=403, detail=str(e))
    except ExportCancelled as e:
        _audit(p, req, None, "failure", error=str(e))
        raise HTTPException(status_code=409, detail=str(e))
    except quotas.QuotaExceeded:
        raise  # the app's quota handler answers 429 with the structured body
    except EngineError as e:
        _audit(p, req, None, "failure", error=str(e))
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        if req.export_id:
            _jobs.pop(req.export_id, None)
    if not result["columns"]:
        spool.close()
        raise HTTPException(status_code=400, detail="The statement returned no result set, so there is nothing to download.")
    _audit(p, req, result, "success")
    quotas.record({"export_rows": result["row_count"]})
    extra = {"X-Export-Truncated": "true" if result["truncated"] else "false", "X-Export-Max-Rows": str(max_rows), "X-Export-Statement-Id": result["statement_id"]}
    return await _respond(spool.frame(), req.format, req.filename, req.bom, req.sheet, extra)


def _audit(p: dict[str, Any], req: ExportQuery, result: dict[str, Any] | None, outcome: str, error: str | None = None) -> None:
    """The audit log gets the format and size of a download, never the statement text or any rows (Query History has the statement)."""
    details: dict[str, Any] = {"format": req.format, "engine": req.engine, "warehouse_id": req.warehouse_id}
    if result:
        details.update(rows=result["row_count"], truncated=result["truncated"], statement_id=result["statement_id"])
    if error:
        details["error"] = error[:300]
    audit(p, "sql.export", "query", result["statement_id"] if result else None, None, details, outcome)


@router.post("/rows")
async def export_rows(req: ExportRows, p: dict[str, Any] = Depends(current_principal)):
    """Writes rows the browser already holds. Nothing is read from the workspace, so any signed-in user may use it."""
    workspace_settings.require_enabled(workspace_settings.RESULTS_DOWNLOAD)
    _check_format(req.format)
    ceiling = max_rows_ceiling()
    if len(req.rows) > ceiling:
        raise HTTPException(status_code=400, detail=f"Too many rows to write at once ({len(req.rows):,}; the limit is {ceiling:,}). Use Download full result instead.")
    quotas.check("export_rows_per_day", need=len(req.rows))
    width = len(req.columns)
    hints = [_kind_hint(c.type) for c in req.columns]
    rows = []
    for r in req.rows:
        if len(r) != width:
            raise HTTPException(status_code=400, detail=f"Every row needs {width} values")
        rows.append([_coerce(v, h) for v, h in zip(r, hints)])
    frame = memory_frame([c.name for c in req.columns], rows)
    quotas.record({"export_rows": len(rows)})
    return await _respond(frame, req.format, req.filename, req.bom, req.sheet, {})


@router.get("/jobs/{export_id}")
def job_progress(export_id: str, p: dict[str, Any] = Depends(current_principal)):
    job = _jobs.get(export_id)
    if job is None or job.owner != p.get("id"):
        return {"running": False, "rows": 0}
    return {"running": True, "rows": job.rows}


@router.post("/jobs/{export_id}/cancel")
def job_cancel(export_id: str, p: dict[str, Any] = Depends(current_principal)):
    job = _jobs.get(export_id)
    if job is not None and job.owner == p.get("id"):
        job.cancel.set()
    return {"cancelled": job is not None and job.owner == p.get("id")}


# ------------------------------------------------------------------------------------------------ rows from the browser

_INT_TYPE = re.compile(r"^U?(TINY|SMALL|MEDIUM|BIG|HUGE)?INT(EGER)?\d*$|^SERIAL|^LONG$|^SHORT$", re.I)


def _kind_hint(type_name: str | None) -> str | None:
    """What a declared column type means for the JSON the grid holds: numbers, decimals and dates arrive as strings."""
    if not type_name:
        return None
    t = type_name.strip().split("(")[0].strip().upper()
    if t.startswith("BOOL"):
        return "bool"
    if _INT_TYPE.match(t):
        return "int"
    if t in ("DOUBLE", "FLOAT", "REAL", "FLOAT4", "FLOAT8") or t.startswith("DOUBLE"):
        return "float"
    if t.startswith(("DECIMAL", "NUMERIC", "MONEY")):
        return "decimal"
    if t.startswith(("TIMESTAMP", "DATETIME")):
        return "datetime"
    if t == "DATE":
        return "date"
    if t.startswith("TIME") and not t.startswith("TIMESTAMP"):
        return "time"
    return None


def _coerce(v: Any, hint: str | None) -> Any:
    if not isinstance(v, str) or hint is None:
        return v
    try:
        if hint == "int":
            return int(v)
        if hint == "float":
            return float(v)
        if hint == "decimal":
            d = Decimal(v)
            return d if d.is_finite() else v
        if hint == "datetime":
            return datetime.fromisoformat(v)
        if hint == "date":
            return date.fromisoformat(v)
        if hint == "time":
            return dtime.fromisoformat(v)
    except (ValueError, InvalidOperation):
        return v
    return v
