# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Workspace settings, identity (users, groups, service principals), roles, API tokens and audit log.

Workspace settings and the audit log persist in the environment's own settings.sqlite. Principals, groups, roles and tokens
persist in the same file in a plain run, and in the control plane's identity.sqlite (shared by all environments) when
LAKEHOUSE_IDENTITY_DB is set. Other slices MAY call:
    record_audit(actor, action, target_type=None, target_id=None, target_name=None, details=None, outcome="success")
    (permission checks live in app.auth.rbac: has_permission(principal_id, permission), effective_permissions(principal_id))
    authenticate_token(token, client_ip=..., env=...) -> principal dict (with a "token" entry) | None; raises TokenDenied for a token that
    exists but may not be used from here (address, environment, disabled legacy token)
    get_setting(key)
"""
import copy
import getpass
import hashlib
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import threading
import unicodedata
import uuid
from contextvars import ContextVar, Token
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from app.auth import permissions, rbac_schema
from app.auth import scopes as token_scopes
from app.paths import data_file, env_slug
from app.stores import renames

DB_PATH = data_file("settings.sqlite")
IDENTITY_PATH = Path(os.environ.get("LAKEHOUSE_IDENTITY_DB") or DB_PATH)
TOKEN_PREFIX = "lks_"


class StoreError(Exception):
    status = 400


class NotFound(StoreError):
    status = 404


class Conflict(StoreError):
    status = 409


class Invalid(StoreError):
    status = 400


class TokenDenied(StoreError):
    """A token that exists but may not be used from here (HTTP status and machine-readable code travel with it)."""

    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status, self.code = status, code


WAREHOUSE_SIZES: list[tuple[str, int]] = [  # (name, DBU per cluster)
    ("2X-Small", 4), ("X-Small", 6), ("Small", 12), ("Medium", 24), ("Large", 40),
    ("X-Large", 80), ("2X-Large", 144), ("3X-Large", 272), ("4X-Large", 528),
]

SETTING_DEFS: list[dict[str, Any]] = [
    {"key": "workspace_name", "label": "Workspace name", "type": "string", "default": "Lakehouse Studio", "max": 80,
     "help": "Display name of this workspace."},
    {"key": "warehouse_default_size", "label": "Default warehouse size", "type": "enum", "default": "Small",
     "options": [n for n, _ in WAREHOUSE_SIZES],
     "help": "Size preselected when creating a SQL warehouse."},
    {"key": "warehouse_default_auto_stop_minutes", "label": "Default warehouse auto stop (minutes)", "type": "int", "default": 10,
     "min": 0, "max": 10080, "help": "Idle minutes before a running warehouse stops. 0 disables auto stop."},
    {"key": "audit_retention_days", "label": "Audit log retention (days)", "type": "int", "default": 365,
     "min": 30, "max": 3650, "help": "Audit entries older than this are removed only when an admin purges the audit log. At least 30 days are always kept, so recent activity cannot be erased."},
    {"key": "docintel.allow_external_models", "label": "Document Intelligence: allow external models", "type": "bool", "default": False,
     "help": "When off, document text is only ever sent to models that run on this machine (for example Ollama on localhost). Turn it on to let Document Intelligence use cloud providers and remote servers of the AI gateway."},
    {"key": "docintel.max_file_mb", "label": "Document Intelligence: largest file (MB)", "type": "int", "default": 50, "min": 1, "max": 1024,
     "help": "Larger uploads are refused. A project can set its own limit up to 1024 MB."},
    {"key": "docintel.max_pages", "label": "Document Intelligence: most pages per document", "type": "int", "default": 300, "min": 1, "max": 5000,
     "help": "Documents with more pages are refused before parsing."},
    {"key": "docintel.parse_workers", "label": "Document Intelligence: parser processes", "type": "int", "default": 2, "min": 1, "max": 8,
     "help": "How many documents are parsed at the same time. Each process holds the layout and OCR models in memory (about 2 GB). Applies when the parser pool next starts."},
    {"key": "docintel.parse_timeout_seconds", "label": "Document Intelligence: parse time limit (seconds)", "type": "int", "default": 300, "min": 10, "max": 3600,
     "help": "A parse that takes longer is stopped."},
    {"key": "docintel.inline_max_pages", "label": "Document Intelligence: largest document processed inline", "type": "int", "default": 8, "min": 1, "max": 100,
     "help": "Documents up to this many pages are processed while the request waits; larger ones become a run to poll."},
    {"key": "docintel.retention_days", "label": "Document Intelligence: keep documents (days)", "type": "int", "default": 0, "min": 0, "max": 36500,
     "help": "Stored documents and their parsed text are purged after this many days. 0 keeps them until deleted. A project can set its own period."},
    {"key": "docintel.encrypt_at_rest", "label": "Document Intelligence: encrypt stored documents", "type": "bool", "default": False,
     "help": "Original files and parsed text are encrypted with this environment's key (data/docintel/secret.key). Applies to documents stored after the change."},
    {"key": "docintel.sql_concurrency", "label": "Document Intelligence: documents processed at once by a SQL call", "type": "int", "default": 8, "min": 1, "max": 64,
     "help": "How many documents one call of ai_extract, ai_classify or ai_parse_document works on at the same time, and how many model calls the text functions (ai_query, ai_gen, ai_summarize, ...) of one statement make at the same time. A call can ask for fewer in its options, never more."},
    {"key": "docintel.sql_row_timeout_seconds", "label": "Document Intelligence: time limit per document in SQL (seconds)", "type": "int", "default": 300, "min": 5, "max": 3600,
     "help": "A document that takes longer returns an error field with the code timeout; the rest of the query goes on. A call can ask for a shorter limit in its options."},
    {"key": "docintel.sql_max_calls", "label": "Document Intelligence: most calls per SQL statement", "type": "int", "default": 5000, "min": 0, "max": 1000000,
     "help": "A statement that would process more distinct documents or send more distinct prompts than this returns the error code statement_limit for the rest (the text functions fail the statement, or give the errorMessage of ai_query with failOnError => false), so a query over a large table cannot spend the daily token limit by accident. Identical rows count once. 0 means no limit."},
    {"key": "ai_protection.enabled", "label": "AI data protection: encrypt AI content", "type": "bool", "default": True,
     "help": "New Vyx chats, Playground conversations, agent runs and traces are encrypted at rest with this workspace's key. Turning it off stops sealing new content; content that is already sealed stays sealed and readable by its owner."},
    {"key": "ai_protection.seal_query_history", "label": "AI data protection: encrypt AI query history", "type": "bool", "default": False,
     "help": "Statements recorded from Vyx and export sources in the query history are encrypted too. Their text is then searchable by whole words only."},
    {"key": "ai_protection.auto_migrate", "label": "AI data protection: seal existing content at startup", "type": "bool", "default": True,
     "help": "When AI data protection is on and some stored AI content (chats, runs, traces) is still readable in clear, a background job seals it once at startup, in small batches, without downtime. Turn it off to start the migration yourself from the AI data protection page."},
    {"key": "notebooks.export_enabled", "label": "Notebook exporting", "type": "bool", "default": True,
     "help": "When off, nobody can export a notebook or download a folder of notebooks from this workspace, in any format. Opening and editing notebooks is not affected."},
    {"key": "results.download_enabled", "label": "Results download", "type": "bool", "default": True,
     "help": "When off, nobody can download query or notebook results as a file (CSV, TSV, Excel, JSON, Parquet, PDF). Results are still shown on screen."},
    {"key": "gateway.direct_access_enabled", "label": "Direct model access", "type": "bool", "default": True,
     "help": "When off, the AI Gateway refuses every call made with a virtual key, so people reach models only through the workspace itself (Playground, Vyx, agents, AI functions) and the endpoint permissions and quotas that apply there. Virtual keys cannot be created or rotated either."},
]
_DEFS = {d["key"]: d for d in SETTING_DEFS}

_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _uid() -> str:
    return uuid.uuid4().hex[:12]


SCHEMA = """
create table if not exists settings (key text primary key, value text not null);
create table if not exists principals (
  id text primary key, kind text not null, username text not null unique, display_name text not null default '',
  active integer not null default 1, created_at text not null);
create table if not exists groups (id text primary key, name text not null unique, description text not null default '', created_at text not null);
create table if not exists group_members (group_id text not null, principal_id text not null, member_kind text not null default 'principal',
  source text not null default 'manual', added_by text not null default '', added_at text not null default '', primary key (group_id, principal_id, source));
create index if not exists group_members_member on group_members (principal_id);
create table if not exists roles (id text primary key, name text not null unique, description text not null default '',
  permissions text not null, builtin integer not null default 0);
create table if not exists tokens (id text primary key, principal_id text not null, comment text not null default '',
  prefix text not null, hash text not null unique, created_at text not null, expires_at text, last_used_at text);
create table if not exists token_policy (key text primary key, value text not null);
create table if not exists oauth_secrets (id text primary key, principal_id text not null, client_id text not null, salt text not null, hash text not null,
  created_at text not null, created_by text not null default '', expires_at text not null, last_used_at text, last_used_ip text);
create index if not exists oauth_secrets_client on oauth_secrets (client_id);
create index if not exists oauth_secrets_principal on oauth_secrets (principal_id);
create table if not exists oauth_requests (id text primary key, client_id text not null, redirect_uri text not null, scopes text not null, state text not null,
  code_challenge text not null, csrf text not null, created_at text not null, expires_at text not null);
create index if not exists oauth_requests_expiry on oauth_requests (expires_at);
create table if not exists oauth_grants (id text primary key, principal_id text not null, client_id text not null, scopes text not null, created_at text not null,
  last_used_at text, last_used_ip text, user_agent text, refreshable integer not null default 0, ends_at text);
create index if not exists oauth_grants_principal on oauth_grants (principal_id);
create table if not exists oauth_codes (hash text primary key, principal_id text not null, client_id text not null, redirect_uri text not null, scopes text not null,
  code_challenge text not null, created_at text not null, expires_at text not null, used_at text, grant_id text);
create index if not exists oauth_codes_expiry on oauth_codes (expires_at);
create table if not exists oauth_refresh_tokens (hash text primary key, grant_id text not null, created_at text not null, expires_at text not null, used_at text);
create index if not exists oauth_refresh_grant on oauth_refresh_tokens (grant_id);
create table if not exists audit (id integer primary key autoincrement, ts text not null, actor text not null, actor_id text,
  action text not null, target_type text, target_id text, target_name text, details text, outcome text not null,
  trace_id text, prev_hash text, row_hash text);
create index if not exists audit_ts on audit (ts desc);
create index if not exists audit_actor on audit (actor);
create index if not exists audit_action on audit (action);
"""
_AUDIT_CHAIN_COLUMNS = ("trace_id", "prev_hash", "row_hash")  # added after the table first shipped: older files get them below
# Columns added to `tokens` for scopes. A row with scopes NULL is a legacy token (full access, created before scopes existed).
_TOKEN_COLUMNS = ("scopes", "preset", "ip_allowlist", "environments", "rate_class", "last_used_ip", "created_by", "renewed_at", "oauth_secret_id", "oauth_grant_id")


_ready_paths: set[Path] = set()
_TRIGGERED_TABLES = ("principals", "groups", "group_members", "group_owners", "roles", "role_assignments")


def _identity_triggers(c: sqlite3.Connection) -> None:
    """Any change to who exists, who is in which group and which roles exist or are assigned bumps `rbac_meta.gen`, so every process reloads its resolver snapshot."""
    c.execute("insert or ignore into rbac_meta (key,value) values ('gen','1')")
    for table in _TRIGGERED_TABLES:
        for event in ("insert", "update", "delete"):
            c.execute(f"create trigger if not exists rbac_gen_{table}_{event} after {event} on {table} begin "
                      "update rbac_meta set value=cast(value as integer)+1 where key='gen'; end")


class _Connection(sqlite3.Connection):
    """`with _idb() as c:` commits (or rolls back) and then CLOSES the connection, which sqlite3's own context manager does not. An unclosed connection is not freed when it goes
    out of scope (CPython's statement cache points back at it, so only the cyclic collector ever closes it): it keeps its descriptors, its shared lock on the database file and its
    view of the write-ahead log for an unpredictable time, and in a process whose neighbours share the file (the launcher, the proxy, every environment instance) that is how a
    process ends up reading a write-ahead log or wal-index another process has since deleted."""

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool | None:
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def _open(path: Path, *, identity: bool) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    existed = path.exists()
    c = sqlite3.connect(path, timeout=10, factory=_Connection)
    c.row_factory = sqlite3.Row
    try:
        if path not in _ready_paths:
            with _lock:
                if path not in _ready_paths:
                    c.execute("pragma journal_mode=wal")
                    c.executescript(SCHEMA)
                    have = {r["name"] for r in c.execute("pragma table_info(audit)")}
                    for col in _AUDIT_CHAIN_COLUMNS:
                        if col not in have:
                            rbac_schema.add_column(c, "audit", col, "text")
                    have_tokens = {r["name"] for r in c.execute("pragma table_info(tokens)")}
                    for col in _TOKEN_COLUMNS:
                        if col not in have_tokens:
                            rbac_schema.add_column(c, "tokens", col, "text")
                    c.execute("create index if not exists tokens_oauth_secret on tokens (oauth_secret_id)")
                    c.execute("create index if not exists tokens_oauth_grant on tokens (oauth_grant_id)")
                    if identity:
                        rbac_schema.ensure(c)
                        _identity_triggers(c)
                        _seed(c)
                    if path == DB_PATH and not c.execute("select 1 from settings where key='table_access_mode'").fetchone():
                        # A workspace that already existed keeps reading as before (open); a new one starts closed (grants).
                        c.execute("insert into settings (key,value) values ('table_access_mode', ?)", (json.dumps("open" if existed else "grants"),))
                    c.commit()
                    _ready_paths.add(path)
    except BaseException:
        c.close()
        raise
    return c


def _db() -> sqlite3.Connection:
    """Workspace settings and the audit log: always this environment's own file."""
    return _open(DB_PATH, identity=IDENTITY_PATH == DB_PATH)


def _idb() -> sqlite3.Connection:
    """Principals, groups, roles and tokens. Shared by every environment (the control plane's file) when the launcher sets
    LAKEHOUSE_IDENTITY_DB, otherwise the same file as `_db()`."""
    return _open(IDENTITY_PATH, identity=True)


def _seed(c: sqlite3.Connection) -> None:
    """A new identity database gets its first user, the workspace owner, holding the Owner role at account scope (the roles themselves are seeded by rbac_schema)."""
    if not c.execute("select 1 from principals where kind='user' limit 1").fetchone():
        owner_id = _uid()
        os_user = getpass.getuser()
        c.execute("insert into principals (id,kind,username,display_name,active,created_at) values (?,?,?,?,1,?)",
                  (owner_id, "user", f"{os_user}@localhost", os_user, _now()))
        rbac_schema.seed_owner(c, owner_id)



# ---------- workspace settings ----------

def _coerce(d: dict[str, Any], v: Any) -> Any:
    t = d["type"]
    if t == "bool":
        if not isinstance(v, bool):
            raise Invalid(f"{d['label']} must be true or false")
        return v
    if t == "int":
        if isinstance(v, bool) or not isinstance(v, int):
            raise Invalid(f"{d['label']} must be a whole number")
        if v < d.get("min", v) or v > d.get("max", v):
            raise Invalid(f"{d['label']} must be between {d['min']} and {d['max']}")
        return v
    if t == "enum":
        if v not in d["options"]:
            raise Invalid(f"{d['label']} must be one of {', '.join(d['options'])}")
        return v
    if not isinstance(v, str) or not v.strip():
        raise Invalid(f"{d['label']} cannot be empty")
    if len(v.strip()) > d.get("max", 200):
        raise Invalid(f"{d['label']} must be at most {d.get('max', 200)} characters")
    return v.strip()


def get_settings() -> dict[str, Any]:
    with _db() as c:
        stored = {r["key"]: json.loads(r["value"]) for r in c.execute("select key,value from settings")}
    return {d["key"]: stored.get(d["key"], d["default"]) for d in SETTING_DEFS}


def get_setting(key: str) -> Any:
    return get_settings()[key]


def update_settings(values: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Returns (new_settings, changes) where changes maps key to {"from","to"}."""
    for k in values:
        if k not in _DEFS:
            raise Invalid(f"unknown setting: {k}")
    clean = {k: _coerce(_DEFS[k], v) for k, v in values.items()}
    before = get_settings()
    changes = {k: {"from": before[k], "to": v} for k, v in clean.items() if before[k] != v}
    with _db() as c:
        for k in changes:
            c.execute("insert into settings (key,value) values (?,?) on conflict(key) do update set value=excluded.value",
                      (k, json.dumps(clean[k])))
    return get_settings(), changes


# ---------- roles (definitions and their management live in app/auth/rbac_admin.py; who holds them in app/auth/rbac.py) ----------

def _role(r: sqlite3.Row) -> dict[str, Any]:
    perms = json.loads(r["permissions"])
    return {"id": r["id"], "name": r["name"], "description": r["description"], "permissions": perms, "builtin": bool(r["builtin"]), "kind": r["kind"],
            "version": r["version"], "risk": permissions.risk_of(perms), "updated_at": r["updated_at"], "updated_by": r["updated_by"],
            "entitlements": permissions.entitlements_covered(perms)}  # the entitlements the role holds whole, so a role also shows as the entitlements it carries


def list_roles() -> list[dict[str, Any]]:
    """The roles people pick and assign. The hidden roles that carry explicit entitlement grants (kind `entitlement`) are not among them."""
    with _idb() as c:
        return [_role(r) for r in c.execute("select * from roles where kind<>? order by builtin desc, name", (permissions.ENTITLEMENT_ROLE_KIND,))]


def get_role(rid: str) -> dict[str, Any]:
    with _idb() as c:
        r = c.execute("select * from roles where id=?", (rid,)).fetchone()
    if not r:
        raise NotFound("role not found")
    return _role(r)


NAME_MAX = 254   # characters in a user, group or role name (an email address is at most 254)
TEXT_MAX = 500   # characters in a description or display name

# Characters that draw nothing or turn the text around them: control characters (tab, newline and carriage return stay for free text), the bidirectional
# overrides, embeddings and isolates (U+202A-202E, U+2066-2069), the zero-width space, the word joiner and the byte order mark. A name that holds one looks like
# another name, or reorders the sentence it is shown in ("Signed in as <name>. Not you?"). The zero-width joiner and non-joiner stay: emoji sequences and Persian need them.
_UNSEEN = frozenset("\u200b\u2060\ufeff" + "".join(map(chr, (*range(0x202A, 0x202F), *range(0x2066, 0x206A)))))


def unseen(ch: str) -> bool:
    return ch in _UNSEEN or (unicodedata.category(ch) == "Cc" and ch not in "\t\n\r")


def clean_name(name: Any, what: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise Invalid(f"{what} cannot be empty")
    if len(name.strip()) > NAME_MAX:
        raise Invalid(f"{what} must be at most {NAME_MAX} characters")
    if any(unseen(ch) for ch in name):
        raise Invalid(f"{what} cannot contain control or invisible characters")
    return name.strip()


def clean_text(text: str, what: str) -> str:
    """Free text such as a display name: the characters of `unseen` are dropped instead of refused, a pasted name should not fail for a character nobody can see."""
    text = "".join(ch for ch in text if not unseen(ch)).strip()
    if len(text) > TEXT_MAX:
        raise Invalid(f"{what} must be at most {TEXT_MAX} characters")
    return text


def _identity_changed() -> None:
    """Drop the resolver's snapshot after this process wrote identity data. It only looks at the database file again every few milliseconds, so without this the
    response and the audit diff that follow a write could still show the roles and groups from before it."""
    from app.auth import rbac  # local: the resolver reads this store
    rbac.invalidate()


# ---------- principals ----------

def _principal(c: sqlite3.Connection, r: sqlite3.Row) -> dict[str, Any]:
    """A person or service principal. `groups` are the groups they are a direct member of (with how: manual or sso); `roles` are every role that applies to them in the
    active workspace, group-inherited ones included. Access decisions use `rbac.group_ids`, which adds the groups those groups belong to."""
    from app.auth import rbac  # local: the resolver reads this store
    pid = r["id"]
    groups = [{"id": g["id"], "name": g["name"], "source": g["source"]} for g in c.execute(
        "select g.id, g.name, min(m.source) source from groups g join group_members m on m.group_id=g.id where m.principal_id=? group by g.id order by g.name", (pid,))]
    return {"id": pid, "kind": r["kind"], "username": r["username"], "display_name": r["display_name"], "external_id": r["external_id"],
            "active": bool(r["active"]), "created_at": r["created_at"], "groups": groups, "roles": rbac.roles_of(pid), "entitlements": rbac.entitlements_of(pid)}


def list_principals(kind: str, q: str | None = None) -> list[dict[str, Any]]:
    with _idb() as c:
        rows = c.execute("select * from principals where kind=? order by username", (kind,)).fetchall()
        out = [_principal(c, r) for r in rows]
    if q:
        ql = q.lower()
        out = [p for p in out if ql in p["username"].lower() or ql in p["display_name"].lower()]
    return out


def _clone_principal(p: dict[str, Any]) -> dict[str, Any]:
    return {**p, "groups": [dict(g) for g in p["groups"]], "roles": [dict(x) if isinstance(x, dict) else x for x in p["roles"]], "entitlements": copy.deepcopy(p["entitlements"])}


def get_principal(pid: str, kind: str | None = None) -> dict[str, Any]:
    """The principal, with groups, roles and entitlements. Every request asks for its caller twice (the control plane and the instance), so the answer is kept with the
    resolver's snapshot: it is dropped with it, when the identity database changes (here or in another process) or this process writes identity data."""
    from app.auth import rbac  # local: the resolver reads this store
    memo, key = rbac.snapshot().principal_memo, (pid, rbac.active_slug())  # the roles it lists are those of the workspace the check applies to
    found = memo.get(key)
    if found is None:
        with _idb() as c:
            r = c.execute("select * from principals where id=?", (pid,)).fetchone()
            if not r:
                raise NotFound("principal not found")
            found = memo[key] = _principal(c, r)
    if kind and found["kind"] != kind:
        raise NotFound("principal not found")
    return _clone_principal(found)


def principal_by_username(username: str) -> dict[str, Any] | None:
    """The active principal with this username (usernames are unique across kinds), or None."""
    with _idb() as c:
        r = c.execute("select * from principals where username=? and active=1", (username,)).fetchone()
        return _principal(c, r) if r else None


def user_by_username(username: str) -> dict[str, Any] | None:
    """The user (active or not) whose username equals `username` ignoring case, or None. One row is read, where `list_principals` builds every person."""
    with _idb() as c:
        r = c.execute("select * from principals where kind='user' and lower(username)=?", (username.strip().lower(),)).fetchone()
        return _principal(c, r) if r else None


def directory_lookup(kinds: tuple[str, ...], *, query: str | None = None, ids: list[str] | None = None, usernames: list[str] | None = None,
                     limit: int = 10) -> list[dict[str, str]]:
    """The picker view of the directory: ACTIVE users and service principals (`kind` user or service_principal) and groups (`kind` group), reduced to what a person needs
    to recognise someone they share with (id, display name, username for a person; id and name for a group). Never roles, groups, members, email beyond the username,
    activity or timestamps, and never more than `limit` rows. Give exactly one of `query` (a case-insensitive substring of the username, display name or group
    name; `%` and `_` are ordinary characters), `ids` (exact ids) or `usernames` (exact, case-insensitive, people only); unknown, inactive and wrong-kind entries
    are left out. Prefix matches come first."""
    needle = (query or "").strip().casefold()
    wanted_ids = set(ids) if ids is not None else None
    wanted_names = {u.casefold() for u in usernames} if usernames is not None else None

    def hit(ident: str, username: str | None, *texts: str) -> bool:
        if wanted_ids is not None:
            return ident in wanted_ids
        if wanted_names is not None:
            return username is not None and username.casefold() in wanted_names
        return bool(needle) and any(needle in t.casefold() for t in texts)

    found: list[tuple[int, str, dict[str, str]]] = []
    with _idb() as c:
        people = tuple(k for k in kinds if k in ("user", "service_principal"))
        if people:
            for r in c.execute(f"select id, kind, username, display_name from principals where active=1 and kind in ({','.join('?' * len(people))})", people):
                name = r["display_name"] or r["username"]
                if hit(r["id"], r["username"], r["username"], name):
                    prefix = r["username"].casefold().startswith(needle) or name.casefold().startswith(needle)
                    found.append((0 if prefix else 1, name.casefold(), {"kind": r["kind"], "id": r["id"], "name": name, "username": r["username"]}))
        if "group" in kinds:
            for r in c.execute("select id, name from groups"):
                if hit(r["id"], None, r["name"]):
                    found.append((0 if r["name"].casefold().startswith(needle) else 1, r["name"].casefold(), {"kind": "group", "id": r["id"], "name": r["name"]}))
    found.sort(key=lambda t: (t[0], t[1], t[2]["id"]))
    return [t[2] for t in found[:limit]]


def _set_principal_groups(c: sqlite3.Connection, pid: str, group_ids: list[str]) -> None:
    """Replace the person's manual group memberships (memberships a sign-in claim manages stay)."""
    for gid in group_ids:
        if not c.execute("select 1 from groups where id=?", (gid,)).fetchone():
            raise NotFound(f"group not found: {gid}")
    c.execute("delete from group_members where principal_id=? and source='manual'", (pid,))
    c.executemany("insert or ignore into group_members (group_id, principal_id, member_kind, source, added_by, added_at) values (?,?,'principal','manual','',?)",
                  [(g, pid, _now()) for g in set(group_ids)])


def _set_account_roles(c: sqlite3.Connection, scope_kind: str, holder: str, role_ids: list[str]) -> None:
    """Replace the roles a person or group holds at account scope (their roles in every workspace). Roles a sign-in claim manages and the owner's Owner role stay."""
    for rid in role_ids:
        if not c.execute("select 1 from roles where id=? and kind<>?", (rid, permissions.ENTITLEMENT_ROLE_KIND)).fetchone():
            raise NotFound(f"role not found: {rid}")
    keep = set(role_ids)
    for a in c.execute("select id, role_id from role_assignments where principal_id=? and scope_type='account' and effect='allow' and source in ('manual','migrated')", (holder,)).fetchall():
        if a["role_id"] not in keep:
            c.execute("delete from role_assignments where id=?", (a["id"],))
    for rid in keep:
        rbac_schema.assign_row(c, scope_kind, holder, rid, "account", permissions.ACCOUNT_SCOPE_ID)


def create_principal(kind: str, username: str, display_name: str, role_ids: list[str], group_ids: list[str]) -> dict[str, Any]:
    username = clean_name(username, "email" if kind == "user" else "name")
    if kind == "user" and ("@" not in username or username.startswith("@") or username.endswith("@")):
        raise Invalid("email must look like name@domain")
    display_name = clean_text(display_name, "display name")
    pid = _uid()
    with _idb() as c:
        c.execute("begin immediate")  # the duplicate check and the insert are one step: two creates of one name must not both pass the check
        if c.execute("select 1 from principals where lower(username)=lower(?)", (username,)).fetchone():
            raise Conflict(f"{username} already exists")
        c.execute("insert into principals (id,kind,username,display_name,active,created_at) values (?,?,?,?,1,?)",
                  (pid, kind, username, display_name, _now()))
        _set_account_roles(c, kind, pid, role_ids)
        _set_principal_groups(c, pid, group_ids)
    _identity_changed()
    return get_principal(pid)


def update_principal(pid: str, kind: str, display_name: str | None, active: bool | None,
                     role_ids: list[str] | None, group_ids: list[str] | None) -> dict[str, Any]:
    get_principal(pid, kind)
    if display_name is not None:
        display_name = clean_text(display_name, "display name")
    with _idb() as c:
        if display_name is not None:
            c.execute("update principals set display_name=? where id=?", (display_name, pid))
        if active is not None:
            c.execute("update principals set active=? where id=?", (int(active), pid))
            if not active:  # the one-hour access tokens an OAuth secret minted stop with the principal and do not come back when it is switched on again; a person's browser sign-ins (grants) end too
                c.execute("delete from tokens where principal_id=? and (oauth_secret_id is not null or oauth_grant_id is not null)", (pid,))
                _delete_oauth_grants(c, pid)
        if role_ids is not None:
            _set_account_roles(c, kind, pid, role_ids)
        if group_ids is not None:
            _set_principal_groups(c, pid, group_ids)
        _require_admin_remains(c)
    _identity_changed()
    return get_principal(pid)


_EMAIL = re.compile(r"^[^@\s,;<>\"']{1,64}@[a-z0-9.-]{1,190}\.[a-z]{2,24}$")
_RESERVED_SUFFIXES = (".localhost", ".local", ".invalid")  # never a real mailbox; `name@localhost` is the shape of the placeholder a new install seeds


def is_placeholder(username: str) -> bool:
    """The account a new install seeds from the operating system user (`lakehouse@localhost`). It stands in for the owner until first-run setup names them."""
    return username.strip().lower().rpartition("@")[2] == "localhost"


def normalize_email(raw: Any) -> str:
    """A person's sign-in email: trimmed, lower case, one real-looking address. `name@localhost` and the other reserved names are refused, so the seeded
    placeholder can never be entered (or kept) as an identity."""
    email = raw.strip().lower() if isinstance(raw, str) else ""
    if not email:
        raise Invalid("email cannot be empty")
    if len(email) > NAME_MAX or not _EMAIL.match(email) or any(unseen(ch) for ch in email):
        raise Invalid("email must look like name@example.com (letters, numbers and symbols a mailbox allows, no spaces)")
    if is_placeholder(email) or email.rpartition("@")[2].endswith(_RESERVED_SUFFIXES):
        raise Invalid("use a real email address; localhost, .local and .invalid names are reserved")
    return email


def username_in_use(username: str, except_id: str | None = None) -> bool:
    """Does another principal (a person or a service principal) already have this name? Names are unique ignoring case."""
    with _idb() as c:
        return c.execute("select 1 from principals where lower(username)=lower(?) and id is not ?", (username, except_id)).fetchone() is not None


def rename_principal(pid: str, username: str, display_name: str | None = None) -> str:
    """Give a person a new username (and optionally display name) in one transaction: the principal row, and every place in the identity database that
    recorded the old name (`created_by` of role assignments, tokens and approvals, ...). Ids do not change, so role assignments, group membership, sessions,
    passwords and second factors stay with the person. Returns the old username. The environments' own stores follow through `renames.propagate`."""
    with _idb() as c:
        row = c.execute("select username from principals where id=?", (pid,)).fetchone()
        if not row:
            raise NotFound("principal not found")
        old = row["username"]
        if c.execute("select 1 from principals where lower(username)=lower(?) and id<>?", (username, pid)).fetchone():
            raise Conflict(f"{username} already exists")
        if display_name is not None:
            c.execute("update principals set display_name=? where id=?", (clean_text(display_name, "display name"), pid))
        c.execute("update principals set username=? where id=?", (username, pid))
        renames.rewrite_names(c, old, username)
    _identity_changed()
    return old


def _delete_oauth_grants(c: sqlite3.Connection, pid: str) -> None:
    """A person's browser sign-ins of the OAuth authorization code flow (`stores/oauth_u2m.py`): the grants with their refresh tokens and unused codes. Their access tokens are
    deleted by the caller together with the rest of the principal's tokens."""
    c.execute("delete from oauth_refresh_tokens where grant_id in (select id from oauth_grants where principal_id=?)", (pid,))
    c.execute("delete from oauth_codes where principal_id=?", (pid,))
    c.execute("delete from oauth_grants where principal_id=?", (pid,))


def delete_principal(pid: str, kind: str) -> dict[str, Any]:
    p = get_principal(pid, kind)
    with _idb() as c:
        c.execute("delete from role_assignments where principal_id=?", (pid,))
        c.execute("delete from group_members where principal_id=?", (pid,))
        c.execute("delete from group_owners where principal_id=?", (pid,))
        c.execute("delete from tokens where principal_id=?", (pid,))
        c.execute("delete from oauth_secrets where principal_id=?", (pid,))
        _delete_oauth_grants(c, pid)
        c.execute("delete from principals where id=?", (pid,))
        _require_admin_remains(c)
    _identity_changed()
    return p


def owner() -> dict[str, Any]:
    """The break-glass owner, also the principal used for unauthenticated requests: the recorded owner, else the oldest active user holding admin.manage."""
    from app.auth import rbac
    oid = rbac.owner_id()
    if oid is None:
        raise Invalid("no active administrator exists")
    return get_principal(oid)


def _require_admin_remains(c: sqlite3.Connection) -> None:
    """Call inside the changing transaction, after the change: refuses (and the transaction rolls back) when no active user would hold admin.manage through
    an assignment that does not expire. Evaluated by the resolver on the uncommitted state."""
    from app.auth import rbac
    if not rbac.standing_admin_exists(c):
        raise Invalid("at least one active principal must keep the admin.manage permission")


# ---------- groups ----------

def _group(c: sqlite3.Connection, g: sqlite3.Row) -> dict[str, Any]:
    """A group with SCIM-like attributes: `id`, `external_id`, `name` (displayName), `members` (people and service principals, each with how they joined), `child_groups`
    (groups nested in it), `parents` (groups it is nested in), `owners` (may change membership only) and `roles` (held at account scope, by everyone in it)."""
    gid = g["id"]
    members = [{"id": m["id"], "kind": m["kind"], "username": m["username"], "display_name": m["display_name"], "source": m["source"]} for m in c.execute(
        "select p.id,p.kind,p.username,p.display_name,m.source from principals p join group_members m on m.principal_id=p.id "
        "where m.group_id=? order by p.username", (gid,))]
    children = [{"id": m["id"], "name": m["name"], "source": m["source"]} for m in c.execute(
        "select x.id,x.name,m.source from groups x join group_members m on m.principal_id=x.id where m.group_id=? order by x.name", (gid,))]
    parents = [{"id": m["id"], "name": m["name"]} for m in c.execute(
        "select x.id,x.name from groups x join group_members m on m.group_id=x.id where m.principal_id=? order by x.name", (gid,))]
    owners = [{"id": m["id"], "username": m["username"], "display_name": m["display_name"]} for m in c.execute(
        "select p.id,p.username,p.display_name from principals p join group_owners o on o.principal_id=p.id where o.group_id=? order by p.username", (gid,))]
    roles = [{"id": r["id"], "name": r["name"]} for r in c.execute(
        "select r.id,r.name from roles r join role_assignments a on a.role_id=r.id where a.principal_id=? and a.scope_type='account' and a.effect='allow' and r.kind<>? order by r.name",
        (gid, permissions.ENTITLEMENT_ROLE_KIND))]
    from app.auth import rbac  # local: the resolver reads this store
    return {"id": gid, "name": g["name"], "description": g["description"], "created_at": g["created_at"], "external_id": g["external_id"], "source": g["source"],
            "updated_at": g["updated_at"], "members": members, "child_groups": children, "parents": parents, "owners": owners, "roles": roles, "entitlements": rbac.entitlements_of(gid)}


def list_groups(q: str | None = None) -> list[dict[str, Any]]:
    with _idb() as c:
        out = [_group(c, g) for g in c.execute("select * from groups order by name")]
    if q:
        out = [g for g in out if q.lower() in g["name"].lower()]
    return out


def get_group(gid: str) -> dict[str, Any]:
    with _idb() as c:
        g = c.execute("select * from groups where id=?", (gid,)).fetchone()
        if not g:
            raise NotFound("group not found")
        return _group(c, g)


def _set_group_members(c: sqlite3.Connection, gid: str, member_ids: list[str]) -> None:
    """Replace the group's manual person members (members a sign-in claim manages stay). Nested groups are changed with `set_group_children`."""
    for m in member_ids:
        if not c.execute("select 1 from principals where id=?", (m,)).fetchone():
            raise NotFound(f"principal not found: {m}")
    c.execute("delete from group_members where group_id=? and source='manual' and member_kind='principal' and principal_id in (select id from principals)", (gid,))
    c.executemany("insert or ignore into group_members (group_id, principal_id, member_kind, source, added_by, added_at) values (?,?,'principal','manual','',?)",
                  [(gid, m, _now()) for m in set(member_ids)])


def set_group_children(c: sqlite3.Connection, gid: str, child_ids: list[str]) -> None:
    """Replace the groups nested in `gid` (manual ones). A group cannot contain itself or one of its own ancestors: that would make a cycle."""
    for ch in child_ids:
        if not c.execute("select 1 from groups where id=?", (ch,)).fetchone():
            raise NotFound(f"group not found: {ch}")
        if ch == gid or _reaches(c, gid, ch):
            raise Invalid("a group cannot be nested inside itself or inside one of its own members")
    c.execute("delete from group_members where group_id=? and source='manual' and principal_id in (select id from groups)", (gid,))
    c.executemany("insert or ignore into group_members (group_id, principal_id, member_kind, source, added_by, added_at) values (?,?,'group','manual','',?)",
                  [(gid, ch, _now()) for ch in set(child_ids)])


def _reaches(c: sqlite3.Connection, start: str, target: str) -> bool:
    """True when `target` is `start` or an ancestor of `start` (start is nested, at any depth, inside target)."""
    seen, todo = set(), [start]
    while todo:
        cur = todo.pop()
        if cur == target:
            return True
        if cur in seen:
            continue
        seen.add(cur)
        todo.extend(r[0] for r in c.execute("select group_id from group_members where principal_id=?", (cur,)))
    return False


def create_group(name: str, description: str, member_ids: list[str], role_ids: list[str], *, external_id: str | None = None, source: str = "manual") -> dict[str, Any]:
    name = clean_name(name, "group name")
    description = clean_text(description, "group description")
    gid = _uid()
    with _idb() as c:
        c.execute("begin immediate")  # see create_principal
        if c.execute("select 1 from groups where lower(name)=lower(?)", (name,)).fetchone():
            raise Conflict(f"group {name} already exists")
        c.execute("insert into groups (id,name,description,created_at,external_id,source,updated_at) values (?,?,?,?,?,?,?)", (gid, name, description, _now(), external_id, source, _now()))
        _set_group_members(c, gid, member_ids)
        _set_account_roles(c, "group", gid, role_ids)
    _identity_changed()
    return get_group(gid)


def update_group(gid: str, name: str | None, description: str | None, member_ids: list[str] | None, role_ids: list[str] | None,
                 external_id: str | None = None) -> dict[str, Any]:
    g = get_group(gid)
    if description is not None:
        description = clean_text(description, "group description")
    with _idb() as c:
        if name is not None:
            name = clean_name(name, "group name")
            if c.execute("select 1 from groups where lower(name)=lower(?) and id<>?", (name, gid)).fetchone():
                raise Conflict(f"group {name} already exists")
        c.execute("update groups set name=?, description=?, external_id=?, updated_at=? where id=?",
                  (g["name"] if name is None else name, g["description"] if description is None else description,
                   g["external_id"] if external_id is None else (clean_text(external_id, "external id") or None), _now(), gid))
        if member_ids is not None:
            _set_group_members(c, gid, member_ids)
        if role_ids is not None:
            _set_account_roles(c, "group", gid, role_ids)
        _require_admin_remains(c)
    _identity_changed()
    return get_group(gid)


def delete_group(gid: str) -> dict[str, Any]:
    g = get_group(gid)
    with _idb() as c:
        c.execute("delete from group_members where group_id=? or principal_id=?", (gid, gid))
        c.execute("delete from group_owners where group_id=?", (gid,))
        c.execute("delete from role_assignments where principal_id=?", (gid,))
        c.execute("delete from groups where id=?", (gid,))
        _require_admin_remains(c)
    _identity_changed()
    return g


# ---------- permissions: app/auth/rbac.py is the only place that decides; tokens only need what their owner or creator holds ----------

def _held(pid: str) -> set[str]:
    """The permissions the principal's roles grant in the active workspace, ignoring the running request's token (scopes are checked against this)."""
    from app.auth import rbac  # local: the resolver reads this store
    return set(rbac.own_permissions(pid))



# ---------- tokens ----------

TOKEN_POLICY_DEFAULTS: dict[str, Any] = {"enabled": True, "max_lifetime_days": 90, "allow_no_expiry": False, "allow_admin_scopes": False, "disable_legacy": False}
DEFAULT_LIFETIME_DAYS = 90
MAX_TOKENS_PER_PRINCIPAL = 600  # Databricks: "a user can create up to 600 PATs per workspace" (QUOTA_EXCEEDED beyond that)


def token_policy() -> dict[str, Any]:
    """The workspace's token rules. Kept with the tokens (shared by every environment under the launcher), so the proxy and every instance agree."""
    with _idb() as c:
        stored = {r["key"]: json.loads(r["value"]) for r in c.execute("select key,value from token_policy")}
    out = {k: stored.get(k, d) for k, d in TOKEN_POLICY_DEFAULTS.items()}
    return {**out, "default_lifetime_days": min(DEFAULT_LIFETIME_DAYS, out["max_lifetime_days"])}


def update_token_policy(values: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Returns (new policy, changes) where changes maps key to {"from","to"}."""
    for k, v in values.items():
        if k not in TOKEN_POLICY_DEFAULTS:
            raise Invalid(f"unknown token policy setting: {k}")
        if k == "max_lifetime_days":
            if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 3650:
                raise Invalid("Maximum token lifetime must be a whole number of days between 1 and 3650")
        elif not isinstance(v, bool):
            raise Invalid(f"{k} must be true or false")
    before = token_policy()
    changes = {k: {"from": before[k], "to": v} for k, v in values.items() if before[k] != v}
    with _idb() as c:
        for k in changes:
            c.execute("insert into token_policy (key,value) values (?,?) on conflict(key) do update set value=excluded.value", (k, json.dumps(values[k])))
    return token_policy(), changes


def import_legacy_token_settings(values: dict[str, Any]) -> bool:
    """One-time carry-over of the old workspace settings `tokens_enabled` and `token_max_lifetime_days` (0 meant tokens may never expire).
    Does nothing when the token policy has been written already. True when it wrote something."""
    with _idb() as c:
        if c.execute("select 1 from token_policy limit 1").fetchone():
            return False
        policy: dict[str, Any] = {}
        if "tokens_enabled" in values:
            policy["enabled"] = bool(values["tokens_enabled"])
        if "token_max_lifetime_days" in values:
            days = int(values["token_max_lifetime_days"])
            policy["max_lifetime_days"], policy["allow_no_expiry"] = (365, True) if days == 0 else (min(days, 3650), False)
        for k, v in policy.items():
            c.execute("insert into token_policy (key,value) values (?,?)", (k, json.dumps(v)))
        return bool(policy)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _list(raw: str | None) -> list[str]:
    return json.loads(raw) if raw else []


def _ordered(ids: set[str] | frozenset[str]) -> list[str]:
    return [s.id for s in token_scopes.SCOPES if s.id in ids]


def _token_info(r: sqlite3.Row) -> dict[str, Any]:
    """What a request made with this token carries: the scopes as chosen and expanded, and its limits."""
    legacy = r["scopes"] is None
    chosen = [] if legacy else json.loads(r["scopes"])
    full = legacy or token_scopes.ALL in chosen
    return {"id": r["id"], "scopes": chosen, "effective_scopes": [token_scopes.ALL] if full else _ordered(token_scopes.expand(chosen)), "legacy": legacy,
            "all_permissions": full, "preset": r["preset"], "expires_at": r["expires_at"], "environments": _list(r["environments"]),
            "ip_allowlist": _list(r["ip_allowlist"]), "rate_class": r["rate_class"] or "standard"}


def _token(c: sqlite3.Connection, r: sqlite3.Row) -> dict[str, Any]:
    owner_row = c.execute("select username from principals where id=?", (r["principal_id"],)).fetchone()
    expired = bool(r["expires_at"]) and r["expires_at"] < _now()
    info = _token_info(r)
    return {"id": r["id"], "principal_id": r["principal_id"], "owner": owner_row["username"] if owner_row else "",
            "comment": r["comment"], "prefix": r["prefix"], "created_at": r["created_at"], "created_by": r["created_by"],
            "expires_at": r["expires_at"], "last_used_at": r["last_used_at"], "last_used_ip": r["last_used_ip"], "expired": expired,
            "scopes": info["scopes"], "effective_scopes": info["effective_scopes"], "preset": info["preset"], "legacy": info["legacy"],
            "all_permissions": info["all_permissions"], "risk": token_scopes.risk_of(set(info["effective_scopes"]) - {token_scopes.ALL}, info["all_permissions"]),
            "ip_allowlist": info["ip_allowlist"], "environments": info["environments"], "rate_class": info["rate_class"]}


IDLE_REVOKE_DAYS = 90  # Databricks: "automatically revokes personal access tokens that haven't been used in 90 or more days"


TOUCH_EVERY_SECONDS = 60


def _touch_cutoff() -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=TOUCH_EVERY_SECONDS)).isoformat(timespec="seconds")


def _idle_cutoff() -> str:
    return (datetime.now(timezone.utc) - timedelta(days=IDLE_REVOKE_DAYS)).isoformat(timespec="seconds")


def _is_idle(r: sqlite3.Row) -> bool:
    """True when the token was neither used, rotated nor created within the idle window (a rotation starts the window again, it is the same record)."""
    return max(r["last_used_at"] or "", r["renewed_at"] or "", r["created_at"]) < _idle_cutoff()


def revoke_idle_tokens() -> int:
    """Delete every token that has been idle for 90 days and audit each as `token.revoke` by `system`. Returns how many. Runs when tokens are listed and when an idle one is presented."""
    with _idb() as c:
        rows = c.execute("select t.id, t.prefix, coalesce(p.username, '') as owner from tokens t left join principals p on p.id = t.principal_id "
                         "where t.oauth_secret_id is null and t.oauth_grant_id is null and max(coalesce(t.last_used_at, ''), coalesce(t.renewed_at, ''), t.created_at) < ?", (_idle_cutoff(),)).fetchall()
        for r in rows:
            c.execute("delete from tokens where id=?", (r["id"],))
    for r in rows:
        record_audit("system", "token.revoke", "token", r["id"], r["prefix"], {"owner": r["owner"], "reason": f"not used for {IDLE_REVOKE_DAYS} days"})
    return len(rows)


def list_tokens(principal_id: str | None = None) -> list[dict[str, Any]]:
    revoke_idle_tokens()
    with _idb() as c:
        if principal_id:
            rows = c.execute("select * from tokens where principal_id=? and oauth_secret_id is null and oauth_grant_id is null order by created_at desc, id desc", (principal_id,)).fetchall()
        else:
            rows = c.execute("select * from tokens where oauth_secret_id is null and oauth_grant_id is null order by created_at desc, id desc").fetchall()
        return [_token(c, r) for r in rows]


def get_token(tid: str) -> dict[str, Any]:
    with _idb() as c:
        r = c.execute("select * from tokens where id=? and oauth_secret_id is null and oauth_grant_id is null", (tid,)).fetchone()
        if not r:
            raise NotFound("token not found")
        return _token(c, r)


def _expiry(policy: dict[str, Any], lifetime_days: int | None, no_expiry: bool) -> str | None:
    cap = policy["max_lifetime_days"]
    if no_expiry:
        if lifetime_days is not None:
            raise Invalid("Choose either a lifetime or no expiry, not both")
        if not policy["allow_no_expiry"]:
            raise Invalid(f"Tokens that never expire are turned off by an administrator. Choose a lifetime of up to {cap} days.")
        return None
    if lifetime_days is None:
        raise Invalid(f"Choose when the token expires: a lifetime in days (1 to {cap})" + (" or no expiry." if policy["allow_no_expiry"] else "."))
    if lifetime_days < 1:
        raise Invalid("lifetime must be at least 1 day")
    if lifetime_days > cap:
        raise Invalid(f"lifetime cannot exceed {cap} days")
    return _remaining_days(lifetime_days)


def _remaining_days(days: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="seconds")


def _environments(values: list[str]) -> list[str]:
    from app.stores import environments as control  # local: the control store is only needed when a token names environments
    out = list(dict.fromkeys(v.strip() for v in values if v.strip()))
    for slug in out:
        if control.find_env(slug) is None:
            raise Invalid(f"Unknown environment: {slug}")
    return out


def _cidrs(values: list[str]) -> list[str]:
    try:
        return token_scopes.normalize_cidrs(values)
    except token_scopes.ScopeError as e:
        raise Invalid(str(e)) from e


def _rate_class(value: str) -> str:
    if value not in token_scopes.RATE_BY_ID:
        raise Invalid(f"Unknown rate limit class: {value}. Choose one of {', '.join(token_scopes.RATE_BY_ID)}.")
    return value


def _scope_problems(chosen: list[str], creator_perms: set[str], admin_ok: bool) -> dict[str, str]:
    """Scope id -> why the creator may not put it on a token."""
    out: dict[str, str] = {}
    for sid in chosen:
        s = token_scopes.BY_ID[sid]
        missing = [p for p in s.requires if p not in creator_perms]
        if missing:
            out[sid] = f"Your account lacks {', '.join(missing)}"
        elif s.restricted and not admin_ok:
            out[sid] = "Administrator scopes need an administrator owner, the policy switch and the administrator tick"
    return out


def _choose_scopes(*, scopes: list[str] | None, preset: str | None, all_permissions: bool) -> tuple[list[str], str]:
    """(stored scope list, preset id) from what the caller asked for. `*` alone is an all-permissions token."""
    chosen_preset = None
    if preset is not None:
        chosen_preset = token_scopes.PRESET_BY_ID.get(preset)
        if chosen_preset is None:
            raise Invalid(f"Unknown preset: {preset}. Choose one of {', '.join(token_scopes.PRESET_BY_ID)}.")
    try:
        if all_permissions or (chosen_preset and chosen_preset.all_permissions):
            return [token_scopes.ALL], "all"
        if scopes:
            ids = token_scopes.validate(scopes)
            same = chosen_preset is not None and chosen_preset.scopes and set(chosen_preset.scopes) == set(ids)
            return ids, chosen_preset.id if same and chosen_preset else "custom"
    except token_scopes.ScopeError as e:
        raise Invalid(str(e)) from e
    if chosen_preset and chosen_preset.scopes:
        return list(chosen_preset.scopes), chosen_preset.id
    raise Invalid("Choose a preset, at least one scope, or all permissions. A token with no scopes can do nothing.")


def _grant_checked(owner_id: str, creator_id: str, policy: dict[str, Any], *, scopes: list[str] | None, preset: str | None, all_permissions: bool,
                   allow_admin: bool) -> tuple[list[str], str]:
    """The stored scopes and preset for a new token or a rotation, after checking them against the creator's own permissions and the policy."""
    chosen, preset_id = _choose_scopes(scopes=scopes, preset=preset, all_permissions=all_permissions)
    owner_admin = "admin.manage" in _held(owner_id)
    admin_ok = policy["allow_admin_scopes"] and owner_admin and allow_admin
    if chosen == [token_scopes.ALL]:
        if owner_admin and not admin_ok:
            raise Invalid("A token with all permissions includes administrator access, which needs the policy switch 'allow administrator scopes' and the administrator tick. "
                          "Choose a narrower preset instead.")
        return chosen, preset_id
    problems = _scope_problems(chosen, _held(creator_id), admin_ok)
    if problems:
        sid, why = next(iter(problems.items()))
        raise Invalid(f"You cannot grant {sid}: {why}.")
    return chosen, preset_id


def _new_secret() -> tuple[str, str]:
    plain = TOKEN_PREFIX + secrets.token_urlsafe(32)
    return plain, plain[:len(TOKEN_PREFIX) + 4]


def create_token(principal_id: str, *, creator: dict[str, Any], comment: str = "", lifetime_days: int | None = None, no_expiry: bool = False,
                 preset: str | None = None, scopes: list[str] | None = None, all_permissions: bool = False, allow_admin: bool = False,
                 ip_allowlist: list[str] | None = None, environments: list[str] | None = None, rate_class: str = "standard") -> tuple[dict[str, Any], str]:
    """A new token for `principal_id`, made by `creator` (who can grant only scopes their own permissions cover). Returns (view, secret)."""
    policy = token_policy()
    if not policy["enabled"]:
        raise Invalid("API tokens are disabled in the token policy")
    p = get_principal(principal_id)
    if not p["active"]:
        raise Invalid("cannot create a token for an inactive principal")
    expires = _expiry(policy, lifetime_days, no_expiry)
    chosen, preset_id = _grant_checked(principal_id, creator["id"], policy, scopes=scopes, preset=preset, all_permissions=all_permissions, allow_admin=allow_admin)
    ips, envs, rate = _cidrs(ip_allowlist or []), _environments(environments or []), _rate_class(rate_class)
    plain, prefix = _new_secret()
    tid = _uid()
    with _idb() as c:
        if c.execute("select count(*) from tokens where principal_id=? and oauth_secret_id is null and oauth_grant_id is null", (principal_id,)).fetchone()[0] >= MAX_TOKENS_PER_PRINCIPAL:
            raise Invalid(f"Token quota exceeded: {p['username']} already holds {MAX_TOKENS_PER_PRINCIPAL} tokens. Revoke some first.")
        c.execute("insert into tokens (id,principal_id,comment,prefix,hash,created_at,expires_at,scopes,preset,ip_allowlist,environments,rate_class,created_by) "
                  "values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (tid, principal_id, clean_text(comment, "token name"), prefix, _hash(plain), _now(), expires, json.dumps(chosen), preset_id, json.dumps(ips), json.dumps(envs), rate,
                   creator["username"]))
    return get_token(tid), plain


def preview_token(principal_id: str, creator: dict[str, Any], *, scopes: list[str], all_permissions: bool, allow_admin: bool) -> dict[str, Any]:
    """What a token with these scopes could do for `principal_id`: the owner's permissions intersected with the scopes' grants, and which scopes the creator may not give."""
    policy = token_policy()
    get_principal(principal_id)
    owner_perms = _held(principal_id)
    admin_ok = policy["allow_admin_scopes"] and "admin.manage" in owner_perms and allow_admin
    if all_permissions:
        problems = {} if admin_ok or "admin.manage" not in owner_perms else {token_scopes.ALL: "Administrator access needs the policy switch and the administrator tick"}
        return {"effective_scopes": [token_scopes.ALL], "permissions": sorted(owner_perms - {"tokens.create"}), "not_grantable": [{"scope": s, "reason": w} for s, w in problems.items()],
                "risk": "admin", "warnings": token_scopes.preview_warnings(frozenset(), True)}
    try:
        ids = token_scopes.validate(scopes)
    except token_scopes.ScopeError as e:
        raise Invalid(str(e)) from e
    problems = _scope_problems(ids, _held(creator["id"]), admin_ok)
    effective = token_scopes.expand([i for i in ids if i not in problems])
    return {"effective_scopes": _ordered(effective), "permissions": sorted(owner_perms & token_scopes.permission_cap(effective)),
            "not_grantable": [{"scope": s, "reason": w} for s, w in problems.items()], "risk": token_scopes.risk_of(effective),
            "warnings": token_scopes.preview_warnings(effective, False)}


def _row(tid: str) -> sqlite3.Row:
    with _idb() as c:
        r = c.execute("select * from tokens where id=? and oauth_secret_id is null and oauth_grant_id is null", (tid,)).fetchone()
    if not r:
        raise NotFound("token not found")
    return r


def update_token(tid: str, *, editor: dict[str, Any], comment: str | None = None, scopes: list[str] | None = None, ip_allowlist: list[str] | None = None,
                 environments: list[str] | None = None, rate_class: str | None = None, lifetime_days: int | None = None) -> dict[str, Any]:
    """Narrow a token: fewer scopes, a tighter address list, fewer environments, a lower rate class, an earlier expiry. Anything wider is refused."""
    r = _row(tid)
    policy = token_policy()
    current = None if r["scopes"] is None else json.loads(r["scopes"])
    full = current is None or token_scopes.ALL in current
    sets: dict[str, Any] = {}
    if comment is not None:
        sets["comment"] = clean_text(comment, "token name")
    if scopes is not None:
        if not scopes:
            raise Invalid("Keep at least one scope, or revoke the token")
        if token_scopes.ALL in scopes:
            raise Invalid("Editing can only narrow a token. Rotate it to choose all permissions.")
        chosen, _ = _choose_scopes(scopes=scopes, preset=None, all_permissions=False)
        if not full:
            extra = sorted(token_scopes.expand(chosen) - token_scopes.expand(current or []))
            if extra:
                raise Invalid(f"Editing can only narrow a token. It does not have: {', '.join(extra)}")
        else:  # a legacy or all-permissions token picks its first scope list: apply the creation rules to it
            owner_admin = "admin.manage" in _held(r["principal_id"])
            problems = _scope_problems(chosen, _held(editor["id"]), policy["allow_admin_scopes"] and owner_admin)
            if problems:
                sid, why = next(iter(problems.items()))
                raise Invalid(f"You cannot grant {sid}: {why}.")
        sets["scopes"] = json.dumps(chosen)
        sets["preset"] = next((p.id for p in token_scopes.PRESETS if p.scopes and set(p.scopes) == set(chosen)), "custom")
    if ip_allowlist is not None:
        ips = _cidrs(ip_allowlist)
        if not token_scopes.cidrs_narrower(ips, _list(r["ip_allowlist"])):
            raise Invalid("The address list can only be narrowed: every entry must lie inside the current list")
        sets["ip_allowlist"] = json.dumps(ips)
    if environments is not None:
        envs, now_in = _environments(environments), _list(r["environments"])
        if now_in and (not envs or not set(envs) <= set(now_in)):
            raise Invalid("The environment list can only be narrowed: choose some of the environments it already has")
        sets["environments"] = json.dumps(envs)
    if rate_class is not None:
        if token_scopes.RATE_BY_ID[_rate_class(rate_class)].multiplier > token_scopes.RATE_BY_ID[r["rate_class"] or "standard"].multiplier:
            raise Invalid("The rate limit class can only be made stricter")
        sets["rate_class"] = rate_class
    if lifetime_days is not None:
        if lifetime_days < 1 or lifetime_days > policy["max_lifetime_days"]:
            raise Invalid(f"lifetime must be between 1 and {policy['max_lifetime_days']} days")
        expires = _remaining_days(lifetime_days)
        if r["expires_at"] and expires > r["expires_at"]:
            raise Invalid("A token's expiry can only be brought forward. Rotate it to get a new lifetime.")
        sets["expires_at"] = expires
    if sets:
        with _idb() as c:
            c.execute(f"update tokens set {', '.join(f'{k}=?' for k in sets)} where id=?", (*sets.values(), tid))
    return get_token(tid)


def _carry_over_checked(owner_id: str, policy: dict[str, Any], chosen: list[str], allow_admin: bool) -> None:
    """A rotation that keeps the scopes keeps administrator access only while the policy still allows it and the administrator tick is given again."""
    admin_ok = policy["allow_admin_scopes"] and "admin.manage" in _held(owner_id) and allow_admin
    if admin_ok:
        return
    if chosen == [token_scopes.ALL]:
        if "admin.manage" in _held(owner_id):
            raise Invalid("This token has all permissions, which includes administrator access. The policy switch 'allow administrator scopes' is off or the administrator tick is missing. "
                          "Choose a narrower preset for the replacement.")
    elif any(token_scopes.BY_ID[s].restricted for s in chosen if s in token_scopes.BY_ID):
        raise Invalid("This token holds administrator scopes, which need the policy switch 'allow administrator scopes' and the administrator tick. Choose narrower scopes for the replacement.")


def rotate_token(tid: str, *, editor: dict[str, Any], comment: str | None = None, lifetime_days: int | None = None, preset: str | None = None,
                 scopes: list[str] | None = None, all_permissions: bool = False, allow_admin: bool = False, ip_allowlist: list[str] | None = None,
                 environments: list[str] | None = None, rate_class: str | None = None) -> tuple[dict[str, Any], str]:
    """A new secret for the same token record; the old one stops working at once. A legacy token must pick scopes (that ends its legacy status).
    Limits and scopes carry over unless given. Returns (view, secret)."""
    r = _row(tid)
    policy = token_policy()
    if not policy["enabled"]:
        raise Invalid("API tokens are disabled in the token policy")
    if not get_principal(r["principal_id"])["active"]:
        raise Invalid("cannot rotate a token of an inactive principal")
    if scopes or preset or all_permissions:
        chosen, preset_id = _grant_checked(r["principal_id"], editor["id"], policy, scopes=scopes, preset=preset, all_permissions=all_permissions, allow_admin=allow_admin)
    elif r["scopes"] is None:
        raise Invalid("This token has full access from before scopes existed. Choose a preset or scopes for its replacement.")
    else:
        chosen, preset_id = json.loads(r["scopes"]), r["preset"]
        _carry_over_checked(r["principal_id"], policy, chosen, allow_admin)
    if lifetime_days is not None:
        expires = _expiry(policy, lifetime_days, False)
    elif r["expires_at"]:
        span = datetime.fromisoformat(r["expires_at"]) - datetime.fromisoformat(r["created_at"])
        expires = _expiry(policy, max(1, min(span.days, policy["max_lifetime_days"])), False)
    elif policy["allow_no_expiry"]:
        expires = None
    else:
        raise Invalid(f"Choose when the replacement expires: a lifetime in days (1 to {policy['max_lifetime_days']}).")
    ips = _cidrs(ip_allowlist) if ip_allowlist is not None else _list(r["ip_allowlist"])
    envs = _environments(environments) if environments is not None else _list(r["environments"])
    rate = _rate_class(rate_class) if rate_class is not None else (r["rate_class"] or "standard")
    plain, prefix = _new_secret()
    with _idb() as c:
        c.execute("update tokens set hash=?, prefix=?, expires_at=?, scopes=?, preset=?, ip_allowlist=?, environments=?, rate_class=?, comment=?, "
                  "last_used_at=null, last_used_ip=null, renewed_at=? where id=?",
                  (_hash(plain), prefix, expires, json.dumps(chosen), preset_id, json.dumps(ips), json.dumps(envs), rate, clean_text(comment, "token name") if comment is not None else r["comment"],
                   _now(), tid))
    return get_token(tid), plain


def revoke_token(tid: str) -> dict[str, Any]:
    t = get_token(tid)
    with _idb() as c:
        c.execute("delete from tokens where id=?", (tid,))
    return t


def _use_token(c: sqlite3.Connection, r: sqlite3.Row, client_ip: str | None, env: str | None, touch: bool, check_ip: bool = True) -> dict[str, Any] | None:
    """The principal a token row stands for, with its scopes attached, after the checks a token carries: policy, expiry, legacy switch, environment, address."""
    policy = token_policy()
    if not policy["enabled"] or (r["expires_at"] and r["expires_at"] < _now()) or _is_idle(r):
        return None
    p = c.execute("select * from principals where id=? and active=1", (r["principal_id"],)).fetchone()
    if not p:
        return None
    if r["scopes"] is None and policy["disable_legacy"]:
        raise TokenDenied(401, "token_legacy_disabled", "This API token was created before scopes existed and an administrator has turned such tokens off. Create a scoped token.")
    envs, here = _list(r["environments"]), env or env_slug()
    if envs and here not in envs:
        raise TokenDenied(403, "token_environment_not_allowed", f"This API token is not valid in the {here or 'default'} environment.")
    ips = _list(r["ip_allowlist"])
    if check_ip and ips and not token_scopes.ip_allowed(ips, client_ip):
        raise TokenDenied(403, "token_ip_not_allowed", "This API token cannot be used from your IP address.")
    if r["scopes"] is not None and token_scopes.ALL in json.loads(r["scopes"]) and not policy["allow_admin_scopes"] and "admin.manage" in _held(r["principal_id"]):
        # The creation rule of `_grant_checked`, applied again at every use: an all-permissions token made by someone who was not an administrator then (or made while the
        # policy allowed it) does not turn into administrator access because its owner was promoted, or the switch was turned off, since.
        raise TokenDenied(403, "token_admin_not_allowed", "This API token holds every permission of an administrator, and the token policy does not allow administrator access for tokens "
                                                           "('allow administrator scopes' is off). Create a token with a narrower preset.")
    if touch and (r["last_used_ip"] != client_ip or (r["last_used_at"] or "") < _touch_cutoff()):
        # A write for every request made with a token took the identity database's single writer lock each time and, since the resolver reloads the whole snapshot of people and
        # roles whenever that file changes, made every request after it reload it. "Last used" is shown to the minute and judged in days: once a minute is as good.
        c.execute("update tokens set last_used_at=?, last_used_ip=? where id=?", (_now(), client_ip, r["id"]))
    out = _principal(c, p)
    out["token"] = _token_info(r)
    return out


def authenticate_token(token: str, *, client_ip: str | None = None, env: str | None = None) -> dict[str, Any] | None:
    """The principal for a bearer token (with a `token` entry holding its scopes), or None when it is unknown, expired, revoked or its owner is inactive.
    Raises TokenDenied when it is valid but not from here. `env` defaults to the environment this process serves."""
    if not token.startswith(TOKEN_PREFIX):
        return None
    with _idb() as c:
        r = c.execute("select * from tokens where hash=?", (_hash(token),)).fetchone()
        if r and not _is_idle(r):
            return _use_token(c, r, client_ip, env, True)
    if r:  # presented after 90 idle days: revoke it (and any other idle token) for good
        revoke_idle_tokens()
    return None


def principal_for_token(tid: str, *, client_ip: str | None, env: str | None = None, check_ip: bool = True) -> dict[str, Any] | None:
    """The same principal by token id, for an instance that trusts the proxy's signed claim: the token must still exist (a revoke or rotation applies at once)
    and its limits are checked again (`check_ip` False for a kernel, which calls from the server itself). Does not count as a use."""
    with _idb() as c:
        r = c.execute("select * from tokens where id=?", (tid,)).fetchone()
        return _use_token(c, r, client_ip, env, False, check_ip) if r else None


# ---------- audit ----------

AuditListener = Callable[[dict[str, Any]], None]
_audit_listeners: list[AuditListener] = []
_origin: ContextVar[dict[str, str] | None] = ContextVar("audit_origin", default=None)
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def bind_origin(ip: str | None, user_agent: str | None) -> Token:
    """Record `source_ip` and `user_agent` (control characters removed, at most 200 characters) in every audit row written while the returned token is bound.
    Nothing is recorded unless `ip` is an IP address (a test client or an in-process call has none). The caller resets the token with `unbind_origin`."""
    try:
        address = str(ipaddress.ip_address((ip or "").strip()))
    except ValueError:
        return _origin.set(None)
    origin = {k: _CONTROL.sub("", v)[:200] for k, v in (("source_ip", address), ("user_agent", user_agent)) if v}
    return _origin.set(origin)


def unbind_origin(token: Token) -> None:
    _origin.reset(token)


def add_audit_listener(fn: AuditListener) -> None:
    """Register `fn(row)` to be called after every audit row is stored (outbound webhooks, forwarding). Listeners must not raise; one that does is ignored."""
    if fn not in _audit_listeners:
        _audit_listeners.append(fn)


def audit_hash(prev: str, ts: str, actor: str, actor_id: str | None, action: str, target_type: str | None, target_id: str | None,
               target_name: str | None, details: str | None, outcome: str, trace_id: str | None) -> str:
    """SHA-256 over the previous row's hash and this row's fields (the tamper-evident chain, see app/ops/README.md)."""
    body = json.dumps([prev, ts, actor, actor_id, action, target_type, target_id, target_name, details, outcome, trace_id], separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(body.encode()).hexdigest()


def record_audit(actor: str, action: str, target_type: str | None = None, target_id: str | None = None,
                 target_name: str | None = None, details: dict[str, Any] | None = None, outcome: str = "success",
                 actor_id: str | None = None) -> None:
    from app.ops import tracing  # local: the ops package reads settings too
    from app.secrets_manager.redaction import PROCESS  # local: the secrets manager imports this module

    trace_id = tracing.current_trace_id()
    origin = _origin.get()
    if origin:  # Databricks audit rows carry sourceIPAddress and userAgent; here they sit in the details of every row written while a request is served
        details = {**origin, **{k: v for k, v in (details or {}).items() if k not in origin}}  # the caller's own keys never replace the recorded address
    details = PROCESS.mask_obj(details)  # a statement or message that carries a secret a run resolved never reaches the audit table in clear
    ts, packed = _now(), (json.dumps(details, default=str) if details else None)
    with _db() as c:
        c.execute("begin immediate")  # the chain links to the newest row, so two writers must not both read the same tail
        tail = c.execute("select row_hash from audit order by id desc limit 1").fetchone()
        prev = (tail["row_hash"] if tail else None) or ""
        digest = audit_hash(prev, ts, actor, actor_id, action, target_type, target_id, target_name, packed, outcome, trace_id)
        cur = c.execute("insert into audit (ts,actor,actor_id,action,target_type,target_id,target_name,details,outcome,trace_id,prev_hash,row_hash) values (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (ts, actor, actor_id, action, target_type, target_id, target_name, packed, outcome, trace_id, prev, digest))
        row_id = cur.lastrowid
    row = {"id": row_id, "ts": ts, "actor": actor, "actor_id": actor_id, "action": action, "target_type": target_type, "target_id": target_id,
           "target_name": target_name, "details": details, "outcome": outcome, "trace_id": trace_id, "prev_hash": prev, "row_hash": digest}
    for fn in list(_audit_listeners):
        try:
            fn(row)
        except Exception:  # noqa: BLE001 - a listener must never break the action that was audited
            pass


MIN_AUDIT_RETENTION_DAYS = 30  # recent activity can never be purged, whoever asks and whatever the retention setting says


def audit_cutoff(days: int) -> str:
    """The UTC time before which audit rows may be purged for a retention of `days`: never later than MIN_AUDIT_RETENTION_DAYS ago."""
    return (datetime.now(timezone.utc) - timedelta(days=max(int(days), MIN_AUDIT_RETENTION_DAYS))).isoformat(timespec="seconds")


def purge_audit(before_iso: str, by: dict[str, Any]) -> int:
    """The only way audit rows are deleted: an explicit, admin-only retention purge, recorded as an audit entry after the delete. Rows newer than
    MIN_AUDIT_RETENTION_DAYS are never removed (`before_iso` is clamped). Only a prefix of the table goes (every row before the first one that is not older
    than the cutoff), so the hash chain stays linked even if a clock once ran backwards."""
    before_iso = min(before_iso, audit_cutoff(MIN_AUDIT_RETENTION_DAYS))
    with _db() as c:
        c.execute("begin immediate")
        first_kept = c.execute("select min(id) from audit where ts >= ?", (before_iso,)).fetchone()[0]
        where, args = ("id < ?", (first_kept,)) if first_kept is not None else ("1 = 1", ())
        last = c.execute(f"select row_hash from audit where {where} order by id desc limit 1", args).fetchone()
        deleted = c.execute(f"delete from audit where {where}", args).rowcount
    # last_hash anchors the chain: the oldest remaining row links to it (verification accepts a start that matches the newest purge record)
    record_audit(by["username"], "audit.purge", "audit", details={"deleted": deleted, "before": before_iso, "last_hash": last["row_hash"] if last else None}, actor_id=by["id"])
    return deleted


def _like(text: str) -> str:
    """`text` as a LIKE pattern body that matches itself: a typed % or _ is a character to find, not a wildcard (use with `escape '\\'`)."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _audit_instant(value: str, *, end: bool) -> str:
    """An ISO date or time in any offset as the UTC text the `ts` column holds, so SQL compares moments and not spellings. A bare date means the
    start of that day, or, for an upper bound (`end`), its last second."""
    dt = datetime.fromisoformat(value.strip())
    if end and "T" not in value and " " not in value.strip():
        dt = dt.replace(hour=23, minute=59, second=59)
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")


def query_audit(actor: str | None, action: str | None, q: str | None, limit: int, offset: int, after: tuple[str, list[Any]] | None = None) -> dict[str, Any]:
    """`after` is a keyset resume clause from `pagination.sql_after(["id"], pager)`: rows strictly older than the last one of the previous page, applied to the
    page query only (`total` still counts every row the filters match, as before)."""
    where, args = [], []
    if actor:
        where.append("actor = ?")
        args.append(actor)
    if action:
        where.append("action like ? escape '\\'")
        args.append(_like(action) + "%")
    if q:
        where.append("(actor like ? escape '\\' or action like ? escape '\\' or coalesce(target_name,'') like ? escape '\\' or coalesce(details,'') like ? escape '\\')")
        args += [f"%{_like(q)}%"] * 4
    clause = f"where {' and '.join(where)}" if where else ""
    resume = after if after and after[0] else None
    page_clause = f"where {' and '.join([*where, resume[0]])}" if resume else clause
    with _db() as c:
        total = c.execute(f"select count(*) n from audit {clause}", args).fetchone()["n"]
        rows = c.execute(f"select * from audit {page_clause} order by id desc limit ? offset ?", [*args, *(resume[1] if resume else []), limit, offset]).fetchall()
        actors = [r["actor"] for r in c.execute("select distinct actor from audit order by actor")]
    items = [{"id": r["id"], "ts": r["ts"], "actor": r["actor"], "action": r["action"], "target_type": r["target_type"],
              "target_id": r["target_id"], "target_name": r["target_name"],
              "details": json.loads(r["details"]) if r["details"] else None, "outcome": r["outcome"], "trace_id": r["trace_id"]} for r in rows]
    return {"items": items, "total": total, "actors": actors}


def audit_rows(*, trace_ids: list[str] | None = None, actor_id: str | None = None, since: str | None = None, until: str | None = None, limit: int = 50,
               older: tuple[str, int | None] | None = None) -> list[dict[str, Any]]:
    """Newest audit rows for the diagnostics views, without their chain hashes: those that carry one of `trace_ids`, or those of one actor (`actor_id`), optionally
    within an ISO time range. `older` = (`ts` text, id bound) resumes a page: rows before that second, and in that second those with an id below the bound (no bound:
    none of that second). Read-only; the chain is never touched."""
    where, args = [], []
    if trace_ids:
        where.append(f"trace_id in ({','.join('?' * len(trace_ids))})")
        args += trace_ids
    if actor_id:
        where.append("actor_id = ?")
        args.append(actor_id)
    for clause, value in (("ts >= ?", since and _audit_instant(since, end=False)), ("ts <= ?", until and _audit_instant(until, end=True))):
        if value:
            where.append(clause)
            args.append(value)
    if older:
        stamp, bound = older
        where.append("(ts < ? or (ts = ? and id < ?))" if bound is not None else "ts < ?")
        args += [stamp, stamp, bound] if bound is not None else [stamp]
    if not where:
        return []
    with _db() as c:
        rows = c.execute(f"select id,ts,actor,actor_id,action,target_type,target_id,target_name,outcome,trace_id from audit where {' and '.join(where)} order by id desc limit ?",
                         [*args, limit]).fetchall()
    return [dict(r) for r in rows]


def iter_audit(*, actor: str | None = None, action: str | None = None, q: str | None = None, outcome: str | None = None, since: str | None = None,
               until: str | None = None, after_id: int = 0, batch: int = 2000) -> Iterator[sqlite3.Row]:
    """Audit rows oldest first, filtered like `query_audit` plus outcome and a time range (ISO strings, inclusive), read in key-ordered batches so a
    large table never sits in memory. Used by verification, export and forwarding."""
    where, args = ["id > ?"], []
    for clause, value in (("actor = ?", actor), ("outcome = ?", outcome), ("ts >= ?", since and _audit_instant(since, end=False)), ("ts <= ?", until and _audit_instant(until, end=True))):
        if value:
            where.append(clause)
            args.append(value)
    if action:
        where.append("action like ? escape '\\'")
        args.append(_like(action) + "%")
    if q:
        where.append("(actor like ? escape '\\' or action like ? escape '\\' or coalesce(target_name,'') like ? escape '\\' or coalesce(details,'') like ? escape '\\')")
        args += [f"%{_like(q)}%"] * 4
    sql = f"select * from audit where {' and '.join(where)} order by id limit ?"
    last = after_id
    while True:
        with _db() as c:
            rows = c.execute(sql, [last, *args, batch]).fetchall()
        if not rows:
            return
        yield from rows
        last = rows[-1]["id"]


def audit_window(since: str | None, until: str | None, limit: int) -> list[sqlite3.Row] | None:
    """The audit rows `system.access.audit` shows, newest first: those inside the retention window (the `audit_retention_days` setting, never fewer than
    MIN_AUDIT_RETENTION_DAYS) and, when given, inside `since` and `until` (ISO strings, both inclusive). None when more than `limit` rows match, so a caller never
    gets a silently cut table. One query, so the answer is one snapshot. Read-only: the chain is never touched."""
    floor = audit_cutoff(get_setting("audit_retention_days"))
    start = max(floor, _audit_instant(since, end=False)) if since else floor
    where, args = ["ts >= ?"], [start]
    if until:
        where.append("ts <= ?")
        args.append(_audit_instant(until, end=True))
    with _db() as c:
        rows = c.execute(f"select id,ts,actor,actor_id,action,target_type,target_id,target_name,details,outcome,trace_id,row_hash from audit where {' and '.join(where)} "
                         "order by id desc limit ?", [*args, limit + 1]).fetchall()
    return None if len(rows) > limit else rows
