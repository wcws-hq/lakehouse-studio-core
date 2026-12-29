# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Database credentials issued to people and applications: one PostgreSQL login role per credential.

A credential is a role named `lbu_<name>` (never `lbapi_...`, which belongs to the Data API) created with LOGIN and nothing else: not a superuser, no
CREATEDB, CREATEROLE, REPLICATION or BYPASSRLS. What it may touch comes only from membership in group roles named `lbg_<ro|rw>_<digest>`, one per profile,
database and schema: `read_only` gets CONNECT, USAGE on the schema and SELECT; `read_write` adds INSERT, UPDATE and DELETE and sequence use. Nobody gets
CREATE, so a credential cannot create objects. The pooler additionally lets a credential reach only its own database (see `pooler.py`). CONNECT is not
revoked from PUBLIC on the other databases, because other roles of the cluster (the Data API roles, applications) rely on it; those databases hold no
privileges for the role besides what PUBLIC already has.

The password is generated here (or supplied and checked with the account strength rules), turned into a SCRAM-SHA-256 verifier in this process and only the
verifier is sent to PostgreSQL, so the clear text never appears in a statement, a log or a row. It is returned once by `create`/`rotate`. The pooler
authenticates with the same verifier (read back from PostgreSQL by `active_entries`), so revoking, expiring or rotating applies as soon as the pooler reloads.
The SQLite rows below hold who owns a credential and its limits, nothing secret, and a SHA-256 digest of the verifier that was set (`lb_credential_verifiers`),
which lets `resync` notice after a restore in place that PostgreSQL holds a different password than the one issued.

Each operation is safe to repeat: creating an existing name answers `created: false`, a half-finished create is resumed by the same call, revoking a revoked
credential changes nothing, and every PostgreSQL step is `CREATE or ALTER`, `GRANT` or `DROP ... IF EXISTS`.
"""
import hashlib
import json
import logging
import re
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from typing import Any

import psycopg
from psycopg import sql

from app.auth import rbac, scopes, strength
from app.engines import pg_sandbox
from app.engines.scram import scram_verifier
from app.governance import rewrite
from app.governance.context import identity_of
from app.lakebase import instances, store
from app.lakebase import sql as lbsql
from app.lakebase.errors import Conflict, LakebaseError, NotFound
from app.stores import policies

ROLE_PREFIX = "lbu_"
GROUP_PREFIX = "lbg_"
NAME = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
SCHEMA_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,62}$")
KINDS = ("password", "token")
PROFILES = ("read_only", "read_write")
PROFILE_TAG = {"read_only": "ro", "read_write": "rw"}
MAX_ACTIVE_PER_USER = 10
MAX_SCHEMAS = 20
GRANT_CHUNK = 200
ISSUE_PERMISSIONS = ("engines.manage", "sql.execute")  # who may issue credentials; only `ADMIN_PERMISSIONS` holders get whole schemas
ADMIN_PERMISSIONS = ("engines.manage",)
PASSWORD_BYTES = 32
MIN_PASSWORD_LENGTH = 24
MAX_PASSWORD_LENGTH = 128
TOKEN_MIN_MINUTES = 15
TOKEN_MAX_MINUTES = 30 * 24 * 60
PASSWORD_MAX_MINUTES = 3650 * 24 * 60
DEFAULT_CONNECTION_LIMIT = 10
MAX_CONNECTION_LIMIT = 200
PAGE_MAX = 200
SYSTEM_SCHEMAS = ("information_schema",)
SCHEMA = """
create table if not exists lb_credentials (
  instance text not null, name text not null, role text not null, owner_id text not null, owner_name text not null,
  kind text not null, profile text not null, database text not null, schemas text not null, allowed_addresses text not null default '[]',
  lifetime_minutes integer, expires_at text, connection_limit integer not null, ready integer not null default 0,
  created_at text not null, last_rotated text, revoked_at text, last_used_at text,
  primary key (instance, name)
);
create table if not exists lb_credential_verifiers (instance text not null, name text not null, digest text not null, primary key (instance, name));
create index if not exists lb_credentials_owner on lb_credentials (instance, owner_id);
"""
log = logging.getLogger("uvicorn.error")
_applied: dict[tuple[str, str], str] = {}  # (instance, person's group role) -> digest of the tables the group was last granted by this process
_GRANTS = {
    "read_only": {"tables": "SELECT", "sequences": "SELECT"},
    "read_write": {"tables": "SELECT, INSERT, UPDATE, DELETE", "sequences": "USAGE, SELECT, UPDATE"},
}


def _connect() -> sqlite3.Connection:
    return store.connect(SCHEMA)


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------------------------------------------------------------------ secrets

def generate_password() -> str:
    """A fresh password from the operating system's CSPRNG (43 URL-safe characters, 256 bits)."""
    return secrets.token_urlsafe(PASSWORD_BYTES)


def check_password(password: str, *identity: str) -> None:
    """The rule for a password someone chooses: printable ASCII, at least `MIN_PASSWORD_LENGTH` characters and strong by the account's own estimate."""
    if not password.isascii() or not password.isprintable() or " " in password:
        raise LakebaseError("The password may use printable ASCII characters without spaces.", code="weak_password")
    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        raise LakebaseError(f"The password must be {MIN_PASSWORD_LENGTH} to {MAX_PASSWORD_LENGTH} characters long. Leave it empty to get a generated one.", code="weak_password")
    verdict = strength.evaluate(password, *identity)
    if verdict["problems"] or verdict["score"] < strength.MIN_OK_SCORE:
        raise LakebaseError((verdict["problems"] or ["This password is too easy to guess"])[0] + ". Leave it empty to get a generated one.", code="weak_password")


# ------------------------------------------------------------------------------------------------------------------------------ rows

def role_of(name: str) -> str:
    return ROLE_PREFIX + name


def _expiry(lifetime_minutes: int | None) -> str | None:
    return (_now() + timedelta(minutes=lifetime_minutes)).isoformat(timespec="seconds") if lifetime_minutes else None


def _state(row: sqlite3.Row | dict[str, Any]) -> str:
    if row["revoked_at"]:
        return "revoked"
    if not row["ready"]:
        return "pending"
    if row["expires_at"] and row["expires_at"] <= _now().isoformat(timespec="seconds"):
        return "expired"
    return "active"


def view(row: sqlite3.Row) -> dict[str, Any]:
    """The row as the API returns it: no secret exists in it."""
    return {"name": row["name"], "role": row["role"], "owner_id": row["owner_id"], "owner": row["owner_name"], "kind": row["kind"], "profile": row["profile"],
            "database": row["database"], "schemas": json.loads(row["schemas"]), "allowed_addresses": json.loads(row["allowed_addresses"]),
            "lifetime_minutes": row["lifetime_minutes"], "expires_at": row["expires_at"], "connection_limit": row["connection_limit"], "state": _state(row),
            "created_at": row["created_at"], "last_rotated": row["last_rotated"], "revoked_at": row["revoked_at"], "last_used_at": row["last_used_at"]}


def audit_details(row: sqlite3.Row) -> dict[str, Any]:
    v = view(row)
    return {k: v[k] for k in ("name", "role", "kind", "profile", "database", "schemas", "expires_at", "allowed_addresses", "owner")}


def get(inst: instances.Instance, name: str, owner_id: str | None = None) -> sqlite3.Row:
    """The credential, or NotFound. With `owner_id` another person's credential answers the same NotFound as a missing one."""
    with closing(_connect()) as c:
        row = c.execute("select * from lb_credentials where instance=? and name=?", (inst.id, name)).fetchone()
    if row is None or (owner_id is not None and row["owner_id"] != owner_id):
        raise NotFound(f"There is no credential named {name}.", code="credential_not_found")
    return row


def listing(inst: instances.Instance, *, owner_id: str | None, q: str = "", state: str = "", offset: int = 0, limit: int = 50) -> tuple[list[dict[str, Any]], int]:
    """One page of credentials (newest first) and the total; `owner_id` restricts to one person's. `state`: active, expired, revoked or pending."""
    limit = max(1, min(limit, PAGE_MAX))
    with closing(_connect()) as c:
        rows = c.execute("select * from lb_credentials where instance=? order by created_at desc, name", (inst.id,)).fetchall()
    needle = q.strip().lower()
    out = [view(r) for r in rows if (owner_id is None or r["owner_id"] == owner_id)]
    out = [v for v in out if (not state or v["state"] == state) and (not needle or needle in v["name"] or needle in v["owner"].lower() or needle in v["database"])]
    return out[offset:offset + limit], len(out)


def counts(inst: instances.Instance, owner_id: str | None = None) -> dict[str, int]:
    """Credentials per state for the summary and the limit check."""
    with closing(_connect()) as c:
        rows = c.execute("select * from lb_credentials where instance=?", (inst.id,)).fetchall()
    tally = {"active": 0, "expired": 0, "revoked": 0, "pending": 0}
    for r in rows:
        if owner_id is None or r["owner_id"] == owner_id:
            tally[_state(r)] += 1
    return tally


def _active_count(inst: instances.Instance, owner_id: str) -> int:
    counted = counts(inst, owner_id)
    return counted["active"] + counted["pending"]


# ------------------------------------------------------------------------------------------------------------------------------ PostgreSQL

def group_role(profile: str, database: str, schema: str, scope: str = "") -> str:
    """The group role of a profile on one schema; `scope` is empty for the whole schema (an administrator's credential) or the person's id, whose group holds table
    privileges only on what that person may reach (see `person_tables`)."""
    digest = hashlib.sha256((f"{database}\0{schema}" + (f"\0{scope}" if scope else "")).encode()).hexdigest()[:16]
    return f"{GROUP_PREFIX}{PROFILE_TAG[profile]}_{digest}"


def scope_of(owner_id: str) -> str:
    """Whom a credential's table privileges follow: "" for a person who administers Managed PostgreSQL (they could grant themselves the schema anyway), else their id."""
    return "" if rbac.has_any(owner_id, *ADMIN_PERMISSIONS) else owner_id


def _check_scope(inst: instances.Instance, database: str, schemas: list[str], owner_id: str) -> None:
    """The database and schemas exist, and for a person who does not administer Managed PostgreSQL the database is the one the catalog grants describe (the instance's own):
    in any other database no grant of theirs exists, so no credential can be issued there."""
    with lbsql.connect(inst) as conn:
        if not conn.execute("select 1 from pg_database where datname=%s and not datistemplate and datallowconn", (database,)).fetchone():
            raise LakebaseError(f"The database {database} does not exist on this instance.", status=404, code="database_not_found")
    if scope_of(owner_id) and database != lbsql.admin_config(inst)["database"]:
        raise LakebaseError(f"Your table access covers the database {lbsql.admin_config(inst)['database']} of this instance. Choose it, or ask an administrator for a "
                            f"credential on {database}.", status=403, code="database_not_permitted")
    with lbsql.connect(inst, database) as conn:
        found = {r["nspname"] for r in conn.execute("select nspname from pg_namespace where nspname = any(%s)", (schemas,)).fetchall()}
    missing = [s for s in schemas if s not in found]
    if missing:
        raise LakebaseError(f"The schema {missing[0]} does not exist in {database}.", status=404, code="schema_not_found")


def person_tables(conn: psycopg.Connection, database: str, schema: str, profile: str, owner_id: str, owner_name: str) -> tuple[list[str], list[str]]:
    """(tables to read, tables to write) the person may reach in `schema`, from the same decisions the SQL editor applies: the catalog grants (`rbac.decide_object`)
    and the data policies. A table with a row filter or column mask that applies to them is left out, because a native login would bypass the rewrite that enforces
    it. A person who no longer holds a permission to issue credentials gets nothing."""
    if not rbac.has_any(owner_id, *ISSUE_PERMISSIONS):
        return [], []
    rows = conn.execute("select c.relname, c.relkind from pg_class c join pg_namespace n on n.oid = c.relnamespace where n.nspname = %s and c.relkind in ('r','p','v','m','f') "
                        "order by 1", (schema,)).fetchall()
    restricted = rewrite.Index(identity_of({"id": owner_id, "username": owner_name}), policies.snapshot()).restricted()
    read: list[str] = []
    write: list[str] = []
    for r in rows:
        fqn = f"{database}.{schema}.{r['relname']}"
        if fqn.lower() in restricted or not rbac.decide_object(owner_id, "table", fqn, "CAN_READ").allowed:
            continue
        read.append(r["relname"])
        if profile == "read_write" and r["relkind"] in ("r", "p", "f") and rbac.decide_object(owner_id, "table", fqn, "CAN_EDIT").allowed:
            write.append(r["relname"])
    return read, write


def _grant_tables(conn: psycopg.Connection, privileges: str, schema: str, tables: list[str], group: str) -> None:
    for i in range(0, len(tables), GRANT_CHUNK):
        names = sql.SQL(", ").join(sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(t)) for t in tables[i:i + GRANT_CHUNK])
        conn.execute(sql.SQL("GRANT " + privileges + " ON TABLE {} TO {}").format(names, sql.Identifier(group)))  # noqa: S608 - fixed privilege lists


def _grant_sequences(conn: psycopg.Connection, privileges: str, schema: str, tables: list[str], group: str) -> None:
    """The sequences that belong to `tables` (serial and identity columns), so inserts into a table the person may write keep working."""
    if not tables:
        return
    names = [r["relname"] for r in conn.execute(
        "select s.relname from pg_class s join pg_depend d on d.classid = 'pg_class'::regclass and d.objid = s.oid and d.deptype in ('a','i') "
        "join pg_class t on t.oid = d.refobjid and d.refclassid = 'pg_class'::regclass join pg_namespace n on n.oid = t.relnamespace "
        "where s.relkind = 'S' and n.nspname = %s and t.relname = any(%s) order by 1", (schema, tables)).fetchall()]
    for i in range(0, len(names), GRANT_CHUNK):
        seqs = sql.SQL(", ").join(sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(t)) for t in names[i:i + GRANT_CHUNK])
        conn.execute(sql.SQL("GRANT " + privileges + " ON SEQUENCE {} TO {}").format(seqs, sql.Identifier(group)))  # noqa: S608


def _ensure_group(inst: instances.Instance, profile: str, database: str, schema: str, owner: sqlite3.Row, *, force: bool = True) -> str:
    """The group role of the credential for (profile, database, schema) with its GRANTs applied. For a person who administers Managed PostgreSQL that is every table that
    exists now and, through default privileges, the ones the platform role creates later. For anyone else it is the tables the person may reach right now
    (`person_tables`), applied by revoking everything first, so a grant that was taken away is taken away here too. Without `force` nothing is written while the
    tables of the person's group are the ones this process applied last (the maintenance pass uses that). Safe to repeat."""
    scope = scope_of(owner["owner_id"])
    group = group_role(profile, database, schema, scope)
    g, s, d = sql.Identifier(group), sql.Identifier(schema), sql.Identifier(database)
    grants = _GRANTS[profile]
    with lbsql.connect(inst) as conn:
        existed = conn.execute("select 1 from pg_roles where rolname=%s", (group,)).fetchone() is not None
        if not existed:
            try:
                conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS").format(g))
            except psycopg.errors.DuplicateObject:
                pass  # created by a concurrent call
        conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(d, g))
    if not force and existed and not scope:
        return group  # a whole-schema group follows default privileges and was granted when it was made
    with lbsql.connect(inst, database) as conn:
        if not scope:
            conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(s, g))
            conn.execute(sql.SQL("GRANT " + grants["tables"] + " ON ALL TABLES IN SCHEMA {} TO {}").format(s, g))  # noqa: S608 - fixed privilege lists
            conn.execute(sql.SQL("GRANT " + grants["sequences"] + " ON ALL SEQUENCES IN SCHEMA {} TO {}").format(s, g))  # noqa: S608
            conn.execute(sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA {} GRANT " + grants["tables"] + " ON TABLES TO {}").format(s, g))  # noqa: S608
            conn.execute(sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA {} GRANT " + grants["sequences"] + " ON SEQUENCES TO {}").format(s, g))  # noqa: S608
            return group
        read, write = person_tables(conn, database, schema, profile, owner["owner_id"], owner["owner_name"])  # type: ignore[index]
        applied = hashlib.sha256(json.dumps([read, write]).encode()).hexdigest()
        if not force and existed and _applied.get((inst.id, group)) == applied:
            return group
        with conn.transaction():
            conn.execute(sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA {} FROM {}").format(s, g))
            conn.execute(sql.SQL("REVOKE ALL ON ALL SEQUENCES IN SCHEMA {} FROM {}").format(s, g))
            conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(s, g))
            _grant_tables(conn, "SELECT", schema, read, group)
            _grant_tables(conn, "INSERT, UPDATE, DELETE", schema, write, group)
            _grant_sequences(conn, _GRANTS[profile]["sequences"], schema, write if profile == "read_write" else read, group)
        _applied[(inst.id, group)] = applied
    return group


def _expires_literal(expires_at: str | None) -> Any:
    return sql.Literal(expires_at or "infinity")  # VALID UNTIL takes a quoted timestamp; the stored value is ISO 8601 with its UTC offset


def _digest(verifier: str) -> str:
    return hashlib.sha256(verifier.encode()).hexdigest()


def _write_role(inst: instances.Instance, row: sqlite3.Row, verifier: str, groups: list[str] | None) -> None:
    """Create the login role or bring an existing one to the row's settings, in one transaction, then add the group memberships and take away the ones it should no
    longer have (a credential whose owner stopped administering Managed PostgreSQL moves from a whole-schema group to a group of the person's own grants). A digest of the
    verifier is kept so that `resync` can tell, after PostgreSQL went back in time, whether the role still holds the password that was issued."""
    role = sql.Identifier(row["role"])
    with lbsql.connect(inst) as conn:
        with conn.transaction():
            exists = conn.execute("select 1 from pg_roles where rolname=%s", (row["role"],)).fetchone() is not None
            verb = "ALTER" if exists else "CREATE"
            conn.execute(sql.SQL(verb + " ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT CONNECTION LIMIT {} PASSWORD {} VALID UNTIL {}")  # noqa: S608
                         .format(role, sql.Literal(row["connection_limit"]), sql.Literal(verifier), _expires_literal(row["expires_at"])).as_string(conn))
            _set_memberships(conn, row["role"], groups or [])
    with closing(_connect()) as c, c:
        c.execute("insert into lb_credential_verifiers (instance, name, digest) values (?,?,?) on conflict(instance, name) do update set digest=excluded.digest",
                  (inst.id, row["name"], _digest(verifier)))


def _set_memberships(conn: psycopg.Connection, role: str, groups: list[str]) -> None:
    """`role` is a member of exactly `groups` among the credential group roles (`lbg_...`)."""
    for group in groups:
        conn.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(group), sql.Identifier(role)))
    held = conn.execute("select g.rolname from pg_auth_members m join pg_roles g on g.oid = m.roleid join pg_roles u on u.oid = m.member "
                        "where u.rolname = %s and g.rolname like %s", (role, GROUP_PREFIX + "%")).fetchall()
    for h in held:
        if h["rolname"] not in groups:
            conn.execute(sql.SQL("REVOKE {} FROM {}").format(sql.Identifier(h["rolname"]), sql.Identifier(role)))


def terminate_sessions(inst: instances.Instance, role: str) -> int:
    """End every session of `role` (what a revoke, an expiry and a rotation do). Returns how many were signalled."""
    with lbsql.connect(inst) as conn:
        rows = conn.execute("select pg_terminate_backend(pid) as ok from pg_stat_activity where usename=%s and pid <> pg_backend_pid()", (role,)).fetchall()
    return len(rows)


def _drop_role(inst: instances.Instance, role: str) -> bool:
    """Lock the role, end its sessions and drop it; True when it is gone, False when it had to stay locked because it owns something."""
    r = sql.Identifier(role)
    with lbsql.connect(inst) as conn:
        if not conn.execute("select 1 from pg_roles where rolname=%s", (role,)).fetchone():
            return True
        conn.execute(sql.SQL("ALTER ROLE {} NOLOGIN CONNECTION LIMIT 0 PASSWORD NULL").format(r))
    terminate_sessions(inst, role)
    with lbsql.connect(inst) as conn:
        try:
            conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(r))
        except LakebaseError:
            return False
    return True


# ------------------------------------------------------------------------------------------------------------------------------ operations

def _clean_schemas(schemas: list[str]) -> list[str]:
    out: list[str] = []
    for s in schemas:
        text = s.strip()
        if not SCHEMA_NAME.match(text) or text.startswith("pg_") or text in SYSTEM_SCHEMAS or text in pg_sandbox.RESERVED_SCHEMAS:
            raise LakebaseError(f"'{text}' is not a schema a credential can be limited to.", code="invalid_schema")
        if text not in out:
            out.append(text)
    if not out or len(out) > MAX_SCHEMAS:
        raise LakebaseError(f"Choose between 1 and {MAX_SCHEMAS} schemas.", code="invalid_schema")
    return out


def clean_addresses(values: list[str]) -> list[str]:
    """The allow-list as networks, validated by the same parser the account and API tokens use."""
    try:
        return scopes.normalize_cidrs(values)
    except scopes.ScopeError as e:
        raise LakebaseError(str(e), code="invalid_address") from e


def _role_exists(inst: instances.Instance, role: str) -> bool:
    with lbsql.connect(inst) as conn:
        return conn.execute("select 1 from pg_roles where rolname=%s", (role,)).fetchone() is not None


def create(inst: instances.Instance, *, name: str, owner: dict[str, Any], kind: str, profile: str, database: str, schemas: list[str], allowed: list[str],
           lifetime_minutes: int | None, connection_limit: int, password: str | None) -> tuple[sqlite3.Row, str | None, bool]:
    """Issue a credential. Returns (row, secret, created): `secret` is the generated password shown once, None when the caller supplied one or when the name
    already belongs to this person's ready credential (then `created` is False and nothing changed)."""
    if not NAME.match(name):
        raise LakebaseError("The name uses 2 to 40 lower-case letters, digits and underscores and starts with a letter.", code="invalid_name")
    if kind == "token" and not (lifetime_minutes and TOKEN_MIN_MINUTES <= lifetime_minutes <= TOKEN_MAX_MINUTES):
        raise LakebaseError("A token lasts between 15 minutes and 30 days.", code="invalid_lifetime")
    if lifetime_minutes is not None and not 1 <= lifetime_minutes <= PASSWORD_MAX_MINUTES:
        raise LakebaseError("The lifetime is out of range.", code="invalid_lifetime")
    schemas = _clean_schemas(schemas)
    allowed = clean_addresses(allowed)
    if password is not None:
        check_password(password, owner["username"])
    role = role_of(name)
    now = store.now()
    with closing(_connect()) as c:
        c.execute("begin immediate")
        try:
            row = c.execute("select * from lb_credentials where instance=? and name=?", (inst.id, name)).fetchone()
            if row is not None and not row["revoked_at"]:
                if row["owner_id"] != owner["id"]:
                    raise Conflict(f"The name {name} is already used for another credential. Choose a different name.", code="name_taken")
                if row["ready"]:
                    c.execute("rollback")
                    return row, None, False
                resumed = True
            else:
                resumed = False
                if _role_exists(inst, role):
                    raise Conflict(f"A database role named {role} already exists and is not managed here. Choose a different name.", code="role_exists")
                if _active_count(inst, owner["id"]) >= MAX_ACTIVE_PER_USER:
                    raise Conflict(f"You already have {MAX_ACTIVE_PER_USER} active credentials on this instance. Revoke one first.", code="credential_limit")
            values = (inst.id, name, role, owner["id"], owner["username"], kind, profile, database, json.dumps(schemas), json.dumps(allowed), lifetime_minutes,
                      _expiry(lifetime_minutes), connection_limit, 0, now, None, None, None)
            c.execute("insert or replace into lb_credentials (instance,name,role,owner_id,owner_name,kind,profile,database,schemas,allowed_addresses,lifetime_minutes,"
                      "expires_at,connection_limit,ready,created_at,last_rotated,revoked_at,last_used_at) values (" + ",".join("?" * 18) + ")", values)
            c.execute("commit")
        except BaseException:
            if c.in_transaction:
                c.execute("rollback")
            raise
    secret = None if password is not None else generate_password()
    try:
        _check_scope(inst, database, schemas, owner["id"])
        issued = get(inst, name)
        groups = [_ensure_group(inst, profile, database, s, issued) for s in schemas]
        _write_role(inst, issued, scram_verifier(password or secret or ""), groups)
    except BaseException:
        if not resumed:
            with closing(_connect()) as c, c:
                c.execute("delete from lb_credentials where instance=? and name=? and ready=0", (inst.id, name))
        raise
    with closing(_connect()) as c, c:
        c.execute("update lb_credentials set ready=1 where instance=? and name=?", (inst.id, name))
    return get(inst, name), secret, True


def rotate(inst: instances.Instance, row: sqlite3.Row, *, password: str | None, lifetime_minutes: int | None, allowed: list[str] | None) -> tuple[sqlite3.Row, str | None]:
    """New password (and a new expiry counted from now when the credential has a lifetime; `lifetime_minutes` changes it). The old password stops working
    for new connections as soon as the pooler reloads and open sessions are ended. Returns the row and the generated password."""
    if row["revoked_at"]:
        raise Conflict("This credential was revoked. Create a new one.", code="credential_revoked")
    lifetime = lifetime_minutes if lifetime_minutes is not None else row["lifetime_minutes"]
    if row["kind"] == "token" and not (lifetime and TOKEN_MIN_MINUTES <= lifetime <= TOKEN_MAX_MINUTES):
        raise LakebaseError("A token lasts between 15 minutes and 30 days.", code="invalid_lifetime")
    if password is not None:
        check_password(password, row["owner_name"])
    secret = None if password is not None else generate_password()
    addresses = clean_addresses(allowed) if allowed is not None else json.loads(row["allowed_addresses"])
    with closing(_connect()) as c, c:
        c.execute("update lb_credentials set lifetime_minutes=?, expires_at=?, last_rotated=?, allowed_addresses=?, ready=1 where instance=? and name=?",
                  (lifetime, _expiry(lifetime), store.now(), json.dumps(addresses), inst.id, row["name"]))
    fresh = get(inst, row["name"])
    groups = [_ensure_group(inst, fresh["profile"], fresh["database"], s, fresh) for s in json.loads(fresh["schemas"])]  # re-applies the grants to tables created since
    _write_role(inst, fresh, scram_verifier(password or secret or ""), groups)
    terminate_sessions(inst, fresh["role"])
    return fresh, secret


def set_allowed(inst: instances.Instance, row: sqlite3.Row, allowed: list[str]) -> sqlite3.Row:
    if row["revoked_at"]:
        raise Conflict("This credential was revoked.", code="credential_revoked")
    addresses = clean_addresses(allowed)
    with closing(_connect()) as c, c:
        c.execute("update lb_credentials set allowed_addresses=? where instance=? and name=?", (json.dumps(addresses), inst.id, row["name"]))
    return get(inst, row["name"])


def revoke(inst: instances.Instance, row: sqlite3.Row) -> bool:
    """Drop the role and end its sessions. True when this call revoked it, False when it already was revoked. Repeating is harmless."""
    if row["revoked_at"]:
        return False
    _drop_role(inst, row["role"])
    with closing(_connect()) as c, c:
        c.execute("update lb_credentials set revoked_at=?, ready=0 where instance=? and name=? and revoked_at is null", (store.now(), inst.id, row["name"]))
        c.execute("delete from lb_credential_verifiers where instance=? and name=?", (inst.id, row["name"]))
    return True


def drop_all(inst: instances.Instance) -> None:
    """A clone is deleted with its cluster: forget its rows (the roles go with the cluster)."""
    with closing(_connect()) as c, c:
        c.execute("delete from lb_credentials where instance=?", (inst.id,))
        c.execute("delete from lb_credential_verifiers where instance=?", (inst.id,))


def _set_pending(inst: instances.Instance, name: str) -> None:
    with closing(_connect()) as c, c:
        c.execute("update lb_credentials set ready=0 where instance=? and name=? and revoked_at is null", (inst.id, name))
        c.execute("delete from lb_credential_verifiers where instance=? and name=?", (inst.id, name))


def _lock_role(inst: instances.Instance, role: str) -> None:
    """No login and no password for an existing role, sessions ended: what a credential nobody holds a working password for looks like."""
    with lbsql.connect(inst) as conn:
        conn.execute(sql.SQL("ALTER ROLE {} NOLOGIN PASSWORD NULL").format(sql.Identifier(role)))
    terminate_sessions(inst, role)


def expire_all(inst: instances.Instance) -> int:
    """Every issued login that is not revoked stops working now: its role is locked (no login, no password) and its sessions are ended, and the credential becomes
    `pending`, so its owner rotates it to get a new password. Used after secrets that may have been read were replaced. Safe to repeat. Returns how many credentials
    were locked in this call (a credential that is pending and already locked counts zero)."""
    with closing(_connect()) as c:
        rows = c.execute("select * from lb_credentials where instance=? and revoked_at is null", (inst.id,)).fetchall()
    locked = 0
    for r in rows:
        if _role_exists(inst, r["role"]):
            _lock_role(inst, r["role"])
        if r["ready"]:
            locked += 1
        _set_pending(inst, r["name"])
    return locked


def reconcile(inst: instances.Instance) -> int:
    """Keep each active credential of a person who does not administer Managed PostgreSQL within that person's current grants: tables they lost access to (a revoked
    grant, a new data policy, the end of their permission to issue credentials) are taken away, tables they gained are added, and a credential whose owner
    stopped administering Managed PostgreSQL leaves its whole-schema groups. The pooler's maintenance pass calls it; it writes only when something changed. Returns how many
    credentials were looked at."""
    with closing(_connect()) as c:
        rows = [r for r in c.execute("select * from lb_credentials where instance=?", (inst.id,)) if _state(r) == "active"]
    seen = 0
    for r in rows:
        try:
            groups = [_ensure_group(inst, r["profile"], r["database"], s, r, force=False) for s in json.loads(r["schemas"])]
            with lbsql.connect(inst) as conn:
                _set_memberships(conn, r["role"], groups)
            seen += 1
        except LakebaseError as e:
            log.warning("Managed PostgreSQL: the grants of credential %s on %s were not brought up to date: %s", r["name"], inst.id, e.message)
    return seen


def resync(inst: instances.Instance) -> dict[str, int]:
    """Make PostgreSQL agree with the credential rows after it went back in time (a restore in place brings the roles of the backup, not the current ones).
    A revoked credential whose role came back is dropped again. A credential whose role is gone, or whose password is not the one issued (it was rotated after
    the backup), becomes `pending` with its role locked: nobody holds a password that works, and `rotate` (or creating the name again) issues one. A pending
    credential's role is locked as well, because the backup may hold an older password for it. Every other credential gets its limits, expiry and group grants
    re-applied with the password PostgreSQL holds. Safe to repeat."""
    with closing(_connect()) as c:
        rows = c.execute("select * from lb_credentials where instance=?", (inst.id,)).fetchall()
        known = {r["name"]: r["digest"] for r in c.execute("select name, digest from lb_credential_verifiers where instance=?", (inst.id,))}
    out = {"dropped": 0, "pending": 0, "applied": 0}
    if not rows:
        return out
    with lbsql.connect(inst) as conn:
        held = {r["rolname"]: r["rolpassword"] for r in conn.execute("select rolname, rolpassword from pg_authid where rolname = any(%s)", ([r["role"] for r in rows],)).fetchall()}
    for r in rows:
        present = r["role"] in held
        if r["revoked_at"]:
            if present and _drop_role(inst, r["role"]):
                out["dropped"] += 1
            continue
        verifier = held.get(r["role"])
        if not r["ready"]:
            if present:
                _lock_role(inst, r["role"])
            continue
        if not verifier or (r["name"] in known and known[r["name"]] != _digest(verifier)):
            if present:
                _lock_role(inst, r["role"])
            _set_pending(inst, r["name"])
            out["pending"] += 1
            continue
        try:
            _write_role(inst, r, verifier, [_ensure_group(inst, r["profile"], r["database"], s, r) for s in json.loads(r["schemas"])])
            out["applied"] += 1
        except LakebaseError:  # the database or schema of the credential is gone from the restored data
            _lock_role(inst, r["role"])
            _set_pending(inst, r["name"])
            out["pending"] += 1
    return out


# ------------------------------------------------------------------------------------------------------------------------------ pooler feed

def active_entries(inst: instances.Instance) -> list[dict[str, Any]]:
    """Every credential the pooler may accept now: ready, not revoked, not expired, with the verifier PostgreSQL holds and a login that is still valid there."""
    with closing(_connect()) as c:
        rows = [r for r in c.execute("select * from lb_credentials where instance=?", (inst.id,)) if _state(r) == "active"]
    if not rows:
        return []
    with lbsql.connect(inst) as conn:
        auth = {r["rolname"]: r for r in conn.execute("select rolname, rolpassword, rolcanlogin, (rolvaliduntil is null or rolvaliduntil > now()) as valid from pg_authid "
                                                       "where rolname = any(%s)", ([r["role"] for r in rows],)).fetchall()}
    out: list[dict[str, Any]] = []
    for r in rows:
        a = auth.get(r["role"])
        if a and a["rolcanlogin"] and a["rolpassword"] and a["valid"]:
            out.append({"role": r["role"], "database": r["database"], "allowed": json.loads(r["allowed_addresses"]), "limit": r["connection_limit"], "verifier": a["rolpassword"]})
    return sorted(out, key=lambda e: e["role"])


def expired_roles(inst: instances.Instance) -> set[str]:
    """Roles of ready, not revoked credentials whose expiry has passed."""
    with closing(_connect()) as c:
        return {r["role"] for r in c.execute("select * from lb_credentials where instance=? and revoked_at is null and ready=1", (inst.id,)) if _state(r) == "expired"}


def end_expired_sessions(inst: instances.Instance) -> int:
    """Sessions of credentials whose time ran out (PostgreSQL refuses new logins by VALID UNTIL but does not end open ones). Returns how many were ended."""
    roles = expired_roles(inst)
    if not roles:
        return 0
    with lbsql.connect(inst) as conn:
        rows = conn.execute("select pg_terminate_backend(pid) as ok from pg_stat_activity where usename = any(%s) and pid <> pg_backend_pid()", (list(roles),)).fetchall()
    return len(rows)


def record_use(inst: instances.Instance, seen: dict[str, str]) -> None:
    """Remember the latest successful login per role (from the pooler log); never moves a timestamp back."""
    if not seen:
        return
    with closing(_connect()) as c, c:
        for role, at in seen.items():
            c.execute("update lb_credentials set last_used_at=? where instance=? and role=? and (last_used_at is null or last_used_at < ?)", (at, inst.id, role, at))


def owned_roles(inst: instances.Instance, owner_id: str) -> list[str]:
    """Roles of this person's credentials that are not revoked (what the activity list shows a person who is not an administrator)."""
    with closing(_connect()) as c:
        return [r["role"] for r in c.execute("select role from lb_credentials where instance=? and owner_id=? and revoked_at is null", (inst.id, owner_id))]


def role_names(inst: instances.Instance) -> set[str]:
    with closing(_connect()) as c:
        return {r["role"] for r in c.execute("select role from lb_credentials where instance=?", (inst.id,))}
