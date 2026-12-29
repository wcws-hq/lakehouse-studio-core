# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Governance policies: Cedar compute policies, row filters, column masks, governed tags and model access rules.

Persisted in `governance/policies.sqlite` under the active environment's data directory (see app.paths).
Readers on the query path call `snapshot()`, an in-process cache that every write invalidates, so a policy
change applies to the next statement without a restart.
"""
import json
import sqlite3
import threading
import time
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from app import dbsig
from app.paths import data_dir
from app.stores.settings import Conflict, Invalid, NotFound

BASELINE_ID = "baseline"
BASELINE_NAME = "Baseline: allow everything"
BASELINE_CEDAR = (
    '@id("baseline-allow")\n'
    '@message("No policy permits this action. The baseline policy is disabled, so nothing is allowed by default.")\n'
    "permit (principal, action, resource);\n"
)

_SCHEMA = """
create table if not exists compute_policies (
  id text primary key, name text not null unique, description text not null default '', cedar text not null,
  form text, enabled integer not null default 1, builtin integer not null default 0,
  created_by text not null, created_at text not null, updated_at text not null);
create table if not exists compute_assignments (
  policy_id text not null, kind text not null, principal_id text not null, principal_name text not null,
  primary key (policy_id, kind, principal_id));
create table if not exists row_filters (
  id text primary key, name text not null, fqn text not null, predicate text not null, description text not null default '',
  condition text not null, enabled integer not null default 1, created_by text not null, created_at text not null, updated_at text not null);
create index if not exists row_filters_fqn on row_filters (fqn);
create table if not exists column_masks (
  id text primary key, name text not null, target text not null, fqn text not null default '', col text not null default '',
  tag_key text not null default '', tag_value text not null default '', mask text not null, condition text not null,
  description text not null default '', enabled integer not null default 1, created_by text not null, created_at text not null, updated_at text not null);
create index if not exists column_masks_fqn on column_masks (fqn);
create table if not exists governed_tags (key text primary key, description text not null default '', allowed_values text, created_at text not null);
create table if not exists model_rules (
  id text primary key, kind text not null, object text not null, principal_kind text not null, principal_id text not null,
  principal_name text not null, level text not null, effect text not null, note text not null default '',
  created_by text not null, created_at text not null);
create index if not exists model_rules_obj on model_rules (kind, object);
"""

_lock = threading.Lock()
_ready_path: str | None = None
# The query-path snapshot is (file signature, read at, snapshot): another process of the environment writing the file changes the signature (app/dbsig.py), this process's own writes
# drop it through `invalidate`, and `_CACHE_MAX_AGE` is the backstop for a change that leaves the signature as it was.
_CACHE_MAX_AGE = 5.0
_RECHECK = 0.005  # a snapshot whose signature was just checked is not checked again: one request asks about every object it lists, thousands of times
_checked = 0.0
_cache: tuple[tuple[Any, ...], float, dict[str, Any]] | None = None
_version = 0


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _uid() -> str:
    return uuid.uuid4().hex[:12]


def _db() -> sqlite3.Connection:
    global _ready_path
    path = data_dir("governance") / "policies.sqlite"
    c = sqlite3.connect(path, timeout=10)
    c.row_factory = sqlite3.Row
    if _ready_path != str(path):
        with _lock:
            if _ready_path != str(path):
                c.execute("pragma journal_mode=wal")
                c.executescript(_SCHEMA)
                row = c.execute("select 1 from compute_policies where id=?", (BASELINE_ID,)).fetchone()
                if not row:
                    now = _now()
                    c.execute("insert into compute_policies (id,name,description,cedar,form,enabled,builtin,created_by,created_at,updated_at) values (?,?,?,?,?,1,1,?,?,?)",
                              (BASELINE_ID, BASELINE_NAME, "Explicit default: every action is allowed unless a forbid policy matches. "
                               "Disable it to make the workspace default deny.", BASELINE_CEDAR, None, "system", now, now))
                c.commit()
                path.chmod(0o600)
                _ready_path = str(path)
                invalidate()
    return c


@contextmanager
def _tx() -> Iterator[sqlite3.Connection]:
    with closing(_db()) as c:
        with c:
            yield c
    invalidate()


def invalidate() -> None:
    global _cache, _version
    _version += 1
    _cache = None


# ---------- compute policies ----------

def _policy(c: sqlite3.Connection, r: sqlite3.Row) -> dict[str, Any]:
    assigned = [{"kind": a["kind"], "id": a["principal_id"], "name": a["principal_name"]}
                for a in c.execute("select * from compute_assignments where policy_id=? order by kind, principal_name", (r["id"],))]
    return {"id": r["id"], "name": r["name"], "description": r["description"], "cedar": r["cedar"], "form": json.loads(r["form"]) if r["form"] else None,
            "enabled": bool(r["enabled"]), "builtin": bool(r["builtin"]), "created_by": r["created_by"], "created_at": r["created_at"],
            "updated_at": r["updated_at"], "assignments": assigned}


def list_compute_policies() -> list[dict[str, Any]]:
    with closing(_db()) as c:
        return [_policy(c, r) for r in c.execute("select * from compute_policies order by builtin desc, name")]


def get_compute_policy(pid: str) -> dict[str, Any]:
    with closing(_db()) as c:
        r = c.execute("select * from compute_policies where id=?", (pid,)).fetchone()
        if not r:
            raise NotFound("policy not found")
        return _policy(c, r)


def _check_name(name: str) -> str:
    name = (name or "").strip()
    if not 1 <= len(name) <= 80:
        raise Invalid("policy name must be 1 to 80 characters")
    return name


def create_compute_policy(name: str, description: str, cedar: str, form: dict[str, Any] | None, enabled: bool, created_by: str) -> dict[str, Any]:
    name = _check_name(name)
    pid, now = _uid(), _now()
    try:
        with _tx() as c:
            c.execute("insert into compute_policies (id,name,description,cedar,form,enabled,builtin,created_by,created_at,updated_at) values (?,?,?,?,?,?,0,?,?,?)",
                      (pid, name, description.strip(), cedar, json.dumps(form) if form else None, int(enabled), created_by, now, now))
    except sqlite3.IntegrityError as e:
        raise Conflict(f"a policy named '{name}' already exists") from e
    return get_compute_policy(pid)


def update_compute_policy(pid: str, name: str | None, description: str | None, cedar: str | None, form: dict[str, Any] | None | bool,
                          enabled: bool | None) -> dict[str, Any]:
    cur = get_compute_policy(pid)
    new_name = _check_name(name) if name is not None else cur["name"]
    if cur["builtin"] and (name is not None and new_name != cur["name"] or cedar is not None and cedar != cur["cedar"]):
        raise Invalid("the baseline policy cannot be renamed or edited; disable it instead")
    new_form = cur["form"] if form is False else form  # False = leave the saved form unchanged, None = clear it
    try:
        with _tx() as c:
            c.execute("update compute_policies set name=?, description=?, cedar=?, form=?, enabled=?, updated_at=? where id=?",
                      (new_name, cur["description"] if description is None else description.strip(), cur["cedar"] if cedar is None else cedar,
                       json.dumps(new_form) if new_form else None, int(cur["enabled"] if enabled is None else enabled), _now(), pid))
    except sqlite3.IntegrityError as e:
        raise Conflict(f"a policy named '{new_name}' already exists") from e
    return get_compute_policy(pid)


def delete_compute_policy(pid: str) -> dict[str, Any]:
    cur = get_compute_policy(pid)
    if cur["builtin"]:
        raise Invalid("the baseline policy cannot be deleted; disable it instead")
    with _tx() as c:
        c.execute("delete from compute_policies where id=?", (pid,))
        c.execute("delete from compute_assignments where policy_id=?", (pid,))
    return cur


def replace_assignments(pid: str, entries: list[dict[str, str]]) -> dict[str, Any]:
    get_compute_policy(pid)
    with _tx() as c:
        c.execute("delete from compute_assignments where policy_id=?", (pid,))
        c.executemany("insert or replace into compute_assignments (policy_id,kind,principal_id,principal_name) values (?,?,?,?)",
                      [(pid, e["kind"], e["id"], e["name"]) for e in entries])
    return get_compute_policy(pid)


# ---------- row filters ----------

def _filter(r: sqlite3.Row) -> dict[str, Any]:
    return {"id": r["id"], "name": r["name"], "fqn": r["fqn"], "predicate": r["predicate"], "description": r["description"],
            "condition": json.loads(r["condition"]), "enabled": bool(r["enabled"]), "created_by": r["created_by"],
            "created_at": r["created_at"], "updated_at": r["updated_at"]}


def list_row_filters(fqn: str | None = None) -> list[dict[str, Any]]:
    with closing(_db()) as c:
        rows = c.execute("select * from row_filters where lower(fqn)=lower(?) order by name", (fqn,)) if fqn else c.execute("select * from row_filters order by fqn, name")
        return [_filter(r) for r in rows]


def get_row_filter(rid: str) -> dict[str, Any]:
    with closing(_db()) as c:
        r = c.execute("select * from row_filters where id=?", (rid,)).fetchone()
    if not r:
        raise NotFound("row filter not found")
    return _filter(r)


def save_row_filter(rid: str | None, name: str, fqn: str, predicate: str, description: str, condition: dict[str, Any], enabled: bool, by: str) -> dict[str, Any]:
    now = _now()
    with _tx() as c:
        if rid:
            get_row_filter(rid)
            c.execute("update row_filters set name=?, fqn=?, predicate=?, description=?, condition=?, enabled=?, updated_at=? where id=?",
                      (name, fqn, predicate, description, json.dumps(condition), int(enabled), now, rid))
        else:
            rid = _uid()
            c.execute("insert into row_filters (id,name,fqn,predicate,description,condition,enabled,created_by,created_at,updated_at) values (?,?,?,?,?,?,?,?,?,?)",
                      (rid, name, fqn, predicate, description, json.dumps(condition), int(enabled), by, now, now))
    return get_row_filter(rid)


def delete_row_filter(rid: str) -> dict[str, Any]:
    cur = get_row_filter(rid)
    with _tx() as c:
        c.execute("delete from row_filters where id=?", (rid,))
    return cur


# ---------- column masks ----------

def _mask(r: sqlite3.Row) -> dict[str, Any]:
    return {"id": r["id"], "name": r["name"], "target": r["target"], "fqn": r["fqn"], "column": r["col"], "tag_key": r["tag_key"],
            "tag_value": r["tag_value"], "mask": json.loads(r["mask"]), "condition": json.loads(r["condition"]), "description": r["description"],
            "enabled": bool(r["enabled"]), "created_by": r["created_by"], "created_at": r["created_at"], "updated_at": r["updated_at"]}


def list_column_masks(fqn: str | None = None) -> list[dict[str, Any]]:
    with closing(_db()) as c:
        rows = c.execute("select * from column_masks where lower(fqn)=lower(?) order by name", (fqn,)) if fqn else c.execute("select * from column_masks order by target, fqn, name")
        return [_mask(r) for r in rows]


def get_column_mask(mid: str) -> dict[str, Any]:
    with closing(_db()) as c:
        r = c.execute("select * from column_masks where id=?", (mid,)).fetchone()
    if not r:
        raise NotFound("column mask not found")
    return _mask(r)


def save_column_mask(mid: str | None, v: dict[str, Any], by: str) -> dict[str, Any]:
    now = _now()
    vals = (v["name"], v["target"], v.get("fqn", ""), v.get("column", ""), v.get("tag_key", ""), v.get("tag_value", ""),
            json.dumps(v["mask"]), json.dumps(v["condition"]), v.get("description", ""), int(v.get("enabled", True)))
    with _tx() as c:
        if mid:
            get_column_mask(mid)
            c.execute("update column_masks set name=?, target=?, fqn=?, col=?, tag_key=?, tag_value=?, mask=?, condition=?, description=?, enabled=?, updated_at=? where id=?",
                      (*vals, now, mid))
        else:
            mid = _uid()
            c.execute("insert into column_masks (id,name,target,fqn,col,tag_key,tag_value,mask,condition,description,enabled,created_by,created_at,updated_at) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (mid, *vals, by, now, now))
    return get_column_mask(mid)


def delete_column_mask(mid: str) -> dict[str, Any]:
    cur = get_column_mask(mid)
    with _tx() as c:
        c.execute("delete from column_masks where id=?", (mid,))
    return cur


def _like(fqn: str) -> str:
    return fqn.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + ".%"


def forget_object(fqn: str) -> int:
    """Drop the policies of a dropped table, or of every table under a dropped catalog or schema. Returns the filters and masks removed."""
    removed = 0
    with _tx() as c:
        for table, extra in (("row_filters", ""), ("column_masks", " and target='column'")):
            removed += c.execute(f"delete from {table} where (lower(fqn)=lower(?) or lower(fqn) like ? escape '\\'){extra}", (fqn, _like(fqn))).rowcount
    return removed


def rename_object(old: str, new: str) -> None:
    """Policies follow a renamed table, schema or catalog; otherwise the rename would silently lift them."""
    with _tx() as c:
        for table in ("row_filters", "column_masks"):
            c.execute(f"update {table} set fqn = ? || substr(fqn, ?) where lower(fqn)=lower(?) or lower(fqn) like ? escape '\\'", (new, len(old) + 1, old, _like(old)))

# ---------- governed tags ----------

def _gtag(r: sqlite3.Row) -> dict[str, Any]:
    return {"key": r["key"], "description": r["description"], "allowed_values": json.loads(r["allowed_values"]) if r["allowed_values"] else None,
            "created_at": r["created_at"]}


def list_governed_tags() -> list[dict[str, Any]]:
    with closing(_db()) as c:
        return [_gtag(r) for r in c.execute("select * from governed_tags order by key")]


def governed_tag(key: str) -> dict[str, Any] | None:
    with closing(_db()) as c:
        r = c.execute("select * from governed_tags where key=?", (key,)).fetchone()
    return _gtag(r) if r else None


def save_governed_tag(key: str, description: str, allowed: list[str] | None) -> dict[str, Any]:
    with _tx() as c:
        c.execute("insert into governed_tags (key,description,allowed_values,created_at) values (?,?,?,?) "
                  "on conflict (key) do update set description=excluded.description, allowed_values=excluded.allowed_values",
                  (key, description, json.dumps(allowed) if allowed else None, _now()))
    return governed_tag(key) or {}


def delete_governed_tag(key: str) -> None:
    with _tx() as c:
        if not c.execute("delete from governed_tags where key=?", (key,)).rowcount:
            raise NotFound("governed tag not found")


# ---------- model access rules ----------

def list_model_rules(kind: str | None = None, obj: str | None = None) -> list[dict[str, Any]]:
    sql, args = "select * from model_rules", []
    where = []
    if kind:
        where.append("kind=?")
        args.append(kind)
    if obj is not None:
        where.append("(object=? or object='*')")
        args.append(obj)
    if where:
        sql += " where " + " and ".join(where)
    with closing(_db()) as c:
        return [dict(r) for r in c.execute(sql + " order by kind, object, effect, principal_name, id", args)]


def add_model_rule(kind: str, obj: str, principal_kind: str, principal_id: str, principal_name: str, level: str, effect: str, note: str, by: str) -> dict[str, Any]:
    rid = _uid()
    with _tx() as c:
        c.execute("insert into model_rules (id,kind,object,principal_kind,principal_id,principal_name,level,effect,note,created_by,created_at) values (?,?,?,?,?,?,?,?,?,?,?)",
                  (rid, kind, obj, principal_kind, principal_id, principal_name, level, effect, note, by, _now()))
    return next(r for r in list_model_rules(kind, obj) if r["id"] == rid)


def delete_model_rule(rid: str) -> dict[str, Any]:
    with closing(_db()) as c:
        r = c.execute("select * from model_rules where id=?", (rid,)).fetchone()
    if not r:
        raise NotFound("rule not found")
    with _tx() as c:
        c.execute("delete from model_rules where id=?", (rid,))
    return dict(r)


# ---------- query-path snapshot ----------

def snapshot() -> dict[str, Any]:
    """Enabled filters, masks and compute policies for the query path, cached until the next write (in this process or another one)."""
    global _cache, _checked
    cached, now = _cache, time.monotonic()
    if cached is not None and now - _checked < _RECHECK and now - cached[1] < _CACHE_MAX_AGE:
        return cached[2]
    sig = dbsig.signature(data_dir("governance") / "policies.sqlite")
    if cached is not None and cached[0] == sig and now - cached[1] < _CACHE_MAX_AGE:
        _checked = now
        return cached[2]
    version = _version
    with closing(_db()) as c:
        snap = {
            "filters": [_filter(r) for r in c.execute("select * from row_filters where enabled=1")],
            "masks": [_mask(r) for r in c.execute("select * from column_masks where enabled=1")],
            "compute": [_policy(c, r) for r in c.execute("select * from compute_policies where enabled=1 order by builtin desc, name")],
            "model_rules": [dict(r) for r in c.execute("select * from model_rules")],
        }
    if version == _version:  # a write that landed while reading must not be cached over
        _cache = (sig, time.monotonic(), snap)
        _checked = time.monotonic()
    return snap
