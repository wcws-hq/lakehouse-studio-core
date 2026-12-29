# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Delta table -> Delta Sharing response bodies in the parquet response format.

Snapshots (the files of one table version) come from delta-rs. Commits (streaming reads with `startingVersion` and the change data
feed) come from the JSON files in `_delta_log`, because the protocol needs the raw add, remove and cdc actions of every version.
Only tables on the local file system are served: every file is addressed by a path relative to the table directory.
"""
import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

import pyarrow as pa
from deltalake import DeltaTable

from app.engines.base import EngineError
from app.lake import delta
from app.sharing import predicates
from app.sharing.errors import INTERNAL, UNSUPPORTED, SharingError, bad_request, not_found
from app.stores import sharing as store

# Reader features that do not change how a parquet data file is read, so the parquet response format can carry them.
PLAIN_READER_FEATURES = {"timestampNtz", "v2Checkpoint", "vacuumProtocolCheck"}
CDF_PROPERTY = "delta.enableChangeDataFeed"

UrlFor = Callable[[str], tuple[str, int]]


@dataclass(frozen=True)
class DataFile:
    path: str
    size: int
    partition_values: dict[str, str | None]
    stats: str | None
    num_records: int | None

    @property
    def id(self) -> str:
        return file_id(self.path)


def file_id(path: str) -> str:
    return hashlib.sha256(path.encode()).hexdigest()[:32]


# ---------- opening tables ----------

def open_delta(row: dict[str, Any], version: int | None = None) -> tuple[DeltaTable, Path]:
    """The Delta table behind a shared table row and its directory. 404 when the workspace table is gone, 400 when it is not local, 500 when its catalog cannot
    be asked (the Unity Catalog server is stopped): the answer names the cause instead of failing the whole request."""
    try:
        path = delta.location(row["catalog"], row["source_schema"], row["source_table"], row["engine"])
    except EngineError as e:
        raise SharingError(500, INTERNAL, f"The source of {row['schema_name']}.{row['name']} cannot be reached: {e}") from e
    if path is None:
        raise not_found(f"The table {row['schema_name']}.{row['name']} is no longer available in this workspace.")
    if "://" in path:
        raise SharingError(400, UNSUPPORTED, "Only Delta tables on local storage can be served.")
    try:
        dt = DeltaTable(path, version=version) if version is not None else DeltaTable(path)
        uid = dt.metadata().id
    except Exception as e:  # noqa: BLE001 - delta-rs raises plain exceptions for a missing version or a damaged log
        raise SharingError(500, INTERNAL, f"The Delta log of {row['schema_name']}.{row['name']} cannot be read: {e}") from e
    _same_table(row, uid)
    return dt, Path(path).resolve()


def _same_table(row: dict[str, Any], uid: str) -> None:
    """A shared name stands for the table that was added, not for whatever table has that name later (Databricks binds a share to the table's identity): a table dropped and
    created again is not served until it is added again. A row made before the binding existed is bound to the first table served."""
    bound = row.get("table_uid")
    if bound and bound != uid:
        raise not_found(f"The table {row['schema_name']}.{row['name']} was dropped and created again after it was shared, so it is no longer shared. Remove it from the share and add it again.")
    if not bound and row.get("id"):
        store.bind_table_uid(row["id"], uid)


def check_readable(dt: DeltaTable) -> None:
    """Refuse tables the parquet response format cannot describe: column mapping, deletion vectors and other file-level reader features."""
    proto = dt.protocol()
    extra = set(proto.reader_features or []) - PLAIN_READER_FEATURES
    if proto.min_reader_version == 2 or (proto.min_reader_version >= 3 and extra):
        needs = ", ".join(sorted(extra)) or "column mapping"
        raise SharingError(400, UNSUPPORTED, f"This table uses reader features ({needs}) that need the delta response format, which this server does not offer.")


def _kind_of(schema: dict[str, Any]) -> dict[str, str]:
    return {f["name"]: k for f in schema["fields"] if (k := predicates.column_kind(f["type"])) is not None}


def partition_kinds(dt: DeltaTable) -> dict[str, str]:
    kinds = _kind_of(json.loads(dt.schema().to_json()))
    return {c: kinds[c] for c in dt.metadata().partition_columns if c in kinds}


def _advertised_type(t: Any) -> Any:
    """timestamp_ntz is advertised as timestamp: the open Python client cannot read a schema that names timestamp_ntz."""
    if t == "timestamp_ntz":
        return "timestamp"
    if isinstance(t, dict):
        out = dict(t)
        for key in ("elementType", "keyType", "valueType"):
            if key in out:
                out[key] = _advertised_type(out[key])
        if "fields" in out:
            out["fields"] = [{**f, "type": _advertised_type(f["type"])} for f in out["fields"]]
        return out
    return t


def advertised_schema(schema_string: str) -> str:
    schema = json.loads(schema_string)
    return json.dumps({**schema, "fields": [{**f, "type": _advertised_type(f["type"])} for f in schema["fields"]]}, separators=(",", ":"))


# ---------- versions ----------

def _history(dt: DeltaTable) -> list[tuple[int, int]]:
    """(version, commit time in ms) of every commit that recorded one, oldest first."""
    return sorted((int(h["version"]), int(h["timestamp"])) for h in dt.history() if h.get("version") is not None and h.get("timestamp") is not None)


def parse_timestamp(value: str) -> int:
    """Unix milliseconds of an ISO 8601 timestamp (UTC when it names no zone)."""
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        raise bad_request(f"'{value}' is not a timestamp. Use the ISO 8601 form 2022-01-01T00:00:00Z.") from None
    return int((parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).timestamp() * 1000)


def version_at_or_before(dt: DeltaTable, ms: int) -> int:
    """Newest version committed at or before `ms` (the version a `timestamp` query reads)."""
    found = [v for v, t in _history(dt) if t <= ms]
    if not found:
        raise bad_request("The table did not exist at that timestamp.")
    return max(found)


def version_at_or_after(dt: DeltaTable, ms: int) -> int:
    """Oldest version committed at or after `ms` (startingTimestamp)."""
    found = [v for v, t in _history(dt) if t >= ms]
    if not found:
        raise bad_request("The timestamp is after the latest version of the table.")
    return min(found)


def check_version(dt: DeltaTable, version: int) -> int:
    latest = dt.version()
    if version < 0 or version > latest:
        raise bad_request(f"Version {version} does not exist. This table has versions 0 to {latest}.")
    return version


def commit_time(dt: DeltaTable, root: Path, version: int) -> int:
    for v, t in _history(dt):
        if v == version:
            return t
    log = root / "_delta_log" / f"{version:020d}.json"
    return int(log.stat().st_mtime * 1000) if log.is_file() else 0


# ---------- snapshot files ----------

def _json_stat(v: Any) -> Any:
    if isinstance(v, datetime):
        return (v.astimezone(timezone.utc) if v.tzinfo else v).strftime("%Y-%m-%dT%H:%M:%S.") + f"{v.microsecond // 1000:03d}Z"
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, dict):
        return {k: _json_stat(x) for k, x in v.items() if not isinstance(x, (bytes, bytearray))}
    if isinstance(v, float) and v != v:
        return None
    if isinstance(v, (bytes, bytearray)):
        return None
    return v


def _partition_text(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, datetime):
        v = (v.astimezone(timezone.utc) if v.tzinfo else v)
        return v.strftime("%Y-%m-%d %H:%M:%S") + (f".{v.microsecond:06d}" if v.microsecond else "")
    if isinstance(v, date):
        return v.isoformat()
    return str(v)


def _stats(row: dict[str, Any]) -> str | None:
    if row.get("num_records") is None:
        return None
    stats: dict[str, Any] = {"numRecords": row["num_records"]}
    for ours, theirs in (("min", "minValues"), ("max", "maxValues"), ("null_count", "nullCount")):
        if row.get(ours):
            stats[theirs] = _json_stat(row[ours])
    return json.dumps(stats, separators=(",", ":"))


def safe_path(root: Path, rel: str) -> str:
    """`rel` when it names a data file inside the table directory (never the log, never an absolute or parent path)."""
    parts = Path(rel).parts
    if not rel or rel.startswith(("/", "\\")) or "://" in rel or ".." in parts or (parts and parts[0] == "_delta_log"):
        raise SharingError(400, UNSUPPORTED, "This table references files outside its own directory and cannot be served.")
    return rel


def snapshot_files(dt: DeltaTable, root: Path) -> list[DataFile]:
    actions = pa.table(dt.get_add_actions(flatten=False)).to_pylist()
    files = [DataFile(safe_path(root, a["path"]), int(a["size_bytes"]), {k: _partition_text(v) for k, v in (a.get("partition") or {}).items()},
                      _stats(a), a.get("num_records")) for a in actions]
    return sorted(files, key=lambda f: f.path)


def apply_limit(files: list[DataFile], limit: int | None) -> list[DataFile]:
    """Stop adding files once the files' numRecords cover `limit`; a file without statistics makes coverage unknowable, so the rest stays."""
    if limit is None:
        return files
    if limit <= 0:
        return []
    out, total = [], 0
    for f in files:
        out.append(f)
        if f.num_records is None:
            return files
        total += f.num_records
        if total >= limit:
            return out
    return out


# ---------- response lines ----------

def protocol_line() -> dict[str, Any]:
    return {"protocol": {"minReaderVersion": 1}}


def metadata_line(dt: DeltaTable, row: dict[str, Any], version: int | None = None) -> dict[str, Any]:
    meta = dt.metadata()
    out: dict[str, Any] = {"id": meta.id, "name": row["name"], "format": {"provider": "parquet"},
                           "schemaString": advertised_schema(dt.schema().to_json()), "partitionColumns": list(meta.partition_columns),
                           "configuration": {k: str(v) for k, v in (meta.configuration or {}).items() if v is not None}}
    if meta.description:
        out["description"] = meta.description
    if version is not None:
        out["version"] = version
    return {"metaData": out}


def _action_metadata(action: dict[str, Any], row: dict[str, Any], version: int) -> dict[str, Any]:
    out: dict[str, Any] = {"id": action["id"], "name": row["name"], "format": {"provider": "parquet"},
                           "schemaString": advertised_schema(action["schemaString"]), "partitionColumns": action.get("partitionColumns") or [],
                           "configuration": {k: str(v) for k, v in (action.get("configuration") or {}).items() if v is not None}, "version": version}
    if action.get("description"):
        out["description"] = action["description"]
    return {"metaData": out}


def file_line(f: DataFile, url_for: UrlFor, version: int | None = None, timestamp: int | None = None) -> dict[str, Any]:
    url, expires = url_for(f.path)
    out: dict[str, Any] = {"url": url, "id": f.id, "partitionValues": f.partition_values, "size": f.size, "expirationTimestamp": expires}
    if f.stats:
        out["stats"] = f.stats
    if version is not None:
        out["version"] = version
        out["timestamp"] = timestamp
    return {"file": out}


# ---------- commits: streaming reads and the change data feed ----------

def read_commit(root: Path, version: int) -> list[dict[str, Any]]:
    log = root / "_delta_log" / f"{version:020d}.json"
    if not log.is_file():
        raise bad_request(f"Version {version} is no longer in the table's log.")
    return [json.loads(line) for line in log.read_text().splitlines() if line.strip()]


def cdf_enabled(configuration: dict[str, Any] | None) -> bool:
    return str((configuration or {}).get(CDF_PROPERTY, "false")).lower() == "true"


def change_lines(dt: DeltaTable, root: Path, row: dict[str, Any], start: int, end: int, url_for: UrlFor, *, feed: bool,
                 historical_metadata: bool) -> list[dict[str, Any]]:
    """add, remove and (for the change data feed) cdf lines of the commits start..end.

    `feed` follows the Delta change data feed rules: a commit that wrote cdc files is read from them alone, any other commit from its
    data-changing add (inserts) and remove (deletes) actions. Without `feed` (a streaming query) the data-changing add and remove
    actions are returned and cdc files are ignored. Compaction commits (dataChange false) contribute nothing either way."""
    out: list[dict[str, Any]] = []

    def emit(kind: str, action: dict[str, Any], version: int, ts: int, stats: str | None = None) -> None:
        path = safe_path(root, action["path"])
        url, expires = url_for(path)
        line: dict[str, Any] = {"url": url, "id": file_id(path), "partitionValues": action.get("partitionValues") or {},
                                "size": int(action.get("size") or 0), "timestamp": ts, "version": version, "expirationTimestamp": expires}
        if stats:
            line["stats"] = stats
        out.append({kind: line})

    enabled = cdf_enabled(DeltaTable(str(root), version=start).metadata().configuration) if feed else True
    for version in range(start, end + 1):
        actions = read_commit(root, version)
        ts = next((a["commitInfo"]["timestamp"] for a in actions if "commitInfo" in a and a["commitInfo"].get("timestamp")), None) or commit_time(dt, root, version)
        for a in actions:
            if "metaData" in a:
                if feed and version > start:
                    enabled = cdf_enabled(a["metaData"].get("configuration"))
                if historical_metadata:
                    out.append(_action_metadata(a["metaData"], row, version))
        if not enabled:
            raise bad_request(f"The change data feed is not enabled for version {version} of this table.")
        cdc = [a["cdc"] for a in actions if "cdc" in a] if feed else []
        if cdc:
            for action in cdc:
                emit("cdf", action, version, ts)
            continue
        for a in actions:
            if "add" in a and a["add"].get("dataChange", True):
                emit("add", a["add"], version, ts, a["add"].get("stats"))
            elif "remove" in a and a["remove"].get("dataChange", True):
                emit("remove", a["remove"], version, ts)
    return out
