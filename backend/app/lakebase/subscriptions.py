# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Logical replication into a managed instance: migrate an existing PostgreSQL in and keep it in sync until cutover (the other direction, publishing out of the
instance, is `replication.py`).

A subscription is created by the administrator role (`CREATE SUBSCRIPTION` needs a superuser or `pg_create_subscription`, and must run outside a transaction block, which
`lakebase.sql.connect` does). The source is only ever read from here: nothing is created or changed on it. Showing the checks it needs (`inspect_source`) is how the
person learns what to fix there.

The source's password never enters the subscription. `pg_subscription.subconninfo` is stored in clear text and so ends up in the WAL, in pgBackRest backups and in clones.
The password is sealed in the Managed PostgreSQL vault (`store.secret_set`) and written to a password file (`<work dir>/replication/<id>.pgpass`, mode 0600) that the connection string
names with `passfile=`. libpq matches that file's host field against `host=`, never against `hostaddr=`, so the connection string carries both: `host` (the name the person
typed, used for the password and for TLS) and `hostaddr` (the address `app.netsafe` judged, so the server connects to the address that passed and never resolves the name again).
A password file that went missing is written again from the vault when the subscription is enabled.

Restores. A copy of the data must never consume the slot of the original: pgBackRest excludes replication slots, but the restored catalog still lists every subscription
as enabled with the original's slot name. `hold` stops the apply workers before the restored server starts (`max_logical_replication_workers = 0`), `detach_all` disables each
subscription and sets `slot_name = NONE` (the slot on the source is not touched; the person drops it there) and `release` lifts the hold with one restart.
"""
import hashlib
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

from app import netsafe
from app.lakebase import confd, instances, store
from app.lakebase import sql as lbsql
from app.lakebase.errors import Conflict, LakebaseError, NotFound
from app.lakebase.extensions import database_name

SUB_NAME = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
SLOT_NAME = re.compile(r"^[a-z0-9_]{1,63}$")
SSL_MODES = ("disable", "prefer", "require", "verify-ca", "verify-full")
SOURCE_CONNECT_TIMEOUT_SECONDS = 10
SOURCE_STATEMENT_TIMEOUT_MS = 15_000
CREATE_TIMEOUT_MS = 120_000
LIST_LIMIT = 200
TABLE_LIMIT = 500
NOT_READY_SAMPLE = 20
SEQUENCE_LIMIT = 200
LAG_OK_BYTES = 1 << 20  # a source that is quiet still advances a little: up to 1 MiB behind counts as caught up
HOLD_SECTION = "replication_hold"
SUBSCRIBED_KEY = "replication.subscribed"  # true once this instance has had a subscription: the restores then hold the apply workers
DETACHED_KEY = "replication.detached"  # {"<database>/<name>": the slot the subscription had before a restore cut it loose}
TABLE_STATES = {"i": "Waiting to start", "d": "Copying rows", "f": "Copy finished", "s": "Synchronized", "r": "Ready"}
READY = "r"


@dataclass(frozen=True)
class Source:
    """An external PostgreSQL to copy from. `address` is what `app.netsafe` judged for `host`; every connection goes to it."""
    host: str
    port: int
    database: str
    user: str
    password: str
    sslmode: str
    address: str


def source(host: str, port: int, database: str, user: str, password: str, sslmode: str) -> Source:
    """The source with its host resolved and judged once (private and loopback hosts only when `LAKEHOUSE_FETCH_ALLOW_HOSTS` lists them, as for every outbound feature)."""
    if sslmode not in SSL_MODES:
        raise LakebaseError(f"The TLS mode is one of {', '.join(SSL_MODES)}.", code="invalid_sslmode")
    try:
        address = netsafe.resolve(host, port)[0]
    except netsafe.UnsafeTarget as e:
        raise LakebaseError(str(e), code="source_refused") from e
    return Source(host, port, database, user, password, sslmode, address)


def _params(src: Source) -> dict[str, Any]:
    out: dict[str, Any] = {"host": src.host, "hostaddr": src.address, "port": src.port, "dbname": src.database, "user": src.user, "sslmode": src.sslmode,
                           "connect_timeout": SOURCE_CONNECT_TIMEOUT_SECONDS}
    if src.sslmode in ("verify-ca", "verify-full"):
        out["sslrootcert"] = "system"
    return out


def _first_line(e: BaseException) -> str:
    text = str(e).strip()
    return text.splitlines()[0] if text else type(e).__name__


@contextmanager
def _source(src: Source) -> Iterator[psycopg.Connection]:
    """A read-only autocommit connection to the source (the session itself refuses writes). Failures are LakebaseError with the source's own words."""
    try:
        conn = psycopg.connect(**_params(src), password=src.password, autocommit=True, row_factory=dict_row,
                               options=f"-c default_transaction_read_only=on -c statement_timeout={SOURCE_STATEMENT_TIMEOUT_MS}")
    except psycopg.Error as e:
        raise LakebaseError(f"Could not connect to the source: {_first_line(e)}", code="source_unreachable") from e
    try:
        yield conn
    except psycopg.Error as e:
        raise LakebaseError(f"The source refused a check: {_first_line(e)}", code="source_error") from e
    finally:
        conn.close()


# ------------------------------------------------------------------------------------------------------------------------------- the source's side

def inspect_source(inst: instances.Instance, database: str | None, src: Source, publications: list[str]) -> dict[str, Any]:
    """Read what a subscription needs from the source and say what is wrong: `problems` stop a subscription, `warnings` do not. `missing_locally` lists published tables that
    do not exist in this database yet (logical replication copies rows, never table definitions, so they have to be created first)."""
    db = database_name(inst, database)
    with _source(src) as conn:
        info = conn.execute("select current_setting('server_version') as version, current_setting('wal_level') as wal_level, "
                            "(select rolsuper or rolreplication from pg_roles where rolname = current_user) as can_replicate, "
                            "current_setting('max_replication_slots')::int - (select count(*) from pg_replication_slots) as slots_free").fetchone()
        assert info is not None
        pubs = conn.execute("select p.pubname as name, p.puballtables as all_tables, (select count(*) from pg_publication_tables t where t.pubname = p.pubname) as table_count "
                            "from pg_publication p order by 1 limit %s", (LIST_LIMIT,)).fetchall()
        known = {p["name"] for p in pubs}
        wanted = publications or sorted(known)
        rows = conn.execute("select t.pubname, t.schemaname as schema, t.tablename as name, c.relreplident = 'd' and not exists (select 1 from pg_index i where i.indrelid = c.oid and i.indisprimary) as no_key "
                            "from pg_publication_tables t join pg_namespace n on n.nspname = t.schemaname join pg_class c on c.relnamespace = n.oid and c.relname = t.tablename "
                            "where t.pubname = any(%s) order by 2, 3 limit %s", (wanted, TABLE_LIMIT + 1)).fetchall()
    tables = rows[:TABLE_LIMIT]
    missing_local: list[str] = []
    if tables:
        found = lbsql.query(inst, "select t.s as schema, t.n as name from unnest(%s::text[], %s::text[]) as t(s, n) where exists (select 1 from pg_class c join pg_namespace n on n.oid = c.relnamespace "
                                  "where n.nspname = t.s and c.relname = t.n and c.relkind in ('r', 'p'))", [[t["schema"] for t in tables], [t["name"] for t in tables]], database=db)
        have = {(r["schema"], r["name"]) for r in found}
        missing_local = sorted({f"{t['schema']}.{t['name']}" for t in tables if (t["schema"], t["name"]) not in have})
    problems: list[str] = []
    warnings: list[str] = []
    if info["wal_level"] != "logical":
        problems.append(f"The source's wal_level is {info['wal_level']}. A publisher needs wal_level = logical: set it there and restart that server.")
    if not info["can_replicate"]:
        problems.append(f"The role {src.user} on the source needs the REPLICATION attribute, or has to be a superuser.")
    if info["slots_free"] < 1:
        problems.append("The source has no free replication slot. Raise max_replication_slots there, or drop a slot nobody uses.")
    absent = [p for p in publications if p not in known]
    if absent:
        problems.append(f"The source has no publication named {', '.join(absent)}. Create it there first (CREATE PUBLICATION name FOR TABLE ...).")
    if not publications and not known:
        problems.append("The source has no publication. Create one there first (CREATE PUBLICATION name FOR TABLE ...).")
    if missing_local:
        shown = ", ".join(missing_local[:10]) + (f" and {len(missing_local) - 10} more" if len(missing_local) > 10 else "")
        problems.append(f"These published tables do not exist in {db} yet: {shown}. Create them first with the same columns (for example pg_dump --schema-only on the source).")
    bare = sorted({f"{t['schema']}.{t['name']}" for t in tables if t["no_key"]})
    if bare:
        warnings.append(f"{', '.join(bare[:5])}{' and more' if len(bare) > 5 else ''} {'has' if len(bare) == 1 else 'have'} no primary key on the source: its updates and deletes cannot be replicated.")
    if len(rows) > TABLE_LIMIT:
        warnings.append(f"Only the first {TABLE_LIMIT} published tables were checked.")
    return {"reachable": True, "server_version": info["version"], "wal_level": info["wal_level"], "can_replicate": bool(info["can_replicate"]), "slots_free": info["slots_free"],
            "publications": pubs, "table_count": len(tables), "missing_locally": missing_local, "problems": problems, "warnings": warnings, "ok": not problems}


# ------------------------------------------------------------------------------------------------------------------------------- password file and vault

def _key(database: str, name: str) -> str:
    return hashlib.sha256(f"{database}\0{name}".encode()).hexdigest()[:20]


def _secret_name(database: str, name: str) -> str:
    return f"replication.{_key(database, name)}"


def _passfile(inst: instances.Instance, database: str, name: str) -> Path:
    return instances.work_dir(inst, "replication") / f"{_key(database, name)}.pgpass"


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace(":", "\\:")


def _write_passfile(path: Path, host: str, port: int, user: str, password: str) -> None:
    """One line `host:port:*:user:password`, mode 0600 from the first byte (libpq ignores a file that others can read)."""
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(f"{_escape(host)}:{port}:*:{_escape(user)}:{_escape(password)}\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _forget_credentials(inst: instances.Instance, database: str, name: str) -> None:
    store.secret_delete(inst.id, _secret_name(database, name))
    _passfile(inst, database, name).unlink(missing_ok=True)


def _restore_passfile(inst: instances.Instance, database: str, name: str, info: dict[str, str]) -> None:
    """Write the password file again from the vault when it is gone (a copied data directory, a cleaned work directory)."""
    path = _passfile(inst, database, name)
    if "passfile" not in info or Path(info["passfile"]) != path or path.exists():
        return
    try:
        password = store.secret_get(inst.id, _secret_name(database, name))
    except store.SecretUnreadable as e:
        raise LakebaseError("The stored password of this subscription cannot be opened. Drop the subscription and create it again.", status=409, code="secret_unreadable") from e
    if password is None:
        raise LakebaseError("The password of this subscription is not stored here. Drop the subscription and create it again.", status=409, code="secret_missing")
    _write_passfile(path, info["host"], int(info.get("port") or 5432), info["user"], password)


# ------------------------------------------------------------------------------------------------------------------------------- reading

def _info(conninfo: str) -> dict[str, str]:
    try:
        return conninfo_to_dict(conninfo)  # type: ignore[return-value]
    except psycopg.ProgrammingError:
        return {}


def _one(conn: psycopg.Connection, name: str) -> dict[str, Any]:
    row = conn.execute("select s.oid as id, s.subname as name, pg_get_userbyid(s.subowner) as owner, s.subenabled as enabled, s.subslotname as slot_name, s.subpublications as publications, "
                       "s.subconninfo as conninfo from pg_subscription s "
                       "where s.subname = %s and s.subdbid = (select oid from pg_database where datname = current_database())", (name,)).fetchone()
    if row is None:
        raise NotFound(f"There is no subscription named {name} in this database.", code="subscription_not_found")
    return row


def _state(enabled: bool, detached: bool, total: int, ready: int, running: bool) -> str:
    if detached:
        return "detached"
    if not enabled:
        return "disabled"
    if total == 0 or ready < total:
        return "copying" if running else "starting"
    return "streaming" if running else "stopped"


def _describe(conn: psycopg.Connection, db: str, subs: list[dict[str, Any]], detached: dict[str, str]) -> list[dict[str, Any]]:
    ids = [s["id"] for s in subs]
    states: dict[int, dict[str, int]] = {}
    for r in conn.execute("select srsubid as sub, srsubstate as state, count(*) as n from pg_subscription_rel where srsubid = any(%s::oid[]) group by 1, 2", (ids,)).fetchall():
        states.setdefault(r["sub"], {})[r["state"]] = r["n"]
    pending: dict[int, list[dict[str, str]]] = {}
    for r in conn.execute("select r.srsubid as sub, r.srsubstate as state, n.nspname as schema, c.relname as name from pg_subscription_rel r join pg_class c on c.oid = r.srrelid "
                          "join pg_namespace n on n.oid = c.relnamespace where r.srsubid = any(%s::oid[]) and r.srsubstate <> %s order by 3, 4 limit %s",
                          (ids, READY, NOT_READY_SAMPLE * max(1, len(ids)))).fetchall():
        rows = pending.setdefault(r["sub"], [])
        if len(rows) < NOT_READY_SAMPLE:
            rows.append({"schema": r["schema"], "name": r["name"], "state": r["state"], "label": TABLE_STATES.get(r["state"], r["state"])})
    workers = {r["subid"]: r for r in conn.execute(
        "select subid, pid, received_lsn::text as received_lsn, latest_end_lsn::text as latest_end_lsn, extract(epoch from now() - last_msg_receipt_time)::float8 as message_age "
        "from pg_stat_subscription where relid is null and subid = any(%s::oid[])", (ids,)).fetchall()}
    errors: dict[int, int] = {}
    if conn.info.server_version >= 150000:
        errors = {r["subid"]: r["apply_error_count"] + r["sync_error_count"] for r in conn.execute(
            "select subid, apply_error_count, sync_error_count from pg_stat_subscription_stats where subid = any(%s::oid[])", (ids,)).fetchall()}
    out = []
    for s in subs:
        info = _info(s["conninfo"])
        counts = states.get(s["id"], {})
        total, ready = sum(counts.values()), counts.get(READY, 0)
        worker = workers.get(s["id"])
        running = bool(worker and worker["pid"])
        gone = s["slot_name"] is None
        out.append({
            "name": s["name"], "owner": s["owner"], "enabled": s["enabled"], "slot_name": s["slot_name"], "publications": s["publications"],
            "detached": gone, "detached_slot": detached.get(f"{db}/{s['name']}") if gone else None,
            "source": {"host": info.get("host"), "port": int(info["port"]) if info.get("port", "").isdigit() else None, "database": info.get("dbname"), "user": info.get("user"), "sslmode": info.get("sslmode")},
            "passfile": "passfile" in info, "password_in_catalog": "password" in info,
            "tables": {"total": total, "ready": ready, "states": counts, "not_ready": pending.get(s["id"], [])},
            "worker": {"running": running, "received_lsn": worker["received_lsn"] if worker else None, "latest_end_lsn": worker["latest_end_lsn"] if worker else None,
                       "message_age_seconds": round(worker["message_age"], 1) if worker and worker["message_age"] is not None else None},
            "errors": errors.get(s["id"]), "state": _state(s["enabled"], gone, total, ready, running)})
    return out


def _detached(inst: instances.Instance) -> dict[str, str]:
    return store.kv_get(inst.id, DETACHED_KEY) or {}


def list_subscriptions(inst: instances.Instance, database: str | None) -> dict[str, Any]:
    """The subscriptions of one database with their source, state, per-table progress and apply worker (at most LIST_LIMIT)."""
    instances.require_managed(inst, "Logical replication")
    db = database_name(inst, database)
    with lbsql.connect(inst, db) as conn:
        subs = conn.execute("select s.oid as id, s.subname as name, pg_get_userbyid(s.subowner) as owner, s.subenabled as enabled, s.subslotname as slot_name, s.subpublications as publications, "
                            "s.subconninfo as conninfo from pg_subscription s where s.subdbid = (select oid from pg_database where datname = current_database()) order by 2 limit %s",
                            (LIST_LIMIT + 1,)).fetchall()
        items = _describe(conn, db, subs[:LIST_LIMIT], _detached(inst)) if subs else []
    return {"database": db, "items": items, "truncated": len(subs) > LIST_LIMIT}


# ------------------------------------------------------------------------------------------------------------------------------- changing

def _publication_names(values: list[str]) -> list[str]:
    names = [v for v in dict.fromkeys(values) if v]
    if not 1 <= len(names) <= 20:
        raise LakebaseError("Name between 1 and 20 publications of the source.", code="publications_required")
    for n in names:
        lbsql.existing_name(n, "A publication name")
    return names


def create(inst: instances.Instance, database: str | None, name: str, src: Source, publications: list[str], *, copy_data: bool, enabled: bool, slot_name: str | None) -> dict[str, Any]:
    """Check the source, store its password, write the password file and run CREATE SUBSCRIPTION. A failure at any step leaves neither the secret nor the file behind.
    The source's problems (wal_level, a missing publication or table, no free slot) are reported before anything is created."""
    instances.require_managed(inst, "Logical replication")
    db = database_name(inst, database)
    if not SUB_NAME.match(name):
        raise LakebaseError("A subscription name starts with a lower-case letter and uses only lower-case letters, digits and underscores (40 characters at most).", code="invalid_name")
    slot = slot_name or name
    if not SLOT_NAME.match(slot):
        raise LakebaseError("A slot name uses only lower-case letters, digits and underscores (63 characters at most).", code="invalid_slot")
    pubs = _publication_names(publications)
    with lbsql.connect(inst, db) as conn:
        if conn.execute("select 1 from pg_subscription where subname = %s and subdbid = (select oid from pg_database where datname = current_database())", (name,)).fetchone():
            raise Conflict(f"A subscription named {name} already exists in {db}.", code="subscription_exists")
    check = inspect_source(inst, db, src, pubs)
    if check["problems"]:
        raise LakebaseError(" ".join(check["problems"]), code="source_not_ready")
    path = _passfile(inst, db, name)
    store.secret_set(inst.id, _secret_name(db, name), src.password)
    try:
        _write_passfile(path, src.host, src.port, src.user, src.password)
        conninfo = make_conninfo(**_params(src), passfile=str(path))
        with lbsql.connect(inst, db, timeout_ms=CREATE_TIMEOUT_MS) as conn:
            conn.execute(sql.SQL("CREATE SUBSCRIPTION {} CONNECTION {} PUBLICATION {} WITH (copy_data = {}, enabled = {}, create_slot = true, slot_name = {})").format(
                sql.Identifier(name), sql.Literal(conninfo), sql.SQL(", ").join(sql.Identifier(p) for p in pubs), sql.SQL("true" if copy_data else "false"),
                sql.SQL("true" if enabled else "false"), sql.Literal(slot)))
    except BaseException:
        _forget_credentials(inst, db, name)
        raise
    store.kv_set(inst.id, SUBSCRIBED_KEY, True)
    return {"name": name, "database": db, "slot_name": slot, "created": True, "warnings": check["warnings"]}


def set_enabled(inst: instances.Instance, database: str | None, name: str, enabled: bool) -> dict[str, Any]:
    instances.require_managed(inst, "Logical replication")
    db = database_name(inst, database)
    with lbsql.connect(inst, db) as conn:
        row = _one(conn, name)
        if enabled and row["slot_name"] is None:
            raise Conflict("This subscription was cut loose from its slot by a restore. Drop it and create it again to reconnect.", code="subscription_detached")
        if enabled:
            _restore_passfile(inst, db, name, _info(row["conninfo"]))
        conn.execute(sql.SQL("ALTER SUBSCRIPTION {} {}").format(sql.Identifier(name), sql.SQL("ENABLE" if enabled else "DISABLE")))
    return {"name": name, "enabled": enabled}


def refresh(inst: instances.Instance, database: str | None, name: str, copy_data: bool) -> dict[str, Any]:
    """Pick up tables added to the source's publication (they must exist here first). Copies their rows unless `copy_data` is false."""
    instances.require_managed(inst, "Logical replication")
    db = database_name(inst, database)
    with lbsql.connect(inst, db, timeout_ms=CREATE_TIMEOUT_MS) as conn:
        row = _one(conn, name)
        if not row["enabled"]:
            raise Conflict("Enable the subscription first: refreshing the publication needs it running.", code="subscription_disabled")
        conn.execute(sql.SQL("ALTER SUBSCRIPTION {} REFRESH PUBLICATION WITH (copy_data = {})").format(sql.Identifier(name), sql.SQL("true" if copy_data else "false")))
    return {"name": name, "refreshed": True}


def drop(inst: instances.Instance, database: str | None, name: str, force_local: bool) -> dict[str, Any]:
    """Drop the subscription and its slot on the source, then forget the stored password. With `force_local` the slot is left alone (the source is gone or unreachable):
    the subscription is cut loose from it first and the answer names the slot to drop on the source. `dropped: false` when it is already gone."""
    instances.require_managed(inst, "Logical replication")
    db = database_name(inst, database)
    detached = _detached(inst)
    left: str | None = detached.get(f"{db}/{name}")  # a subscription a restore cut loose: the slot it had is still on the source
    with lbsql.connect(inst, db, timeout_ms=CREATE_TIMEOUT_MS) as conn:
        try:
            row = _one(conn, name)
        except NotFound:
            _forget_credentials(inst, db, name)
            return {"name": name, "dropped": False, "slot_left_on_source": None}
        ident = sql.Identifier(name)
        if force_local and row["slot_name"] is not None:
            conn.execute(sql.SQL("ALTER SUBSCRIPTION {} DISABLE").format(ident))
            conn.execute(sql.SQL("ALTER SUBSCRIPTION {} SET (slot_name = NONE)").format(ident))
            left = row["slot_name"]
        try:
            conn.execute(sql.SQL("DROP SUBSCRIPTION {}").format(ident))
        except psycopg.Error as e:  # raised inside the connection block, so it is translated here rather than by `lbsql.connect`
            hint = "" if force_local or row["slot_name"] is None else (" If the source cannot be reached, drop the subscription without its slot; the slot then stays on the "
                                                                       "source until you drop it there.")
            raise LakebaseError(f"{_first_line(e)}{hint}", code="sql_error") from e
    _forget_credentials(inst, db, name)
    if detached.pop(f"{db}/{name}", None) is not None:
        store.kv_set(inst.id, DETACHED_KEY, detached)
    return {"name": name, "dropped": True, "slot_left_on_source": left}


# ------------------------------------------------------------------------------------------------------------------------------- cutover

CUTOVER_STEPS = (
    "Stop the applications that write to the source, or put the source in read-only mode.",
    "Run this check again until the lag is within a few kilobytes and every table is ready.",
    "Run the sequence statements below here: sequences are not replicated, so they restart from their old values until you move them.",
    "Point your applications at this instance.",
    "Drop the subscription here. That also drops its slot on the source, which otherwise keeps WAL on the source for ever.",
)


def _source_lag(inst: instances.Instance, db: str, row: dict[str, Any]) -> dict[str, Any]:
    """How far the source is ahead of what this subscription confirmed, from the source itself. Informational: an unreachable source says why instead of failing the check."""
    info = _info(row["conninfo"])
    try:
        password = store.secret_get(inst.id, _secret_name(db, row["name"]))
    except store.SecretUnreadable:
        password = None
    if password is None or not info.get("host") or not info.get("user"):
        return {"known": False, "detail": "The stored password is not available, so the source cannot be asked."}
    try:
        src = source(info["host"], int(info.get("port") or 5432), info.get("dbname", ""), info["user"], password, info.get("sslmode", "prefer"))
        with _source(src) as conn:
            got = conn.execute("select s.active, pg_wal_lsn_diff(pg_current_wal_lsn(), s.confirmed_flush_lsn)::bigint as bytes from pg_replication_slots s where s.slot_name = %s",
                               (row["slot_name"],)).fetchone()
    except LakebaseError as e:
        return {"known": False, "detail": e.message}
    if got is None:
        return {"known": False, "detail": f"The source has no slot named {row['slot_name']}."}
    return {"known": True, "bytes": got["bytes"], "slot_active": got["active"], "detail": ""}


def cutover(inst: instances.Instance, database: str | None, name: str) -> dict[str, Any]:
    """The cutover helper: is every table ready, is the apply worker running, how far behind is the subscription, and which sequences have to be moved. It changes nothing
    and never stops the source: the person does that when the answer says `ready`."""
    instances.require_managed(inst, "Logical replication")
    db = database_name(inst, database)
    with lbsql.connect(inst, db) as conn:
        row = _one(conn, name)
        item = _describe(conn, db, [row], {})[0]
        tables = conn.execute("select n.nspname as schema, c.relname as name, r.srsubstate as state from pg_subscription_rel r join pg_class c on c.oid = r.srrelid join pg_namespace n on n.oid = c.relnamespace "
                              "where r.srsubid = %s order by 1, 2 limit %s", (row["id"], TABLE_LIMIT + 1)).fetchall()
        sequences = conn.execute(
            "select s.oid::regclass::text as sequence, tn.nspname as table_schema, t.relname as table_name, a.attname as column_name from pg_class s "
            "join pg_depend d on d.classid = 'pg_class'::regclass and d.objid = s.oid and d.refclassid = 'pg_class'::regclass and d.deptype in ('a', 'i') "
            "join pg_class t on t.oid = d.refobjid join pg_namespace tn on tn.oid = t.relnamespace join pg_attribute a on a.attrelid = t.oid and a.attnum = d.refobjsubid "
            "where s.relkind = 'S' and t.oid in (select srrelid from pg_subscription_rel where srsubid = %s) order by 1 limit %s", (row["id"], SEQUENCE_LIMIT + 1)).fetchall()
        statements = [sql.SQL("SELECT setval({}, COALESCE((SELECT MAX({}) FROM {}.{}), 1), (SELECT MAX({}) IS NOT NULL FROM {}.{}));").format(
            sql.Literal(q["sequence"]), sql.Identifier(q["column_name"]), sql.Identifier(q["table_schema"]), sql.Identifier(q["table_name"]),
            sql.Identifier(q["column_name"]), sql.Identifier(q["table_schema"]), sql.Identifier(q["table_name"])).as_string(conn) for q in sequences[:SEQUENCE_LIMIT]]
    lag = _source_lag(inst, db, row) if row["slot_name"] else {"known": False, "detail": "The subscription has no slot."}
    waiting = [t for t in tables if t["state"] != READY]
    checks = [
        {"id": "enabled", "ok": item["enabled"] and not item["detached"], "detail": "" if item["enabled"] and not item["detached"] else
         ("The subscription lost its slot in a restore. Drop it and create it again." if item["detached"] else "The subscription is disabled. Enable it to let changes flow.")},
        {"id": "worker", "ok": item["worker"]["running"], "detail": "" if item["worker"]["running"] else "The apply worker is not running. Check the PostgreSQL log for the error it stopped with."},
        {"id": "tables", "ok": not waiting and bool(tables), "detail": "" if not waiting and tables else
         ("The subscription has no tables yet." if not tables else f"{len(waiting)} of {len(tables)} tables are not ready: " + ", ".join(f"{t['schema']}.{t['name']} ({TABLE_STATES.get(t['state'], t['state'])})" for t in waiting[:5]))},
        {"id": "lag", "ok": bool(lag["known"]) and lag["bytes"] <= LAG_OK_BYTES,
         "detail": lag["detail"] if not lag["known"] else ("" if lag["bytes"] <= LAG_OK_BYTES else f"The source is {lag['bytes']} bytes ahead. Stop its writes and check again.")},
    ]
    return {"name": name, "database": db, "ready": all(c["ok"] for c in checks), "checks": checks, "lag": lag,
            "tables": {"total": len(tables), "ready": len(tables) - len(waiting), "truncated": len(tables) > TABLE_LIMIT},
            "sequences": statements, "sequences_truncated": len(sequences) > SEQUENCE_LIMIT, "steps": list(CUTOVER_STEPS)}


# ------------------------------------------------------------------------------------------------------------------------------- restores

def may_have(inst: instances.Instance) -> bool:
    """Whether a restore of this instance should hold the apply workers: it has or had a subscription, or that cannot be told (a stopped server counts as yes)."""
    if store.kv_get(inst.id, SUBSCRIBED_KEY):
        return True
    try:
        return lbsql.query(inst, "select count(*) as n from pg_subscription", database="postgres")[0]["n"] > 0
    except LakebaseError:
        return True


def hold(inst: instances.Instance) -> None:
    """Before the restored server starts: no apply worker may run, so no copy of the data reaches the original's slot."""
    confd.write_section(inst.cluster_dir, HOLD_SECTION, {"max_logical_replication_workers": 0})


def release(inst: instances.Instance) -> None:
    """Lift the hold. The setting needs a restart, which happens only when a hold was there."""
    if confd.write_section(inst.cluster_dir, HOLD_SECTION, {}):
        inst.engine.restart()


def detach_all(inst: instances.Instance) -> list[str]:
    """Disable every subscription of the server and cut it from its slot. The slots on the sources stay and are named in `DETACHED_KEY` for the page."""
    with lbsql.connect(inst, "postgres") as conn:
        rows = conn.execute("select s.subname as name, s.subslotname as slot, d.datname as database from pg_subscription s join pg_database d on d.oid = s.subdbid order by 3, 2").fetchall()
    if not rows:
        return []
    detached = _detached(inst)
    for database in sorted({r["database"] for r in rows}):
        with lbsql.connect(inst, database) as conn:
            for r in (r for r in rows if r["database"] == database):
                ident = sql.Identifier(r["name"])
                conn.execute(sql.SQL("ALTER SUBSCRIPTION {} DISABLE").format(ident))
                if r["slot"]:
                    conn.execute(sql.SQL("ALTER SUBSCRIPTION {} SET (slot_name = NONE)").format(ident))
                    detached[f"{database}/{r['name']}"] = r["slot"]
    store.kv_set(inst.id, DETACHED_KEY, detached)
    store.kv_set(inst.id, SUBSCRIBED_KEY, True)
    return [f"{r['database']}/{r['name']}" for r in rows]
