# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Account-level store (SQLite, `control/account.sqlite` under app.paths.control_dir(), mode 600).

The account is the layer above the workspaces (environments): who administers the account, which users are assigned to which
workspace, whether a workspace is suspended or restricted to assigned users, the account's own audit trail and the account-wide
security policies (session length, second factor). The IP access lists have their own file (`app/stores/ip_access.py`). Every environment's API process and the proxy read this file;
the proxy (control plane) is the only writer. Metastores have their own file (`app/stores/metastores.py`).
"""
import json
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping
from urllib.parse import urlparse

from app import dbsig
from app.paths import control_dir
from app.stores.settings import unseen


class StoreError(Exception):
    status = 400


class NotFound(StoreError):
    status = 404


class Conflict(StoreError):
    status = 409


class Invalid(StoreError):
    status = 422


DEFAULT_ACCOUNT_NAME = "Lakehouse Studio account"

SETTING_DEFAULTS: dict[str, Any] = {
    "account_name": DEFAULT_ACCOUNT_NAME,
    "session_idle_hours": 12,
    "session_absolute_days": 7,
    "mfa_required": False,
    # Sign-in page branding (shown to people who are not signed in yet)
    "brand_product_name": "",
    "brand_accent": "",
    "brand_welcome": "",
    "brand_terms_url": "",
    "brand_privacy_url": "",
    "brand_support_contact": "",
    # Password policy
    "password_min_length": 12,
    "password_require_complexity": False,
    "password_history": 3,
    "password_breach_check": False,
    # Sign-in methods, trusted devices and invitations
    "password_login": True,
    "passkey_login": True,
    "trusted_device_days": 30,
    "invite_expiry_days": 7,
    # Public request-access form (the Forewarden site): closed until an administrator opens it. "" for the default role means the built-in Viewer role (its id is per installation).
    "access_requests_enabled": False,
    "access_requests_default_role": "",
    "access_requests_allowed_domains": [],
    "access_requests_daily_cap": 100,
    "access_requests_retention_days": 180,
}

_BOOL_SETTINGS = ("mfa_required", "password_require_complexity", "password_breach_check", "password_login", "passkey_login", "access_requests_enabled")
_INT_SETTINGS: dict[str, tuple[int, int, str]] = {
    "password_min_length": (8, 64, "the minimum password length must be a whole number between 8 and 64"),
    "password_history": (0, 24, "the number of remembered passwords must be a whole number between 0 and 24"),
    "trusted_device_days": (0, 90, "trusted device days must be a whole number between 0 (off) and 90"),
    "invite_expiry_days": (1, 30, "invitations must last a whole number of days between 1 and 30"),
    "access_requests_daily_cap": (1, 10000, "the daily limit of access requests must be a whole number between 1 and 10000"),
    "access_requests_retention_days": (7, 3650, "access requests are kept a whole number of days between 7 and 3650"),
}
_TEXT_SETTINGS: dict[str, tuple[int, str]] = {
    "brand_product_name": (40, "product name"), "brand_welcome": (240, "welcome message"), "brand_support_contact": (200, "support contact"),
}
_URL_SETTINGS = ("brand_terms_url", "brand_privacy_url")
_ACCENT = re.compile(r"^#[0-9a-fA-F]{6}$")
MAX_ALLOWED_DOMAINS = 50
_DOMAIN = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")

_SCHEMA = """
create table if not exists account_settings (key text primary key, value text not null);
create table if not exists workspace_state (
  slug text primary key, label text not null default '', region text not null default 'local', owner text not null default '',
  suspended integer not null default 0, suspended_at text, restrict_access integer not null default 0);
create table if not exists workspace_members (slug text not null, principal_id text not null, assigned_at text not null, assigned_by text not null,
  primary key (slug, principal_id));
create table if not exists account_audit (id integer primary key autoincrement, ts text not null, actor text not null, action text not null,
  target_type text, target text, details text, outcome text not null default 'success');
create index if not exists account_audit_ts on account_audit (ts desc);
"""

_lock = threading.Lock()
_ready: set[Path] = set()


def _path() -> Path:
    return control_dir() / "account.sqlite"


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    global _states
    path = _path()
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        if path not in _ready:
            with _lock:
                if path not in _ready:
                    conn.execute("pragma journal_mode=wal")
                    conn.executescript(_SCHEMA)
                    path.chmod(0o600)
                    _ready.add(path)
        before = conn.total_changes
        yield conn
        conn.commit()
        if conn.total_changes != before:
            _states = None  # this process changed the account: the next read starts from the file
    finally:
        conn.close()


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- settings and policies

_cache: tuple[float, dict[str, Any]] | None = None
_TTL = 2.0


def _validate(key: str, value: Any) -> Any:
    if key == "account_name":
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > 80:
            raise Invalid("account name must be 1 to 80 characters")
        if any(unseen(ch) for ch in value):
            raise Invalid("the account name cannot contain control or invisible characters")
        return value.strip()
    if key == "session_idle_hours":
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 24 * 30:
            raise Invalid("idle session length must be a whole number of hours between 1 and 720")
        return value
    if key == "session_absolute_days":
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 90:
            raise Invalid("maximum session length must be a whole number of days between 1 and 90")
        return value
    if key in _BOOL_SETTINGS:
        if not isinstance(value, bool):
            raise Invalid(f"{key} must be true or false")
        return value
    if key in _INT_SETTINGS:
        low, high, message = _INT_SETTINGS[key]
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise Invalid(message)
        return value
    if key in _TEXT_SETTINGS:
        limit, what = _TEXT_SETTINGS[key]
        if not isinstance(value, str) or len(value.strip()) > limit or any(ord(ch) < 32 or unseen(ch) for ch in value):
            raise Invalid(f"the {what} must be plain text of at most {limit} characters, without control or invisible characters")
        return value.strip()
    if key == "brand_accent":
        if not isinstance(value, str) or (value.strip() and not _ACCENT.match(value.strip())):
            raise Invalid("the accent color must look like #1a2b3c")
        return value.strip().lower()
    if key in _URL_SETTINGS:
        if not isinstance(value, str) or len(value.strip()) > 500:
            raise Invalid("a link must be an https address of at most 500 characters")
        url = value.strip()
        if url:
            parsed = urlparse(url)
            if parsed.scheme != "https" or not parsed.netloc or any(ord(ch) <= 32 or ch in "<>\"'" for ch in url):
                raise Invalid("a link must be a full https address")
        return url
    if key == "access_requests_default_role":
        if not isinstance(value, str) or len(value.strip()) > 64 or any(ord(ch) < 32 for ch in value):
            raise Invalid("the default role for access requests must be a role id")
        return value.strip()
    if key == "access_requests_allowed_domains":
        if not isinstance(value, list) or len(value) > MAX_ALLOWED_DOMAINS:
            raise Invalid(f"the allowed domains must be a list of at most {MAX_ALLOWED_DOMAINS} domain names")
        out_domains: list[str] = []
        for item in value:
            domain = item.strip().lower().lstrip("@") if isinstance(item, str) else ""
            if not _DOMAIN.match(domain):
                raise Invalid(f"'{str(item)[:60]}' is not a domain name such as example.com")
            if domain not in out_domains:
                out_domains.append(domain)
        return sorted(out_domains)
    raise Invalid(f"unknown account setting: {key}")


def get_settings() -> dict[str, Any]:
    global _cache
    mono = time.monotonic()
    if _cache and mono - _cache[0] < _TTL:
        return dict(_cache[1])
    with _db() as c:
        stored = {r["key"]: json.loads(r["value"]) for r in c.execute("select key, value from account_settings")}
    merged = {**SETTING_DEFAULTS, **{k: v for k, v in stored.items() if k in SETTING_DEFAULTS}}
    _cache = (mono, merged)
    return dict(merged)


def validate_settings(patch: dict[str, Any]) -> dict[str, Any]:
    """The patch with every value checked and normalised; raises Invalid for the first bad one."""
    return {k: _validate(k, v) for k, v in patch.items()}


def update_settings(patch: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """(new settings, {key: {"from", "to"}} for what changed)."""
    global _cache
    before = get_settings()
    clean = validate_settings(patch)
    changes = {k: {"from": before[k], "to": v} for k, v in clean.items() if before[k] != v}
    with _db() as c:
        for k, v in clean.items():
            c.execute("insert into account_settings (key, value) values (?,?) on conflict(key) do update set value=excluded.value", (k, json.dumps(v)))
    _cache = None
    return get_settings(), changes


def account_id() -> str:
    """The account's id: a UUID made once, on first use, and kept in `account_settings` (the Databricks account API paths name the account by it). It is not one of
    `SETTING_DEFAULTS`, so no settings call can change it. Two first calls at once keep the same value: the insert ignores a second write and both read the row."""
    with _db() as c:
        c.execute("insert or ignore into account_settings (key, value) values ('account_id', ?)", (json.dumps(str(uuid.uuid4())),))
        return json.loads(c.execute("select value from account_settings where key='account_id'").fetchone()["value"])


def legacy_ip_allow_list() -> list[str] | None:
    """The single account allow list saved before there were IP access lists (a leftover `ip_allow_list` row), or None when there is none. Read once by
    `app/stores/ip_access.py`, which turns it into a list and then calls `drop_legacy_ip_allow_list`."""
    with _db() as c:
        row = c.execute("select value from account_settings where key='ip_allow_list'").fetchone()
    if row is None:
        return None
    try:
        value = json.loads(row["value"])
    except ValueError:
        return []
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def drop_legacy_ip_allow_list() -> None:
    global _cache
    with _db() as c:
        c.execute("delete from account_settings where key='ip_allow_list'")
    _cache = None


# ---------------------------------------------------------------- workspace state and membership

def _state_row(r: Mapping[str, Any] | None, slug: str) -> dict[str, Any]:
    if r is None:
        return {"slug": slug, "label": "", "region": "local", "owner": "", "suspended": False, "suspended_at": None, "restrict_access": False}
    d = dict(r)
    d["suspended"], d["restrict_access"] = bool(d["suspended"]), bool(d["restrict_access"])
    return d


# The proxy asks about a workspace's state (suspended, restricted) on every request it forwards: one read of the table per change of the file serves them all
# (see app/dbsig.py for how a change is noticed; a change made by this process drops the copy at once).
_STATES_MAX_AGE = 2.0
_states: tuple[tuple[Any, ...], float, dict[str, dict[str, Any]]] | None = None


def workspace_state(slug: str) -> dict[str, Any]:
    global _states
    sig, held = dbsig.signature(_path()), _states
    if held is None or held[0] != sig or time.monotonic() - held[1] >= _STATES_MAX_AGE:
        with _db() as c:
            rows = {r["slug"]: dict(r) for r in c.execute("select * from workspace_state")}
        held = _states = (sig, time.monotonic(), rows)
    return _state_row(held[2].get(slug), slug)


def all_workspace_states() -> dict[str, dict[str, Any]]:
    with _db() as c:
        return {r["slug"]: _state_row(r, r["slug"]) for r in c.execute("select * from workspace_state")}


def set_workspace_state(slug: str, **fields: Any) -> dict[str, Any]:
    allowed = {"label", "region", "owner", "suspended", "restrict_access"}
    bad = set(fields) - allowed
    if bad:
        raise Invalid(f"cannot change: {', '.join(sorted(bad))}")
    for k in ("label", "region", "owner"):
        if k in fields:
            value = str(fields[k]).strip()
            if len(value) > 80:
                raise Invalid(f"{k} is at most 80 characters")
            if any(unseen(ch) for ch in value):
                raise Invalid(f"{k} cannot contain control or invisible characters")
            fields[k] = value
    for k in ("suspended", "restrict_access"):
        if k in fields:
            fields[k] = int(bool(fields[k]))
    if fields.get("suspended") == 1:
        fields["suspended_at"] = now()
    elif fields.get("suspended") == 0:
        fields["suspended_at"] = None
    with _db() as c:
        c.execute("insert or ignore into workspace_state (slug) values (?)", (slug,))
        if fields:
            c.execute(f"update workspace_state set {', '.join(f'{k}=?' for k in fields)} where slug=?", [*fields.values(), slug])
    return workspace_state(slug)


def is_suspended(slug: str) -> bool:
    return workspace_state(slug)["suspended"]


def forget_workspace(slug: str) -> None:
    with _db() as c:
        c.execute("delete from workspace_state where slug=?", (slug,))
        c.execute("delete from workspace_members where slug=?", (slug,))


def members(slug: str) -> list[dict[str, Any]]:
    with _db() as c:
        return [dict(r) for r in c.execute("select principal_id, assigned_at, assigned_by from workspace_members where slug=? order by assigned_at", (slug,))]


def member_ids(slug: str) -> set[str]:
    with _db() as c:
        return {r["principal_id"] for r in c.execute("select principal_id from workspace_members where slug=?", (slug,))}


def workspaces_of(principal_id: str) -> list[str]:
    with _db() as c:
        return [r["slug"] for r in c.execute("select slug from workspace_members where principal_id=? order by slug", (principal_id,))]


def assign(slug: str, principal_id: str, by: str) -> None:
    with _db() as c:
        c.execute("insert or ignore into workspace_members (slug, principal_id, assigned_at, assigned_by) values (?,?,?,?)", (slug, principal_id, now(), by))


def unassign(slug: str, principal_id: str) -> None:
    with _db() as c:
        c.execute("delete from workspace_members where slug=? and principal_id=?", (slug, principal_id))


def forget_principal(principal_id: str) -> None:
    """The user or service principal was deleted: drop every workspace assignment."""
    with _db() as c:
        c.execute("delete from workspace_members where principal_id=?", (principal_id,))


# ---------------------------------------------------------------- audit

def audit(actor: str, action: str, target_type: str | None = None, target: str | None = None, details: dict[str, Any] | None = None,
          outcome: str = "success") -> None:
    with _db() as c:
        c.execute("insert into account_audit (ts, actor, action, target_type, target, details, outcome) values (?,?,?,?,?,?,?)",
                  (now(), actor, action, target_type, target, json.dumps(details, default=str) if details else None, outcome))


def list_audit(limit: int = 500, since: str | None = None) -> list[dict[str, Any]]:
    args: list[Any] = []
    clause = ""
    if since:
        clause, args = "where ts >= ?", [since]
    with _db() as c:
        rows = c.execute(f"select * from account_audit {clause} order by id desc limit ?", [*args, limit]).fetchall()
    return [{**dict(r), "details": json.loads(r["details"]) if r["details"] else None} for r in rows]
