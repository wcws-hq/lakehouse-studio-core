# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Validated shapes for saved ingestion pipelines. The stored config is exactly `model_dump()` of these."""
import os
import re
from collections.abc import Callable
from typing import Any, Literal
from urllib.parse import unquote, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator, model_validator

from app import retry
from app.ingest import adaptive
from app.ingest.errors import IngestError

KINDS = ("upload", "database", "rest", "cloud", "folder")
Kind = Literal["upload", "database", "rest", "cloud", "folder"]
Mode = Literal["create", "append", "replace", "merge"]
UploadFormat = Literal["csv", "tsv", "json", "jsonl", "parquet", "xlsx"]

IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_TYPE_BASES = {"VARCHAR", "BIGINT", "INTEGER", "SMALLINT", "TINYINT", "HUGEINT", "UBIGINT", "UINTEGER", "USMALLINT", "UTINYINT",
               "DOUBLE", "FLOAT", "DECIMAL", "BOOLEAN", "DATE", "TIMESTAMP", "TIMESTAMP WITH TIME ZONE", "TIME", "BLOB", "UUID", "JSON"}
_TYPE_RE = re.compile(r"^([A-Z ]+?)(\(\d{1,2}(,\s*\d{1,2})?\))?$")


def check_ident(value: str, what: str) -> str:
    if not IDENT.fullmatch(value):
        raise ValueError(f"{what} '{value}' must start with a letter or underscore and use only letters, digits and underscores")
    return value


def check_glob(glob: str) -> str:
    """A file pattern is relative to the source location: it may not climb out of it with `..` or start at the root."""
    if glob.startswith(("/", "\\")) or ".." in glob.replace("\\", "/").split("/"):
        raise ValueError("the file pattern must stay inside the location: it cannot start with / or contain .. segments")
    return glob


def normalize_name(name: str) -> str:
    """Lowercase snake case, the same shape dlt gives column names, so the name a user sees is the name that is stored."""
    s = re.sub(r"[^0-9a-zA-Z]+", "_", name.strip())
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", s).lower().strip("_")
    s = re.sub(r"_+", "_", s)
    if not s:
        s = "col"
    return f"_{s}" if s[0].isdigit() else s


class Target(BaseModel):
    engine: str = "duckdb"
    schema_name: str = "main"
    table: str | None = None  # single-table sources (upload, rest, cloud, folder)
    prefix: str = ""  # database sources: prepended to each source table name
    mode: Mode = "append"
    keys: list[str] = []  # merge keys for single-table sources

    @field_validator("schema_name")
    @classmethod
    def _schema(cls, v: str) -> str:
        return check_ident(v, "Schema")

    @field_validator("table")
    @classmethod
    def _table(cls, v: str | None) -> str | None:
        return normalize_name(check_ident(v, "Table")) if v else None

    @field_validator("prefix")
    @classmethod
    def _prefix(cls, v: str) -> str:
        return check_ident(v, "Prefix").lower() if v else ""


class Schedule(BaseModel):
    type: Literal["interval", "cron"] = "interval"
    seconds: int | None = Field(default=None, ge=15, le=31_536_000)
    cron: str | None = None
    timezone: str = "UTC"
    enabled: bool = True

    @model_validator(mode="after")
    def _check(self) -> "Schedule":
        try:
            ZoneInfo(self.timezone)
        except Exception as e:  # noqa: BLE001 - ZoneInfo raises several types for bad keys
            raise ValueError(f"unknown time zone '{self.timezone}'") from e
        if self.type == "interval":
            if self.seconds is None:
                raise ValueError("an interval schedule needs seconds (at least 15)")
        else:
            if not self.cron or not self.cron.strip():
                raise ValueError("a cron schedule needs a cron expression")
            from app.cron import parse_cron  # the same cron syntax every scheduler uses

            self.cron = " ".join(self.cron.split())
            parse_cron(self.cron)
        return self


class ColumnSpec(BaseModel):
    source: str
    name: str
    type: str = "VARCHAR"
    include: bool = True

    @model_validator(mode="after")
    def _check(self) -> "ColumnSpec":
        self.name = normalize_name(self.name)
        t = self.type.strip().upper()
        m = _TYPE_RE.fullmatch(t)
        if not m or m.group(1).strip() not in _TYPE_BASES:
            raise ValueError(f"unsupported column type '{self.type}'")
        self.type = t
        return self


class FileFormatOptions(BaseModel):
    delimiter: str | None = None
    header: bool = True
    sheet: str | None = None


class UploadSource(FileFormatOptions):
    filename: str  # display name: the file name, or "first.csv and 2 more"
    stored: list[str]  # file names inside the pipeline's files directory, read in order and appended into one table
    format: UploadFormat
    columns: list[ColumnSpec] = []

    @model_validator(mode="before")
    @classmethod
    def _legacy(cls, data: Any) -> Any:
        """Pipelines saved before multi-file uploads kept a single file name."""
        if isinstance(data, dict) and isinstance(data.get("stored"), str):
            return {**data, "stored": [data["stored"]]}
        return data

    @model_validator(mode="after")
    def _check(self) -> "UploadSource":
        if not self.stored:
            raise ValueError("an upload needs at least one file")
        kept = [c.name for c in self.columns if c.include]
        if not kept:
            raise ValueError("select at least one column")
        if len(set(kept)) != len(kept):
            dup = sorted({n for n in kept if kept.count(n) > 1})
            raise ValueError(f"column names must be unique, '{dup[0]}' is used more than once")
        return self


class DbTable(BaseModel):
    schema_name: str | None = None
    name: str
    cursor: str | None = None  # incremental cursor column
    primary_key: list[str] = []


DEFAULT_PARALLEL = 5
OWNER_PARALLEL = 16


def parallel_limit() -> int:
    """The most a pipeline owner may set as the ceiling of concurrent chunk reads: 16, or what the administrator sets in LAKEHOUSE_INGEST_MAX_PARALLEL, never above the hard maximum of 32."""
    try:
        wanted = int(os.environ.get("LAKEHOUSE_INGEST_MAX_PARALLEL", OWNER_PARALLEL))
    except ValueError:
        wanted = OWNER_PARALLEL
    return max(1, min(wanted, adaptive.HARD_MAX))


class DatabaseSource(BaseModel):
    dialect: Literal["postgresql", "mysql", "sqlite"]
    host: str = ""
    port: int | None = None
    database: str = ""  # database name, or the file path for SQLite
    username: str = ""
    password: str = ""
    tables: list[DbTable] = []
    max_parallel: int = Field(default=DEFAULT_PARALLEL, ge=1)  # ceiling of chunks read at once (a run starts at 2 and adapts, see adaptive.py)
    split_threshold_rows: int = Field(default=5_000_000, ge=1)  # a table estimated above this is read in key ranges (first load and full reloads)
    chunk_rows: int = Field(default=1_000_000, ge=1)  # target rows of one key range
    chunk_megabytes: int = Field(default=256, ge=1)  # target size of one key range, from the table's average row width (very wide rows get fewer rows per range)

    @field_validator("max_parallel")
    @classmethod
    def _parallel(cls, v: int) -> int:
        if v > parallel_limit():
            raise ValueError(f"at most {parallel_limit()} chunks can be read at once")
        return v

    @model_validator(mode="after")
    def _check(self) -> "DatabaseSource":
        if not self.database.strip():
            raise ValueError("database name or file path is required")
        if self.dialect != "sqlite" and not self.host.strip():
            raise ValueError("host is required")
        names = [(t.schema_name, t.name) for t in self.tables]
        if len(set(names)) != len(names):
            raise ValueError("a table is listed twice")
        return self


class RestAuth(BaseModel):
    type: Literal["none", "bearer", "api_key", "basic"] = "none"
    token: str = ""
    name: str = ""  # api_key: header or query parameter name
    api_key: str = ""
    location: Literal["header", "query"] = "header"
    username: str = ""
    password: str = ""


class RestPaginator(BaseModel):
    type: Literal["auto", "none", "json_link", "header_link", "offset", "page_number", "cursor"] = "auto"
    next_url_path: str = ""  # json_link
    cursor_path: str = ""  # cursor
    cursor_param: str = "cursor"
    limit: int = Field(default=100, ge=1)  # offset
    limit_param: str = "limit"
    offset_param: str = "offset"
    page_param: str = "page"  # page_number
    base_page: int = 1
    total_path: str = ""  # offset, page_number: JSON path of the total count. Empty stops on an empty page.


class RestIncremental(BaseModel):
    cursor_path: str
    start_param: str
    initial_value: str = ""


class RestSource(BaseModel):
    base_url: str
    path: str = ""
    method: Literal["GET", "POST"] = "GET"
    auth: RestAuth = RestAuth()
    headers: dict[str, str] = {}
    params: dict[str, str] = {}
    data_selector: str = ""
    paginator: RestPaginator = RestPaginator()
    incremental: RestIncremental | None = None
    max_pages: int | None = Field(default=None, ge=1, le=100_000)

    @field_validator("base_url")
    @classmethod
    def _url(cls, v: str) -> str:
        v = v.strip()
        if not re.match(r"^https?://[^\s]+$", v):
            raise ValueError("base URL must start with http:// or https://")
        return v


class S3Credentials(BaseModel):
    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""
    endpoint_url: str = ""  # S3 compatible stores such as MinIO or Cloudflare R2
    region_name: str = ""


class FilesSource(FileFormatOptions):
    location: str  # absolute folder path (kind folder) or bucket URL such as s3://bucket/prefix (kind cloud)
    glob: str = "**/*"
    format: Literal["csv", "tsv", "jsonl", "json", "parquet", "xlsx"] = "csv"
    incremental: bool = True  # only files with a newer modification time than the last run
    credentials: S3Credentials = S3Credentials()

    @field_validator("location")
    @classmethod
    def _loc(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("location is required")
        return v

    @field_validator("glob")
    @classmethod
    def _glob(cls, v: str) -> str:
        return check_glob(v)


_SOURCE_MODELS: dict[str, type[BaseModel]] = {
    "upload": UploadSource, "database": DatabaseSource, "rest": RestSource, "cloud": FilesSource, "folder": FilesSource}

# Secrets live in backend/data/ingest.sqlite (mode 600), sealed by stores/ingest.py, and are never returned by the API:
# map_secrets below is the single definition of where each source kind keeps them.


def parse_source(kind: str, raw: dict[str, Any]) -> dict[str, Any]:
    if kind not in _SOURCE_MODELS:
        raise IngestError(f"unknown pipeline kind '{kind}'")
    try:
        return _SOURCE_MODELS[kind].model_validate(raw).model_dump()
    except ValueError as e:
        raise IngestError(_pretty(e)) from e


def parse_target(raw: dict[str, Any], kind: str) -> dict[str, Any]:
    try:
        t = Target.model_validate(raw)
    except ValueError as e:
        raise IngestError(_pretty(e)) from e
    if kind == "database":
        t.table = None
        if t.mode == "create":
            raise IngestError("Create is only available for single file uploads. Use append, replace or merge.")
    else:
        if not t.table:
            raise IngestError("a target table name is required")
        t.prefix = ""
    if kind != "upload" and t.mode == "create":
        raise IngestError("Create is only available for single file uploads. Use append, replace or merge.")
    if t.mode == "merge" and kind != "database" and not t.keys:
        raise IngestError("merge needs at least one key column")
    return t.model_dump()


def target_tables(kind: str, source: dict[str, Any], target: dict[str, Any]) -> list[str]:
    """The tables a run of this pipeline writes directly (nested data adds child tables only the run itself discovers): one for a single-table source, one per source table for a database."""
    if kind == "database":
        return [target["prefix"] + normalize_name(t["name"]) for t in source["tables"]]
    return [target["table"]]


def parse_schedule(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    try:
        return Schedule.model_validate(raw).model_dump()
    except ValueError as e:
        raise IngestError(_pretty(e)) from e


def parse_retry(raw: dict[str, Any] | None) -> dict[str, Any]:
    """The pipeline's retry policy; None is the default (3 attempts, 30 s, doubling, with jitter, temporary errors only)."""
    try:
        return retry.RetryPolicy.model_validate(raw if raw is not None else {}).model_dump()
    except ValueError as e:
        raise IngestError(_pretty(e)) from e


def _pretty(e: ValueError) -> str:
    errors = getattr(e, "errors", None)
    if errors is None:
        return str(e)
    parts = []
    for err in errors(include_url=False, include_context=False):
        loc = ".".join(str(p) for p in err["loc"])
        msg = err["msg"].removeprefix("Value error, ")
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(parts)


SECRET_NAME = re.compile(r"authorization|cookie|key|token|secret|passw(or)?d|credential|signature|bearer|(?<![a-z0-9])sas(?![a-z0-9])", re.I)
_EXPLICIT = {"cloud": ("credentials", {"aws_secret_access_key"})}
SealedFn = Callable[[str, str], str]


def _url(url: str, fn: SealedFn) -> str:
    """`url` with fn(slot, value) applied to its userinfo password and to the values of secret-named query parameters."""
    try:
        p = urlsplit(url)
    except ValueError:
        return url
    netloc = p.netloc
    if "@" in netloc:
        info, host = netloc.rsplit("@", 1)
        user, colon, password = info.partition(":")
        if colon:
            netloc = f"{user}:{fn('password', password)}@{host}"
    pairs = []
    for pair in p.query.split("&"):
        name, eq, value = pair.partition("=")
        if eq and SECRET_NAME.search(unquote(name)):
            pair = f"{name}={fn('query.' + unquote(name).lower(), value)}"
        pairs.append(pair)
    return urlunsplit((p.scheme, netloc, p.path, "&".join(pairs), p.fragment))


def map_secrets(kind: str, source: dict[str, Any], fn: SealedFn) -> dict[str, Any]:
    """Copy of the source config with fn(dotted path, value) applied to every secret string: values under secret-looking
    key names in database, REST auth, headers and params, the cloud secret key, and secrets inside URLs."""
    import copy

    out = copy.deepcopy(source)

    def named(d: Any, prefix: str) -> None:
        if isinstance(d, dict):
            for k, v in d.items():
                if isinstance(v, str) and SECRET_NAME.search(k):
                    d[k] = fn(prefix + k.lower(), v)

    def url(d: Any, key: str, prefix: str) -> None:
        if isinstance(d, dict) and isinstance(d.get(key), str):
            d[key] = _url(d[key], lambda slot, v: fn(f"{prefix}{key}.{slot}", v))

    if kind == "database":
        named(out, "")
    elif kind == "rest":
        named(out.get("auth"), "auth.")
        named(out.get("headers"), "headers.")
        named(out.get("params"), "params.")
        url(out, "base_url", "")
    elif kind in _EXPLICIT:
        scope, names = _EXPLICIT[kind]
        creds = out.get(scope)
        if isinstance(creds, dict):
            for k in names & creds.keys():
                if isinstance(creds[k], str):
                    creds[k] = fn(f"{scope}.{k}", creds[k])
            url(creds, "endpoint_url", f"{scope}.")
    return out


def mask_secrets(kind: str, source: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Copy of the source config without secret values, plus the dotted paths of the secrets that are set."""
    present: list[str] = []

    def blank(path: str, value: str) -> str:
        if value:
            present.append(path)
        return ""

    return map_secrets(kind, source, blank), present


def keep_secrets(kind: str, incoming: dict[str, Any], existing: dict[str, Any]) -> dict[str, Any]:
    """Blank secret fields in an update keep the stored value, so the UI never has to hold a secret."""
    stored: dict[str, str] = {}

    def collect(path: str, value: str) -> str:
        if value:
            stored[path] = value
        return value

    map_secrets(kind, existing, collect)
    return map_secrets(kind, incoming, lambda path, value: value or stored.get(path, ""))


SEAL_PREFIX = "enc:v1:"


def seal_secrets(kind: str, source: dict[str, Any], seal: Callable[[str], str]) -> dict[str, Any]:
    """Seal every secret string that is not sealed yet. Idempotent."""
    return map_secrets(kind, source, lambda _p, v: seal(v) if v and not v.startswith(SEAL_PREFIX) else v)


def open_secrets(kind: str, source: dict[str, Any], unseal: Callable[[str], str]) -> dict[str, Any]:
    """Reverse of seal_secrets. Legacy plaintext values are returned as they are."""
    return map_secrets(kind, source, lambda _p, v: unseal(v[len(SEAL_PREFIX):]) if v.startswith(SEAL_PREFIX) else v)
