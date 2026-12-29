# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Delta Sharing REST protocol (parquet response format), mounted at /api/sharing/delta.

Everything under this prefix is public to the session layer (see PUBLIC_PREFIXES in app/auth/middleware.py), so each handler proves
its caller itself: list, metadata, version, query and changes need a recipient's bearer token; file downloads need a signed URL that
was issued against a token that is still valid. Every request by an identified recipient lands in the activity log.
"""
import base64
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, Depends, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from fastapi.routing import APIRoute

from app.lake import delta
from app.pagination_routes import bounded
from app.sharing import access, predicates, protocol, signing
from app.sharing.errors import FORBIDDEN, INTERNAL, UNAUTHENTICATED, SharingError, bad_request, not_found
from app.stores import sharing as store

log = logging.getLogger(__name__)
PREFIX = "/api/sharing/delta"
NDJSON = "application/x-ndjson; charset=utf-8"
CAPABILITIES = "delta-sharing-capabilities"


def endpoint_for(base_url: str) -> str:
    """The protocol endpoint (the `endpoint` of a profile) for a request's base URL, which behind the proxy carries the /__env/<slug> prefix."""
    return f"{base_url.rstrip('/')}{PREFIX}"


@dataclass
class Caller:
    recipient: dict[str, Any]
    token: dict[str, Any]
    ip: str | None


def _record(request: Request, operation: str, status: int) -> None:
    caller: Caller | None = getattr(request.state, "caller", None)
    if caller is None or getattr(request.state, "unlogged", False):
        return
    counts = getattr(request.state, "counts", {})
    names = request.path_params
    store.log_activity(recipient_id=caller.recipient["id"], recipient=caller.recipient["name"], share=names.get("share"), schema=names.get("schema"),
                       table=names.get("table"), operation=operation, status=status, rows=counts.get("rows", 0), files=counts.get("files", 0),
                       bytes_=counts.get("bytes", 0), ip=caller.ip, note="recipient test" if caller.token["purpose"] == "test" else "")


class SharingRoute(APIRoute):
    """Answers every failure in the protocol's JSON error shape and writes the activity row for the request."""

    def get_route_handler(self) -> Callable[[Request], Any]:
        inner = super().get_route_handler()
        operation = self.name

        async def handler(request: Request) -> Response:
            try:
                response = await inner(request)
            except SharingError as e:
                response = e.response()
            except RequestValidationError as e:
                response = bad_request(str(e.errors()[0].get("msg", "invalid request")) if e.errors() else "invalid request").response()
            except Exception:  # noqa: BLE001 - the protocol wants a JSON error, never a stack trace
                log.exception("delta sharing request failed: %s %s", request.method, request.url.path)
                response = SharingError(500, INTERNAL, "The sharing server could not complete the request.").response()
            await run_in_threadpool(_record, request, operation, response.status_code)
            return response

        return handler


router = APIRouter(prefix=PREFIX, route_class=SharingRoute, tags=["delta-sharing"])


# ---------- authentication ----------

def _admit(request: Request, caller: Caller) -> None:
    request.state.caller = caller
    if caller.token["revoked_at"]:
        raise SharingError(401, UNAUTHENTICATED, "This token was revoked. Ask the provider for a new profile.")
    if store.expired(caller.token["expires_at"]):
        raise SharingError(401, UNAUTHENTICATED, "This token has expired. Ask the provider for a new profile.")
    if caller.token["purpose"] != "test" and not access.ip_allowed(caller.ip, caller.recipient["ip_allow"]):  # a test token is minted for one in-process read from this server's own address
        raise SharingError(403, FORBIDDEN, f"Requests from {caller.ip or 'this address'} are not allowed for this recipient.")


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def authenticate(request: Request) -> Caller:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise SharingError(401, UNAUTHENTICATED, "Send the recipient's token as 'Authorization: Bearer <token>'.")
    found = store.authenticate(token.strip())
    if found is None:
        raise SharingError(401, UNAUTHENTICATED, "The bearer token is not valid.")
    caller = Caller(found["recipient"], found["token"], _client_ip(request))
    _admit(request, caller)
    return caller


# ---------- name resolution ----------

def _granted_share(caller: Caller, name: str) -> dict[str, Any]:
    share = store.share_by_name(name)
    if share is None or share["id"] not in {s["id"] for s in store.recipient_shares(caller.recipient["id"])}:
        raise not_found(f"Share {name} was not found.")
    return share


def _granted_table(caller: Caller, share: str, schema: str, table: str) -> tuple[dict[str, Any], dict[str, Any]]:
    s = _granted_share(caller, share)
    row = store.find_share_table(s["id"], schema, table)
    if row is None:
        raise not_found(f"Table {share}.{schema}.{table} was not found.")
    return s, row


def _readable(row: dict[str, Any]) -> None:
    blocked = access.policy_block(row)
    if blocked:
        raise SharingError(403, FORBIDDEN, "A data policy now applies to this table, so it is not served. Ask the provider.")
    lost = access.adder_block(row)
    if lost:
        raise SharingError(403, FORBIDDEN, lost)


# ---------- request parsing ----------

def _int(value: Any, name: str, minimum: int | None = None) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise bad_request(f"{name} must be an integer.")
    try:
        number = int(value)
    except ValueError:
        raise bad_request(f"{name} must be an integer.") from None
    if minimum is not None and number < minimum:
        raise bad_request(f"{name} must be at least {minimum}.")
    return number


def _page(items: list[dict[str, Any]], request: Request) -> dict[str, Any]:
    limit = _int(request.query_params.get("maxResults"), "maxResults", 0)
    token = request.query_params.get("pageToken")
    offset = 0
    if token:
        try:
            offset = int(base64.urlsafe_b64decode(token.encode() + b"=" * (-len(token) % 4)).decode())
        except ValueError:
            raise bad_request("pageToken is not valid.") from None
        if offset < 0:
            raise bad_request("pageToken is not valid.")
    chunk = items[offset:] if limit is None else items[offset:offset + limit]
    out: dict[str, Any] = {"items": chunk}
    if limit is not None and offset + len(chunk) < len(items):
        out["nextPageToken"] = base64.urlsafe_b64encode(str(offset + len(chunk)).encode()).decode().rstrip("=")
    return out


def _file_id_header(request: Request) -> dict[str, str]:
    value = request.headers.get("fileidhash")
    if value is None:
        return {}
    if value.strip().lower() not in ("parquet", "delta"):
        raise bad_request("fileidhash must be parquet or delta.")
    return {"fileidhash": value.strip().lower()}


def _ndjson(lines: list[dict[str, Any]], version: int, request: Request, extra: dict[str, str] | None = None) -> Response:
    headers = {"Delta-Table-Version": str(version), **(extra or {})}
    if request.headers.get(CAPABILITIES):
        headers[CAPABILITIES] = "responseformat=parquet"
    return Response("".join(json.dumps(line, separators=(",", ":")) + "\n" for line in lines), media_type=NDJSON, headers=headers)


def _url_maker(request: Request, caller: Caller, row: dict[str, Any]) -> protocol.UrlFor:
    base = str(request.base_url)

    def make(path: str) -> tuple[str, int]:
        signed, expires = signing.sign_file({"k": caller.token["id"], "t": row["id"], "p": path})
        return f"{base}{PREFIX.lstrip('/')}/files/{signed}", expires

    return make


def _count(request: Request, files: list[protocol.DataFile] | None = None, lines: list[dict[str, Any]] | None = None) -> None:
    counts = {"rows": 0, "files": 0, "bytes": 0}
    for f in files or []:
        counts["files"] += 1
        counts["bytes"] += f.size
        counts["rows"] += f.num_records or 0
    for line in lines or []:
        action = next(iter(line.values()))
        if next(iter(line)) in ("file", "add", "cdf"):
            counts["files"] += 1
            counts["bytes"] += int(action.get("size") or 0)
    request.state.counts = counts


# ---------- listing ----------

@router.get("/shares", **bounded("keeps Delta Sharing protocol paging: maxResults and pageToken / nextPageToken (_page)"))
def list_shares(request: Request, caller: Caller = Depends(authenticate)):
    items = [{"name": s["name"], "id": s["id"], **({"comment": s["comment"]} if s["comment"] else {})} for s in store.recipient_shares(caller.recipient["id"])]
    return _page(items, request)


@router.get("/shares/{share}")
def get_share(share: str, caller: Caller = Depends(authenticate)):
    s = _granted_share(caller, share)
    return {"share": {"name": s["name"], "id": s["id"], **({"comment": s["comment"]} if s["comment"] else {})}}


@router.get("/shares/{share}/schemas", **bounded("keeps Delta Sharing protocol paging: maxResults and pageToken / nextPageToken (_page)"))
def list_schemas(share: str, request: Request, caller: Caller = Depends(authenticate)):
    s = _granted_share(caller, share)
    names = sorted({t["schema_name"] for t in store.share_tables(s["id"])}, key=str.lower)
    return _page([{"name": n, "share": s["name"]} for n in names], request)


def _table_items(s: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"name": t["name"], "schema": t["schema_name"], "share": s["name"], "shareId": s["id"], "id": t["id"]} for t in rows]


@router.get("/shares/{share}/schemas/{schema}/tables", **bounded("keeps Delta Sharing protocol paging: maxResults and pageToken / nextPageToken (_page)"))
def list_tables(share: str, schema: str, request: Request, caller: Caller = Depends(authenticate)):
    s = _granted_share(caller, share)
    rows = [t for t in store.share_tables(s["id"]) if t["schema_name"].lower() == schema.lower()]
    if not rows:
        raise not_found(f"Schema {share}.{schema} was not found.")
    return _page(_table_items(s, rows), request)


@router.get("/shares/{share}/all-tables", **bounded("keeps Delta Sharing protocol paging: maxResults and pageToken / nextPageToken (_page)"))
def list_all_tables(share: str, request: Request, caller: Caller = Depends(authenticate)):
    s = _granted_share(caller, share)
    return _page(_table_items(s, store.share_tables(s["id"])), request)


# ---------- table version and metadata ----------

@router.get("/shares/{share}/schemas/{schema}/tables/{table}/version")
def table_version(share: str, schema: str, table: str, request: Request, caller: Caller = Depends(authenticate)):
    _, row = _granted_table(caller, share, schema, table)
    _readable(row)
    dt, _root = protocol.open_delta(row)
    starting = request.query_params.get("startingTimestamp")
    version = protocol.version_at_or_after(dt, protocol.parse_timestamp(starting)) if starting else dt.version()
    return Response(headers={"Delta-Table-Version": str(version)})


@router.get("/shares/{share}/schemas/{schema}/tables/{table}/metadata")
def table_metadata(share: str, schema: str, table: str, request: Request, caller: Caller = Depends(authenticate)):
    _, row = _granted_table(caller, share, schema, table)
    _readable(row)
    dt, _root = protocol.open_delta(row)
    protocol.check_readable(dt)
    return _ndjson([protocol.protocol_line(), protocol.metadata_line(dt, row)], dt.version(), request)


# ---------- reading data ----------

def _require_history(row: dict[str, Any], what: str) -> None:
    if not row["history"]:
        raise bad_request(f"{what} needs history sharing, which is not enabled for this table.")


def _query(request: Request, caller: Caller, row: dict[str, Any], body: dict[str, Any]) -> Response:
    _readable(row)
    dt, root = protocol.open_delta(row)
    protocol.check_readable(dt)
    latest = dt.version()
    url_for = _url_maker(request, caller, row)
    headers = _file_id_header(request)
    starting, ending = _int(body.get("startingVersion"), "startingVersion", 0), _int(body.get("endingVersion"), "endingVersion", 0)
    version, timestamp = _int(body.get("version"), "version", 0), body.get("timestamp")
    if timestamp is not None and not isinstance(timestamp, str):
        raise bad_request("timestamp must be a string.")
    if sum(x is not None for x in (version, timestamp, starting)) > 1:
        raise bad_request("Use only one of version, timestamp and startingVersion.")

    if starting is not None:
        _require_history(row, "Reading from startingVersion")
        protocol.check_version(dt, starting)
        end = min(latest, ending) if ending is not None else latest
        if end < starting:
            raise bad_request("endingVersion cannot be before startingVersion.")
        lines = [protocol.protocol_line(), protocol.metadata_line(dt, row, latest),
                 *protocol.change_lines(dt, root, row, starting, end, url_for, feed=False, historical_metadata=True)]
        _count(request, lines=lines)
        return _ndjson(lines, starting, request, headers)

    versioned = version is not None or timestamp is not None
    if versioned:
        _require_history(row, "Reading a version or timestamp")
        target = protocol.check_version(dt, version) if version is not None else protocol.version_at_or_before(dt, protocol.parse_timestamp(timestamp))
    else:
        target = latest
    snap = dt if target == latest else protocol.open_delta(row, target)[0]
    files = protocol.apply_limit(_prune(protocol.snapshot_files(snap, root), snap, body), _int(body.get("limitHint"), "limitHint", 0))
    ts = protocol.commit_time(dt, root, target) if versioned else None
    lines = [protocol.protocol_line(), protocol.metadata_line(snap, row, target if versioned else None),
             *(protocol.file_line(f, url_for, target if versioned else None, ts) for f in files)]
    _count(request, files)
    return _ndjson(lines, target, request, headers)


def _prune(files: list[protocol.DataFile], dt: Any, body: dict[str, Any]) -> list[protocol.DataFile]:
    hints = body.get("predicateHints")
    if hints is not None and not (isinstance(hints, list) and all(isinstance(h, str) for h in hints)):
        raise bad_request("predicateHints must be a list of SQL expressions.")
    json_hint = body.get("jsonPredicateHints")
    if json_hint is not None and not isinstance(json_hint, (str, dict)):
        raise bad_request("jsonPredicateHints must be a JSON string.")
    return predicates.prune(files, protocol.partition_kinds(dt), hints, json_hint)


@router.post("/shares/{share}/schemas/{schema}/tables/{table}/query")
async def query_table(share: str, schema: str, table: str, request: Request, caller: Caller = Depends(authenticate)):
    raw = await request.body()
    try:
        body = json.loads(raw) if raw.strip() else {}
    except ValueError:
        raise bad_request("The request body is not valid JSON.") from None
    if not isinstance(body, dict):
        raise bad_request("The request body must be a JSON object.")
    _, row = await run_in_threadpool(_granted_table, caller, share, schema, table)
    return await run_in_threadpool(_query, request, caller, row, body)


def _changes(request: Request, caller: Caller, row: dict[str, Any]) -> Response:
    _readable(row)
    _require_history(row, "The change data feed")
    dt, root = protocol.open_delta(row)
    protocol.check_readable(dt)
    q = request.query_params
    latest = dt.version()
    if q.get("startingVersion") is not None and q.get("startingTimestamp") is not None:
        raise bad_request("Use only one of startingVersion and startingTimestamp.")
    if q.get("endingVersion") is not None and q.get("endingTimestamp") is not None:
        raise bad_request("Use only one of endingVersion and endingTimestamp.")
    if q.get("startingVersion") is not None:
        start = protocol.check_version(dt, _int(q.get("startingVersion"), "startingVersion", 0) or 0)
    elif q.get("startingTimestamp") is not None:
        start = protocol.version_at_or_after(dt, protocol.parse_timestamp(q["startingTimestamp"]))
    else:
        raise bad_request("A start is required: startingVersion or startingTimestamp.")
    if q.get("endingVersion") is not None:
        end = min(latest, _int(q.get("endingVersion"), "endingVersion", 0) or 0)
    elif q.get("endingTimestamp") is not None:
        end = protocol.version_at_or_before(dt, protocol.parse_timestamp(q["endingTimestamp"]))
    else:
        end = latest
    if end < start:
        raise bad_request("The end of the range is before its start.")
    historical = q.get("includeHistoricalMetadata", "").lower() == "true"
    lines = [protocol.protocol_line(), protocol.metadata_line(dt, row),
             *protocol.change_lines(dt, root, row, start, end, _url_maker(request, caller, row), feed=True, historical_metadata=historical)]
    _count(request, lines=lines)
    return _ndjson(lines, start, request, _file_id_header(request))


@router.get("/shares/{share}/schemas/{schema}/tables/{table}/changes")
def table_changes(share: str, schema: str, table: str, request: Request, caller: Caller = Depends(authenticate)):
    _, row = _granted_table(caller, share, schema, table)
    return _changes(request, caller, row)


# ---------- file downloads ----------

def _file_path(request: Request, signed: str) -> Path:
    """The file a signed URL names, after proving the URL, the token behind it, the recipient's address and the table's grant."""
    claim = signing.verify_file(signed)
    if claim is None:
        raise SharingError(401, UNAUTHENTICATED, "This file link is not valid or has expired. Request the table again for fresh links.")
    found = store.token_by_id(str(claim.get("k")))
    if found is None:
        raise SharingError(401, UNAUTHENTICATED, "This file link is not valid or has expired. Request the table again for fresh links.")
    _admit(request, Caller(found["recipient"], found["token"], _client_ip(request)))
    row = store.share_table_by_id(str(claim.get("t")))
    if row is None or row["share_id"] not in {s["id"] for s in store.recipient_shares(found["recipient"]["id"])}:
        raise not_found("The table of this file is no longer shared with this recipient.")
    _readable(row)
    base = delta.location(row["catalog"], row["source_schema"], row["source_table"], row["engine"])
    if base is None or "://" in base:
        raise not_found("The table of this file is no longer available.")
    root = Path(base).resolve()
    rel = protocol.safe_path(root, str(claim.get("p")))
    full = (root / rel).resolve()
    if root not in full.parents or full.suffix != ".parquet" or not full.is_file():
        raise not_found("The file is no longer available.")
    return full


@router.get("/files/{signed}")
@router.head("/files/{signed}")
def download_file(signed: str, request: Request):
    path = _file_path(request, signed)
    request.state.unlogged = True  # the query that listed the file recorded files and bytes; only refusals are logged per file
    return FileResponse(path, media_type="application/octet-stream")
