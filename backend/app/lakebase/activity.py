# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What is happening on an instance: its sessions, ending them, and the connection log of the pooler.

Sessions come from `pg_stat_activity` (client backends only; PostgreSQL's own workers never appear). Ending one is refused for this connection, for any
backend that is not a client session and for every session of the instance's administrator role: those are the application's own connections, and
cutting one off in the middle of a statement would damage the platform, not a user. Ending a session that no longer exists is a success with `gone: true`.

The connection log is the PgBouncer log file, read from its tail and parsed into connects, disconnects and failed logins with the reason PgBouncer gave. A
log line never carries a password; the text is cut to `MESSAGE_MAX` characters anyway.
"""
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.lakebase import instances
from app.lakebase import sql as lbsql
from app.lakebase.errors import LakebaseError

QUERY_PREVIEW = 300
PAGE_MAX = 200
LOG_READ_BYTES = 1024 * 1024
LOG_LIMIT_MAX = 500
MESSAGE_MAX = 300
EVENT_KINDS = ("connect", "disconnect", "failed_login")
_LINE = re.compile(r"^(?P<ts>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d+)?) (?P<zone>[A-Z]+) \[\d+\] (?P<level>[A-Z]+) (?:(?P<conn>C-0x[0-9a-f]+): "
                   r"(?P<db>[^/\s]*)/(?P<user>[^@\s]*)@(?P<addr>\S+) )?(?P<msg>.*)$")
_ATTEMPT = re.compile(r"^login attempt: db=(?P<db>\S+) user=(?P<user>\S+)")
_CLOSING = re.compile(r"^closing because: (?P<why>.*?)(?: \(age=\S+\))?$")
_FAILURE = re.compile(r"^pooler error: (?P<why>.*)$")
_NO_SUCH_USER = re.compile(r"^no such user: ")
_REASONS = {"SASL authentication failed": "wrong password", "SSL required": "TLS is required", "login rejected": "not allowed for this user, address or database",
            "password authentication failed": "wrong password"}


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds") if value else None


# ------------------------------------------------------------------------------------------------------------------------------ sessions

def sessions(inst: instances.Instance, *, only_roles: list[str] | None, state: str = "", database: str = "", user: str = "", q: str = "",
             include_idle: bool = True, offset: int = 0, limit: int = 50) -> dict[str, Any]:
    """One page of client sessions. `only_roles` restricts to those roles (a person who is not an administrator sees their own credentials' sessions); the
    query text is part of every row then, since the rows are the caller's own or the caller manages the instance."""
    limit = max(1, min(limit, PAGE_MAX))
    where = ["backend_type = 'client backend'", "pid <> pg_backend_pid()"]
    params: list[Any] = []
    if only_roles is not None:
        where.append("usename = any(%s)")
        params.append(only_roles)
    if state:
        where.append("state = %s")
        params.append(state)
    elif not include_idle:
        where.append("state is distinct from 'idle'")
    if database:
        where.append("datname = %s")
        params.append(database)
    if user:
        where.append("usename = %s")
        params.append(user)
    if q.strip():
        where.append("(position(lower(%s) in lower(coalesce(datname,'') || ' ' || coalesce(usename,'') || ' ' || coalesce(application_name,'') || ' ' || "
                     "coalesce(client_addr::text,'') || ' ' || query)) > 0)")
        params.append(q.strip())
    statement = ("select pid, usename, datname, application_name, host(client_addr) as client_addr, state, wait_event_type, wait_event, backend_start, xact_start, "
                 "query_start, left(query, %s) as query, extract(epoch from (now() - coalesce(query_start, backend_start)))::float8 as seconds, count(*) over() as total "
                 "from pg_stat_activity where " + " and ".join(where) + " order by (state = 'active') desc, query_start asc nulls last, pid limit %s offset %s")  # noqa: S608 - fixed clauses
    with lbsql.connect(inst) as conn:
        rows = conn.execute(statement, [QUERY_PREVIEW, *params, limit, offset]).fetchall()  # type: ignore[arg-type]
    return {"sessions": [{"pid": r["pid"], "user": r["usename"], "database": r["datname"], "application": r["application_name"], "client_address": r["client_addr"],
                          "state": r["state"], "wait_event_type": r["wait_event_type"], "wait_event": r["wait_event"], "backend_start": _iso(r["backend_start"]),
                          "transaction_start": _iso(r["xact_start"]), "query_start": _iso(r["query_start"]), "duration_seconds": round(r["seconds"], 1),
                          "query": r["query"]} for r in rows],
            "total": rows[0]["total"] if rows else 0, "limit": limit, "offset": offset}


def end_session(inst: instances.Instance, pid: int, *, cancel: bool) -> dict[str, Any]:
    """Cancel the running statement of a session (`cancel`) or end the session. Returns who it was for the audit row (never the query text)."""
    admin = lbsql.admin_config(inst)["user"]
    with lbsql.connect(inst) as conn:
        row = conn.execute("select usename, datname, backend_type, pid = pg_backend_pid() as own from pg_stat_activity where pid = %s", (pid,)).fetchone()
        if row is None:
            return {"pid": pid, "done": False, "gone": True, "user": None, "database": None}
        if row["own"] or row["backend_type"] != "client backend" or row["usename"] == admin:
            raise LakebaseError("This is a connection the platform itself uses, so it is not ended from here.", status=409, code="protected_session")
        done = conn.execute("select pg_cancel_backend(%s) as ok" if cancel else "select pg_terminate_backend(%s) as ok", (pid,)).fetchone()["ok"]
    return {"pid": pid, "done": bool(done), "gone": False, "user": row["usename"], "database": row["datname"]}


# ------------------------------------------------------------------------------------------------------------------------------ log

def _tail_lines(path: Path) -> list[str]:
    try:
        with path.open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - LOG_READ_BYTES))
            data = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    lines = data.splitlines()
    return lines[1:] if size > LOG_READ_BYTES and lines else lines


def _stamp(match: re.Match[str]) -> str:
    """PgBouncer stamps lines in the server's local time and names the zone; UTC stays UTC, anything else is read as this machine's local time."""
    naive = datetime.strptime(match["ts"].split(".")[0], "%Y-%m-%d %H:%M:%S")
    when = naive.replace(tzinfo=timezone.utc) if match["zone"] == "UTC" else naive.astimezone()
    return when.astimezone(timezone.utc).isoformat(timespec="seconds")


def _events(path: Path) -> list[dict[str, Any]]:
    """Every connection event in the tail of the log, oldest first. PgBouncer reuses its client ids, so the lines of one connection are grouped by the
    client's address and port; a group with a pooler error is a failed login, any other is a connect and, once closed, a disconnect. The console logins
    of the application itself are left out."""
    groups: list[dict[str, Any]] = []
    open_groups: dict[str, dict[str, Any]] = {}
    for line in _tail_lines(path):
        m = _LINE.match(line)
        if not m or not m["conn"]:
            continue
        msg = m["msg"][:MESSAGE_MAX]
        key = m["addr"]
        group = open_groups.get(key)
        starts = _ATTEMPT.match(msg) or _NO_SUCH_USER.match(msg)
        if group is None or (starts and group.get("closed")):
            group = open_groups[key] = {"time": _stamp(m), "address": key.rsplit(":", 1)[0], "user": None, "database": None, "failure": None, "closed": None, "closed_at": None, "no_user": False}
            groups.append(group)
        if a := _ATTEMPT.match(msg):
            group.update(user=a["user"], database=a["db"])
        elif _NO_SUCH_USER.match(msg):
            group["no_user"] = True
        elif f := _FAILURE.match(msg):
            group["failure"] = f["why"]
        elif c := _CLOSING.match(msg):
            group.update(closed=c["why"], closed_at=_stamp(m))
    events: list[dict[str, Any]] = []
    for g in groups:
        if g["database"] == "pgbouncer":
            continue
        base = {"address": g["address"], "user": g["user"], "database": g["database"]}
        if g["failure"]:
            events.append({**base, "time": g["time"], "kind": "failed_login", "detail": _reason(g["failure"], g["no_user"])})
        elif g["user"]:
            events.append({**base, "time": g["time"], "kind": "connect", "detail": "login accepted"})
            if g["closed"]:
                events.append({**base, "time": g["closed_at"], "kind": "disconnect", "detail": g["closed"]})
    return sorted(events, key=lambda e: e["time"])


def _reason(raw: str, unknown_user: bool) -> str:
    """PgBouncer's wording for a refused login, in plain words."""
    if unknown_user:
        return "unknown user"
    return _REASONS.get(raw, raw)


def connection_log(path: Path, *, limit: int = 100, kind: str = "", user: str = "") -> dict[str, Any]:
    """The newest `limit` events (newest first) of one kind and/or one user, and how many matched."""
    limit = max(1, min(limit, LOG_LIMIT_MAX))
    found = [e for e in _events(path) if (not kind or e["kind"] == kind) and (not user or e["user"] == user)]
    return {"events": list(reversed(found))[:limit], "total": len(found), "limit": limit}


def last_logins(path: Path) -> dict[str, str]:
    """{role: time of its latest accepted login} from the log tail."""
    seen: dict[str, str] = {}
    for e in _events(path):
        if e["kind"] == "connect":
            seen[e["user"]] = e["time"]
    return seen
