# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Helpers shared by every data trust module: table names, governed reads, error mapping, notifications.

Every statement the data trust modules run goes through `app.engines.get_engine`, so row filters and column masks apply to the
principal that is running (the caller for requests, the object's owner for scheduled work, see `as_actor`).
"""
import logging
import math
import re
import time
from contextlib import contextmanager
from datetime import date, datetime, time as dtime
from decimal import Decimal
from typing import Any, Iterator

from fastapi import HTTPException

from app.auth import config as auth_config
from app.auth import rbac
from app.governance import context as governance
from app.engines import EngineError, get_engine
from app.engines.base import QueryResult, quote_string
from app.governance import rewrite as governance_rewrite
from app.governance.context import identity_of
from app.notify import emit
from app.stores import catalog as catalog_store
from app.stores import policies as policy_store
from app.stores import settings as settings_store

log = logging.getLogger("uvicorn.error")

_IDENT = re.compile(r"^[^\x00-\x1f\\]{1,200}$")  # no backslash: chDB and Spark read it as an escape inside quotes, and `quote` only doubles the quote


class QualityError(Exception):
    """A problem the user can fix (unknown table, bad definition, nothing to do). `status` is the HTTP status it maps to."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@contextmanager
def errors() -> Iterator[None]:
    """Map quality, engine and lookup errors to HTTP errors in a route body."""
    try:
        yield
    except QualityError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    except governance_rewrite.DataPolicyDenied as e:
        raise HTTPException(status_code=403, detail=str(e)) from e
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e).strip("'\"")) from e
    except EngineError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


def now_ms() -> int:
    return int(time.time() * 1000)


# ---------------------------------------------------------------- names and statements

def split_fqn(fqn: str) -> tuple[str, str, str]:
    """`catalog.schema.table` as its three parts. Names with dots inside are not addressable here (the catalog API has the same rule)."""
    parts = fqn.strip().split(".")
    if len(parts) != 3 or not all(p and _IDENT.match(p) for p in parts):
        raise QualityError(f"'{fqn}' is not a table name; use catalog.schema.table")
    return parts[0], parts[1], parts[2]


def quote(*parts: str) -> str:
    return ".".join('"' + p.replace('"', '""') + '"' for p in parts)


def table_ref(fqn: str) -> str:
    return quote(*split_fqn(fqn))


def literal(text: str, engine: str | None = None) -> str:
    return quote_string(text, engine)


def engine(name: str | None = None) -> Any:
    """The governed engine `name` (default engine when empty)."""
    try:
        return get_engine(name or None)
    except EngineError as e:
        raise QualityError(str(e)) from e


def scalar(eng: Any, sql: str) -> Any:
    r = eng.execute(sql, 1)
    return r.rows[0][0] if r.rows else None


def table_kind(eng: Any, fqn: str) -> str:
    """TABLE or VIEW, or QualityError (404) when the table does not exist for this engine."""
    c, s, t = split_fqn(fqn)
    r = eng.execute("select table_type from information_schema.tables where table_catalog = " + literal(c, eng.name) +
                    " and table_schema = " + literal(s, eng.name) + " and table_name = " + literal(t, eng.name), 1)
    if not r.rows:
        raise QualityError(f"{fqn} does not exist", 404)
    return "VIEW" if "VIEW" in str(r.rows[0][0]).upper() else "TABLE"


def columns(eng: Any, fqn: str) -> list[dict[str, Any]]:
    """[{name, type, nullable}] in column order; empty when the table does not exist. A Delta table is a view over its files in DuckDB, which reports every column as
    nullable, so its NOT NULL columns are read from the Delta schema, the one the table enforces."""
    c, s, t = split_fqn(fqn)
    r = eng.execute("select column_name, data_type, is_nullable from information_schema.columns where table_catalog = " + literal(c, eng.name) +
                    " and table_schema = " + literal(s, eng.name) + " and table_name = " + literal(t, eng.name) + " order by ordinal_position", 100000)
    cols = [{"name": n, "type": str(ty), "nullable": str(nl).upper() != "NO"} for n, ty, nl in r.rows]
    required = _delta_not_null(c, s, t) if cols and eng.name == "duckdb" else set()
    return [{**col, "nullable": False} if col["name"] in required else col for col in cols]


def _delta_not_null(catalog: str, schema: str, table: str) -> set[str]:
    """Names of the NOT NULL columns of a Delta table (none for any other table, or when its log cannot be read)."""
    from app.lake import delta

    try:
        if not delta.is_delta(catalog, schema, table):
            return set()
        return {name for name, nullable in delta.nullable_columns(catalog, schema, table).items() if not nullable}
    except Exception:  # noqa: BLE001 - a log that cannot be read leaves the nullability DuckDB reports
        return set()


def require_columns(eng: Any, fqn: str) -> list[dict[str, Any]]:
    cols = columns(eng, fqn)
    if not cols:
        raise QualityError(f"{fqn} does not exist or has no columns", 404)
    return cols


def jsonable(v: Any) -> Any:
    """A value as JSON can carry it (dates as ISO text, decimals as text, NaN and infinity as null)."""
    if v is None or isinstance(v, (bool, str)):
        return v
    if isinstance(v, int):
        return v if abs(v) < 2**53 else str(v)
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, (datetime, date, dtime)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "0x" + bytes(v).hex()
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [jsonable(x) for x in v]
    return str(v)


def rows_json(result: QueryResult) -> dict[str, Any]:
    return {"columns": result.columns, "rows": [[jsonable(v) for v in row] for row in result.rows], "truncated": result.truncated, "governed": result.governed}


def owner_of(fqn: str) -> str | None:
    """The catalog owner of a table when someone is recorded (not the placeholder), for notification audience."""
    owner = catalog_store.owner_of(fqn)
    return None if owner == catalog_store.DEFAULT_OWNER else owner


# ---------------------------------------------------------------- who is running

@contextmanager
def as_actor(username: str | None) -> Iterator[None]:
    """Unattended work (schedules) runs as the account that owns the object: with sign-in on and no active account it raises
    `governance.IdentityGone` before the body runs (see `scheduler.submit`). A request already carries its own principal and is left alone."""
    with governance.as_owner(username):
        yield


def restricted_for(principal: dict[str, Any], fqn: str) -> bool:
    """True when a row filter or column mask applies to `principal` on the table, so values derived from the data (observed values, failing
    rows) must not be shown from a stored copy made by someone else."""
    return governance_rewrite.is_restricted(fqn, identity_of(principal))


def numbers_hidden(principal: dict[str, Any], fqn: str) -> bool:
    """True when numbers derived from the table's rows (counts, observed values, the series of a metric) must not be shown to `principal` from a stored copy:
    a row filter or column mask applies to them, or they do not hold SELECT on the table. Databricks gives the health of a table to anyone who may browse it and
    its quality details to those with SELECT (https://docs.databricks.com/gcp/en/data-governance/unity-catalog/data-quality-monitoring/anomaly-detection)."""
    return restricted_for(principal, fqn) or not rbac.can_object(principal["id"], "table", fqn, "CAN_READ")


def restricted_now(fqn: str) -> bool:
    """True when a row filter or column mask applies, on this table, to whoever is running: the caller of a request, the owner of unattended work."""
    return governance_rewrite.is_restricted(fqn, governance.current_identity())


def policies_on(fqn: str) -> tuple[bool, set[str]]:
    """What the data policies do to the running identity on a table: (a row filter applies, lower-cased names of the columns a mask applies to, by column or by tag).
    A run that stores numbers refuses the first (they would count only the rows that person may see) and records the second as masked instead of measuring them."""
    index = governance_rewrite.Index(governance.current_identity(), policy_store.snapshot())
    key = fqn.lower()
    return key in index.filters, set(index.masks_for(key))


def require_whole_table(fqn: str, what: str) -> None:
    """QualityError (403) when a data policy limits the running identity on the table. What a run, scan or collection stores is shown to everyone who may read the
    table, so it must be measured on the whole table: a monitor series or a scan taken through a row filter would show one person's part as what the table holds."""
    if restricted_now(fqn):
        raise QualityError(f"A row filter or column mask applies to the account running this on {fqn}, so {what} would store numbers measured on only part of the table "
                           "for everyone to read. Ask someone the policy does not cover to do it.", 403)


@contextmanager
def as_owner_of(owner: str | None, principal: dict[str, Any]) -> Iterator[None]:
    """A request that runs a stored object's work now (collect now) acts as the object's owner, as its schedule does, so one series is never fed by two
    different views of the table. With sign-in on and no active owner account it raises QualityError (409) and nothing runs."""
    if not owner or owner == principal["username"] or not auth_config.enabled():
        yield
        return
    account = settings_store.principal_by_username(owner)
    if account is None:
        raise QualityError(f"The account {owner} that this runs as no longer exists or is deactivated. Ask an administrator to restore it or hand the work to someone else.", 409)
    with governance.as_principal(account):
        yield


def actor_name(principal: dict[str, Any]) -> str:
    return principal["username"]


# ---------------------------------------------------------------- notifications

def notify(event: str, title: str, body: str, url: str, owner: str | None, kind: str | None = None, **extra: Any) -> None:
    """Raise a notification event (see app/notify/events.py). `url` is app-relative."""
    payload: dict[str, Any] = {"title": title, "body": body, "url": url, "owner": owner or "", **extra}
    if kind:
        payload["kind"] = kind
    emit(event, payload)


def page_url(path: str) -> str:
    return path if path.startswith("/") else f"/{path}"


def public_url(path: str) -> str:
    return f"{auth_config.frontend_url()}{page_url(path)}"
