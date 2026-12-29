# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Agents, skills, agent runs, conversations and evaluation sets/runs (SQLite, `data_dir("agents")`).

AI content is sealed at rest (app.aiprotect): a person's conversations, runs and steps for that person, evaluation sets, rows and results for the workspace.
Ids, agent, version, source, status, timings, tokens, cost, step kind and tool name stay in clear. A reader who may not open a record (another person, an
auditor without a legal access grant) gets its metadata and `content_locked: true`. Skills are configuration, not content, and are never sealed.
"""
import json
import logging
import os
import sqlite3
from dataclasses import dataclass
from collections.abc import Callable
from typing import Any, Collection

from app import aiprotect
from app.agents import protect
from app.agents.db import Db, dumps, loads, new_id, now_iso
from app.aiprotect import authz, legal
from app.stores import settings as settings_store
from app.stores import retention

log = logging.getLogger(__name__)
RESEAL_REASON = "seal or re-seal agent runs, conversations and evaluations"
STALE_RUN_ERROR = "The API restarted during this run"
LEGAL_TITLE_CHARS = 80
COMPACT_TIMEOUT_SECONDS = 5
KEY_MISSING_STATUS = 409  # `open` of a token whose subject has no key in this workspace's keyring

_SCHEMA = """
create table if not exists agents (
    name text primary key,
    latest_version integer not null default 1,
    deployed_version integer,
    created_at text not null,
    created_by text not null default ''
);
create table if not exists agent_versions (
    name text not null references agents(name) on delete cascade,
    version integer not null,
    config text not null,
    summary text not null default '',
    created_at text not null,
    updated_by text not null default '',
    primary key (name, version)
);
create table if not exists skills (
    name text primary key,
    latest_version integer not null default 1,
    created_at text not null
);
create table if not exists skill_versions (
    name text not null references skills(name) on delete cascade,
    version integer not null,
    description text not null default '',
    instructions text not null default '',
    allowed_tools text not null default '[]',
    python_code text,
    updated_at text not null,
    updated_by text not null default '',
    primary key (name, version)
);
create table if not exists conversations (
    id text primary key,
    agent text not null,
    title text not null,
    principal text not null default '',
    created_at text not null,
    updated_at text not null,
    owner_id text
);
create index if not exists conversations_agent on conversations (agent, updated_at desc);
create table if not exists conv_messages (
    id integer primary key autoincrement,
    conversation_id text not null references conversations(id) on delete cascade,
    role text not null,
    content text not null,
    run_id text,
    created_at text not null
);
create index if not exists conv_messages_conversation on conv_messages (conversation_id, id);
create table if not exists runs (
    run_id text primary key,
    agent text not null,
    version integer,
    source text not null,
    status text not null,
    input text not null default '',
    output_text text,
    output_json text,
    model text,
    started_at text not null,
    duration_ms integer,
    input_tokens integer not null default 0,
    output_tokens integer not null default 0,
    requests integer not null default 0,
    cost real,
    trace_id text,
    experiment_id text,
    error text,
    conversation_id text,
    principal text not null default '',
    worker integer,
    owner_id text
);
create index if not exists runs_agent on runs (agent, started_at desc);
create index if not exists runs_started on runs (started_at);
create table if not exists run_steps (
    run_id text not null references runs(run_id) on delete cascade,
    idx integer not null,
    kind text not null,
    tool text,
    tool_kind text,
    source text,
    args text,
    result text,
    error integer not null default 0,
    text text,
    input_tokens integer,
    output_tokens integer,
    duration_ms integer not null default 0,
    started_at text not null,
    primary key (run_id, idx)
);
create table if not exists eval_sets (
    id text primary key,
    name text not null unique,
    description text not null default '',
    created_at text not null,
    updated_at text not null
);
create table if not exists eval_rows (
    id text primary key,
    set_id text not null references eval_sets(id) on delete cascade,
    pos integer not null,
    input text not null,
    expected text,
    rubric text
);
create index if not exists eval_rows_set on eval_rows (set_id, pos);
create table if not exists eval_runs (
    id text primary key,
    name text not null,
    set_id text not null,
    set_name text not null,
    target_kind text not null,
    target_name text not null,
    judge_model text,
    criteria text,
    status text not null,
    error text,
    done integer not null default 0,
    total integer not null default 0,
    experiment_id text,
    mlflow_run_id text,
    created_by text not null default '',
    started_at text not null,
    finished_at text,
    worker integer
);
create index if not exists eval_runs_set on eval_runs (set_id, started_at desc);
create table if not exists eval_results (
    run_id text not null references eval_runs(id) on delete cascade,
    row_id text not null,
    pos integer not null,
    input text not null,
    expected text,
    rubric text,
    output text,
    score real,
    passed integer,
    rationale text,
    latency_ms integer,
    input_tokens integer not null default 0,
    output_tokens integer not null default 0,
    trace_id text,
    error text,
    primary key (run_id, row_id)
);
"""


def _migrate(c: sqlite3.Connection) -> None:
    """Databases from before sealing have no `owner_id` on conversations and runs; rows get theirs when they are sealed (by username, else the workspace owner)."""
    for table in ("conversations", "runs"):
        if "owner_id" not in {r[1] for r in c.execute(f"pragma table_info({table})")}:
            c.execute(f"alter table {table} add column owner_id text")


_db = Db("agents", "agents.sqlite", _SCHEMA, _migrate)


class Conflict(Exception):
    """The name is taken."""


class NotFound(Exception):
    """The object does not exist."""


# ---------- agents ----------

def _agent(r: sqlite3.Row, cfg: sqlite3.Row, stats: sqlite3.Row | None) -> dict[str, Any]:
    out = loads(cfg["config"], {})
    out.update({"name": r["name"], "version": cfg["version"], "latest_version": r["latest_version"], "deployed_version": r["deployed_version"],
                "deployed": r["deployed_version"] is not None, "created_at": r["created_at"], "updated_at": cfg["created_at"], "updated_by": cfg["updated_by"],
                "last_run_at": stats["last"] if stats else None, "run_count": stats["n"] if stats else 0})
    return out


def list_agents() -> list[dict[str, Any]]:
    with _db.connect() as c:
        out = []
        for r in c.execute("select * from agents order by name"):
            cfg = c.execute("select * from agent_versions where name = ? and version = ?", (r["name"], r["latest_version"])).fetchone()
            stats = c.execute("select max(started_at) last, count(*) n from runs where agent = ? and source != 'eval'", (r["name"],)).fetchone()
            out.append(_agent(r, cfg, stats))
        return out


def get_agent(name: str, version: int | None = None) -> dict[str, Any] | None:
    with _db.connect() as c:
        r = c.execute("select * from agents where name = ?", (name,)).fetchone()
        if r is None:
            return None
        cfg = c.execute("select * from agent_versions where name = ? and version = ?", (name, version or r["latest_version"])).fetchone()
        if cfg is None:
            return None
        stats = c.execute("select max(started_at) last, count(*) n from runs where agent = ? and source != 'eval'", (name,)).fetchone()
        return _agent(r, cfg, stats)


def create_agent(name: str, config: dict[str, Any], user: str) -> dict[str, Any]:
    now = now_iso()
    try:
        with _db.connect() as c:
            c.execute("insert into agents (name, latest_version, created_at, created_by) values (?,1,?,?)", (name, now, user))
            c.execute("insert into agent_versions (name, version, config, summary, created_at, updated_by) values (?,1,?,?,?,?)", (name, dumps(config), "Created", now, user))
    except sqlite3.IntegrityError as e:
        raise Conflict(f"An agent named '{name}' already exists") from e
    return get_agent(name) or {}


def save_agent_version(name: str, config: dict[str, Any], summary: str, user: str) -> dict[str, Any]:
    with _db.connect() as c:
        r = c.execute("select latest_version from agents where name = ?", (name,)).fetchone()
        if r is None:
            raise NotFound(name)
        v = r["latest_version"] + 1
        c.execute("insert into agent_versions (name, version, config, summary, created_at, updated_by) values (?,?,?,?,?,?)", (name, v, dumps(config), summary, now_iso(), user))
        c.execute("update agents set latest_version = ? where name = ?", (v, name))
    return get_agent(name) or {}


def agent_versions(name: str, limit: int | None = None, after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """Newest version first. `limit` and `after` (a keyset resume clause over `version`, from app.pagination.sql_after) cut one page; without them every version."""
    where, args = "name = ?", [name]
    if after is not None and after[0]:
        where += f" and {after[0]}"
        args += after[1]
    with _db.connect() as c:
        return [{"version": r["version"], "created_at": r["created_at"], "updated_by": r["updated_by"], "summary": r["summary"]}
                for r in c.execute(f"select version, created_at, updated_by, summary from agent_versions where {where} order by version desc" + (" limit ?" if limit else ""),
                                   [*args, limit] if limit else args)]


def set_deployed(name: str, version: int | None) -> None:
    with _db.connect() as c:
        c.execute("update agents set deployed_version = ? where name = ?", (version, name))


def delete_agent(name: str) -> bool:
    with _db.connect() as c:
        c.execute("delete from conversations where agent = ?", (name,))
        c.execute("delete from runs where agent = ?", (name,))
        return c.execute("delete from agents where name = ?", (name,)).rowcount > 0


# ---------- skills ----------

def _skill(r: sqlite3.Row, v: sqlite3.Row) -> dict[str, Any]:
    return {"name": r["name"], "version": v["version"], "latest_version": r["latest_version"], "description": v["description"], "instructions": v["instructions"],
            "allowed_tools": loads(v["allowed_tools"], []), "python_code": v["python_code"], "created_at": r["created_at"], "updated_at": v["updated_at"], "updated_by": v["updated_by"]}


def list_skills() -> list[dict[str, Any]]:
    with _db.connect() as c:
        out = []
        for r in c.execute("select * from skills order by name"):
            v = c.execute("select * from skill_versions where name = ? and version = ?", (r["name"], r["latest_version"])).fetchone()
            out.append(_skill(r, v))
        return out


def get_skill(name: str, version: int | None = None) -> dict[str, Any] | None:
    with _db.connect() as c:
        r = c.execute("select * from skills where name = ?", (name,)).fetchone()
        if r is None:
            return None
        v = c.execute("select * from skill_versions where name = ? and version = ?", (name, version or r["latest_version"])).fetchone()
        return _skill(r, v) if v else None


def _insert_skill_version(c: sqlite3.Connection, name: str, version: int, s: dict[str, Any], user: str) -> None:
    c.execute("insert into skill_versions (name, version, description, instructions, allowed_tools, python_code, updated_at, updated_by) values (?,?,?,?,?,?,?,?)",
              (name, version, s["description"], s["instructions"], dumps(s["allowed_tools"]), s.get("python_code"), now_iso(), user))


def create_skill(name: str, s: dict[str, Any], user: str) -> dict[str, Any]:
    try:
        with _db.connect() as c:
            c.execute("insert into skills (name, latest_version, created_at) values (?,1,?)", (name, now_iso()))
            _insert_skill_version(c, name, 1, s, user)
    except sqlite3.IntegrityError as e:
        raise Conflict(f"A skill named '{name}' already exists") from e
    return get_skill(name) or {}


def save_skill_version(name: str, s: dict[str, Any], user: str) -> dict[str, Any]:
    with _db.connect() as c:
        r = c.execute("select latest_version from skills where name = ?", (name,)).fetchone()
        if r is None:
            raise NotFound(name)
        v = r["latest_version"] + 1
        _insert_skill_version(c, name, v, s, user)
        c.execute("update skills set latest_version = ? where name = ?", (v, name))
    return get_skill(name) or {}


def skill_versions(name: str, limit: int | None = None, after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """Newest version first. `limit` and `after` (a keyset resume clause over `version`, from app.pagination.sql_after) cut one page; without them every version."""
    where, args = "name = ?", [name]
    if after is not None and after[0]:
        where += f" and {after[0]}"
        args += after[1]
    with _db.connect() as c:
        return [{"version": r["version"], "description": r["description"], "updated_at": r["updated_at"], "updated_by": r["updated_by"], "python_code": r["python_code"]}
                for r in c.execute(f"select * from skill_versions where {where} order by version desc" + (" limit ?" if limit else ""), [*args, limit] if limit else args)]


def delete_skill(name: str) -> bool:
    with _db.connect() as c:
        return c.execute("delete from skills where name = ?", (name,)).rowcount > 0


# ---------- conversations ----------

def _owner(r: sqlite3.Row, cache: dict[str, str] | None = None) -> str:
    """Whose subject a conversation or run is sealed for; rows from before sealing have no owner id and are resolved by username."""
    return r["owner_id"] or protect.owner_id_of(r["principal"], cache)


def create_conversation(agent: str, title: str, principal: str, owner_id: str | None = None) -> dict[str, Any]:
    cid, now = new_id(), now_iso()
    owner = owner_id or protect.owner_id_of(principal)
    sealed = protect.seal_text(title[:80], subject=protect.subject_of(owner), label="conversations.title")
    with _db.connect() as c:
        c.execute("insert into conversations (id, agent, title, principal, created_at, updated_at, owner_id) values (?,?,?,?,?,?,?)", (cid, agent, sealed, principal, now, now, owner))
    return get_conversation(cid) or {}


def get_conversation(cid: str) -> dict[str, Any] | None:
    with _db.connect() as c:
        r = c.execute("select * from conversations where id = ?", (cid,)).fetchone()
        if r is None:
            return None
        rows = c.execute("select role, content, run_id, created_at from conv_messages where conversation_id = ? order by id", (cid,)).fetchall()
    owner = _owner(r)
    rd = protect.Reader(protect.subject_of(owner))
    out = {**dict(r), "owner_id": owner, "title": rd.text(r["title"], "conversations.title"),
           "messages": [{**dict(m), "content": rd.text(m["content"], "conv_messages.content")} for m in rows]}
    if rd.refused:
        out["content_locked"] = True
    return out


def list_conversations(agent: str, principal: str | None = None, limit: int = 100, after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """Newest first by (updated_at, id). `after` is a keyset resume clause (app.pagination.sql_after over c.updated_at, c.id) for the next page."""
    where, args = "c.agent = ?", [agent]
    if principal:
        where += " and c.principal = ?"
        args.append(principal)
    if after is not None and after[0]:
        where += f" and {after[0]}"
        args += after[1]
    with _db.connect() as c:
        q = ("select c.id, c.title, c.updated_at, c.owner_id, c.principal, (select count(*) from conv_messages m where m.conversation_id = c.id) message_count"
             f" from conversations c where {where} order by c.updated_at desc, c.id desc limit ?")
        rows = c.execute(q, [*args, limit]).fetchall()
    cache: dict[str, str] = {}
    out = []
    for r in rows:
        rd = protect.Reader(protect.subject_of(_owner(r, cache)), lenient=True)
        item = {"id": r["id"], "title": rd.text(r["title"], "conversations.title"), "updated_at": r["updated_at"], "message_count": r["message_count"]}
        if rd.refused:
            item["content_locked"] = True
        out.append(item)
    return out


def add_message(cid: str, role: str, content: str, run_id: str | None) -> None:
    """Seals the message for the conversation's owner. A message that cannot be sealed is dropped, never stored in clear."""
    with _db.connect() as c:
        r = c.execute("select owner_id, principal from conversations where id = ?", (cid,)).fetchone()
        if r is None:
            return
        try:
            sealed = protect.seal_text(content, subject=protect.subject_of(_owner(r)), label="conv_messages.content")
        except Exception:  # noqa: BLE001 - a failing key store must not break the answer path; the message is dropped instead
            log.exception("could not seal a message of conversation %s: dropped", cid)
            return
        c.execute("insert into conv_messages (conversation_id, role, content, run_id, created_at) values (?,?,?,?,?)", (cid, role, sealed or "", run_id, now_iso()))
        c.execute("update conversations set updated_at = ? where id = ?", (now_iso(), cid))


def delete_conversation(cid: str) -> bool:
    with _db.connect() as c:
        return c.execute("delete from conversations where id = ?", (cid,)).rowcount > 0


# ---------- runs ----------

def _run(r: sqlite3.Row, rd: protect.Reader, owner: str, *, bodies: bool = True) -> dict[str, Any]:
    """The public run. `bodies=False` (lists) leaves the answer out: previews of the input and the error are all a list shows."""
    d = dict(r)
    d.pop("worker", None)
    d["owner_id"] = owner
    d["input"] = rd.text(d["input"], "runs.input")
    d["error"] = rd.text(d["error"], "runs.error")
    output_json = d.pop("output_json")
    d["output_text"] = rd.text(d["output_text"], "runs.output_text") if bodies else None
    d["output"] = rd.json(output_json, "runs.output_json") if bodies else None
    if rd.refused:
        d["content_locked"] = True
    return d


def create_run(run_id: str, agent: str, version: int | None, source: str, input_text: str, principal: str, conversation_id: str | None,
               owner_id: str | None = None) -> None:
    """Refuses (raises) when the input cannot be sealed: a run whose prompt could only be stored in clear does not start."""
    owner = owner_id or protect.owner_id_of(principal)
    sealed = protect.seal_text(input_text, subject=protect.subject_of(owner), label="runs.input")
    with _db.connect() as c:
        c.execute("insert into runs (run_id, agent, version, source, status, input, started_at, principal, conversation_id, worker, owner_id) values (?,?,?,?, 'running', ?,?,?,?,?,?)",
                  (run_id, agent, version, source, sealed or "", now_iso(), principal, conversation_id, os.getpid(), owner))


def _seal_or_drop(value: str | None, subject: str, label: str) -> str | None:
    """The sealed value, or None when it cannot be sealed (fail closed: the content is dropped, the record and its metadata are kept)."""
    try:
        return protect.seal_text(value, subject=subject, label=label)
    except Exception:  # noqa: BLE001 - a failing key store must not break the answer path
        log.exception("could not seal %s: dropped", label)
        return None


def finish_run(run_id: str, **f: Any) -> None:
    with _db.connect() as c:
        r = c.execute("select owner_id, principal from runs where run_id = ?", (run_id,)).fetchone()
        if r is None:
            return
        subject = protect.subject_of(_owner(r))
        if "output" in f:
            out = f.pop("output")
            f["output_json"] = _seal_or_drop(dumps(out), subject, "runs.output_json") if out is not None else None
        for col in ("output_text", "error"):
            if f.get(col):
                f[col] = _seal_or_drop(f[col], subject, f"runs.{col}")
        sets = ", ".join(f"{k} = ?" for k in f)
        c.execute(f"update runs set {sets} where run_id = ?", [*f.values(), run_id])


def add_step(run_id: str, idx: int, **f: Any) -> None:
    with _db.connect() as c:
        r = c.execute("select owner_id, principal from runs where run_id = ?", (run_id,)).fetchone()
        if r is None:
            return
        subject = protect.subject_of(_owner(r))
        for col in ("args", "result", "text"):
            if f.get(col) is not None:
                f[col] = _seal_or_drop(dumps(f[col]) if col == "args" else f[col], subject, f"run_steps.{col}")
        cols = ["run_id", "idx", *f.keys()]
        c.execute(f"insert or replace into run_steps ({', '.join(cols)}) values ({', '.join('?' * len(cols))})", [run_id, idx, *f.values()])


def list_runs(agent: str, limit: int, offset: int, sources: list[str] | None = None, principal: str | None = None,
              viewer_id: str | None = None, after: tuple[str, list[Any]] | None = None) -> tuple[list[dict[str, Any]], int]:
    """One page of runs, newest first. Only the viewer's own runs show their input and error; everyone else's are metadata with `content_locked: true`.
    The answer of a run is never part of a list. `after` (a keyset resume clause over `(started_at, run_id)`, from app.pagination.sql_after) continues after the last
    run seen, so a run started meanwhile never shifts a page; `total` ignores it."""
    where, args = "agent = ?", [agent]
    if sources:
        where += f" and source in ({','.join('?' * len(sources))})"
        args += sources
    if principal is not None:
        where += " and principal = ?"
        args.append(principal)
    with _db.connect() as c:
        total = c.execute(f"select count(*) n from runs where {where}", args).fetchone()["n"]
        if after is not None and after[0]:
            where += f" and {after[0]}"
            args += after[1]
        raw = c.execute(f"select * from runs where {where} order by started_at desc, run_id desc limit ? offset ?", [*args, limit, offset]).fetchall()
    cache: dict[str, str] = {}
    rows = []
    for r in raw:
        owner = _owner(r, cache)
        rows.append(_run(r, protect.Reader(protect.subject_of(owner), locked=owner != viewer_id, lenient=True), owner, bodies=False))
    return rows, total


def get_run(run_id: str) -> dict[str, Any] | None:
    """The run with its steps, opened for the current caller; for anyone but the owner (or a legal access grant) the content is null and `content_locked` is true."""
    with _db.connect() as c:
        r = c.execute("select * from runs where run_id = ?", (run_id,)).fetchone()
        if r is None:
            return None
        raw_steps = c.execute("select * from run_steps where run_id = ? order by idx", (run_id,)).fetchall()
    owner = _owner(r)
    rd = protect.Reader(protect.subject_of(owner))
    run = _run(r, rd, owner)
    steps = []
    for s in raw_steps:
        d = dict(s)
        d["args"] = rd.json(d["args"], "run_steps.args")
        d["result"] = rd.text(d["result"], "run_steps.result")
        d["text"] = rd.text(d["text"], "run_steps.text")
        d["error"] = bool(d["error"])
        d["index"] = d.pop("idx")
        d.pop("run_id")
        step = {k: v for k, v in d.items() if v is not None}
        if rd.refused and any(aiprotect.is_sealed(s[col]) for col in ("args", "result", "text")):
            step["content_locked"] = True
        steps.append(step)
    if rd.refused:
        run["content_locked"] = True
    return {**run, "steps": steps}


def fail_stale_runs(alive) -> None:
    """Runs left 'running' by a process that no longer exists are closed as errors."""
    with _db.connect() as c:
        for r in c.execute("select run_id, worker, owner_id, principal from runs where status = 'running'").fetchall():
            if not alive(r["worker"]):
                sealed = _seal_or_drop(STALE_RUN_ERROR, protect.subject_of(_owner(r)), "runs.error")
                c.execute("update runs set status = 'error', error = ? where run_id = ?", (sealed, r["run_id"]))


# ---------- eval sets ----------

def _set(r: sqlite3.Row, rows: int, last: str | None) -> dict[str, Any]:
    return {"id": r["id"], "name": r["name"], "description": r["description"], "row_count": rows, "created_at": r["created_at"], "updated_at": r["updated_at"], "last_run_at": last}


def list_sets() -> list[dict[str, Any]]:
    with _db.connect() as c:
        return [_set(r, c.execute("select count(*) n from eval_rows where set_id = ?", (r["id"],)).fetchone()["n"],
                     (c.execute("select max(started_at) m from eval_runs where set_id = ?", (r["id"],)).fetchone() or {"m": None})["m"])
                for r in c.execute("select * from eval_sets order by updated_at desc")]


_WS = protect.WORKSPACE


def get_set(set_id: str) -> dict[str, Any] | None:
    with _db.connect() as c:
        r = c.execute("select * from eval_sets where id = ?", (set_id,)).fetchone()
        if r is None:
            return None
        raw = c.execute("select id, input, expected, rubric from eval_rows where set_id = ? order by pos", (set_id,)).fetchall()
    rd = protect.Reader(_WS)
    rows = [{"id": x["id"], **{col: rd.text(x[col], f"eval_rows.{col}") for col in ("input", "expected", "rubric")}} for x in raw]
    out = {"id": r["id"], "name": r["name"], "description": r["description"], "rows": rows, "created_at": r["created_at"], "updated_at": r["updated_at"]}
    if rd.refused:
        out["content_locked"] = True
    return out


def _write_rows(c: sqlite3.Connection, set_id: str, rows: list[dict[str, Any]]) -> None:
    """Seals every cell for the workspace; raises (and the whole write rolls back) when one cannot be sealed."""
    c.execute("delete from eval_rows where set_id = ?", (set_id,))
    for i, r in enumerate(rows):
        sealed = {col: protect.seal_text(r.get(col) or None, subject=_WS, label=f"eval_rows.{col}") for col in ("input", "expected", "rubric")}
        c.execute("insert into eval_rows (id, set_id, pos, input, expected, rubric) values (?,?,?,?,?,?)",
                  (r.get("id") or new_id(), set_id, i, sealed["input"], sealed["expected"], sealed["rubric"]))


def create_set(name: str, description: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    sid, now = new_id(), now_iso()
    try:
        with _db.connect() as c:
            c.execute("insert into eval_sets (id, name, description, created_at, updated_at) values (?,?,?,?,?)", (sid, name, description, now, now))
            _write_rows(c, sid, rows)
    except sqlite3.IntegrityError as e:
        raise Conflict(f"An evaluation set named '{name}' already exists") from e
    return get_set(sid) or {}


def update_set(set_id: str, name: str | None, description: str | None, rows: list[dict[str, Any]] | None) -> dict[str, Any]:
    with _db.connect() as c:
        cur = c.execute("select name, description from eval_sets where id = ?", (set_id,)).fetchone()
    if cur is None:
        raise NotFound(set_id)
    try:
        with _db.connect() as c:
            c.execute("update eval_sets set name = ?, description = ?, updated_at = ? where id = ?",
                      (name if name is not None else cur["name"], description if description is not None else cur["description"], now_iso(), set_id))
            if rows is not None:
                _write_rows(c, set_id, rows)
    except sqlite3.IntegrityError as e:
        raise Conflict(f"An evaluation set named '{name}' already exists") from e
    return get_set(set_id) or {}


def delete_set(set_id: str) -> bool:
    with _db.connect() as c:
        return c.execute("delete from eval_sets where id = ?", (set_id,)).rowcount > 0


# ---------- eval runs ----------

def create_eval_run(*, name: str, set_id: str, set_name: str, target_kind: str, target_name: str, judge_model: str | None, criteria: str | None, total: int,
                    created_by: str, worker: int) -> str:
    rid = new_id()
    sealed = protect.seal_text(criteria, subject=_WS, label="eval_runs.criteria")
    with _db.connect() as c:
        c.execute("insert into eval_runs (id, name, set_id, set_name, target_kind, target_name, judge_model, criteria, status, total, created_by, started_at, worker)"
                  " values (?,?,?,?,?,?,?,?, 'running', ?,?,?,?)", (rid, name, set_id, set_name, target_kind, target_name, judge_model, sealed, total, created_by, now_iso(), worker))
    return rid


def update_eval_run(run_id: str, **f: Any) -> None:
    """`error` can quote what the judge or the model said, so it is sealed (dropped when it cannot be)."""
    if f.get("error"):
        f["error"] = _seal_or_drop(f["error"], _WS, "eval_runs.error")
    sets = ", ".join(f"{k} = ?" for k in f)
    with _db.connect() as c:
        c.execute(f"update eval_runs set {sets} where id = ?", [*f.values(), run_id])


_RESULT_TEXT = ("input", "expected", "rubric", "output", "rationale", "error")


def save_result(run_id: str, row_id: str, pos: int, **f: Any) -> None:
    """One graded row. Every text cell is sealed for the workspace; a cell that cannot be sealed is dropped, the scores and timings stay."""
    for col in _RESULT_TEXT:
        if f.get(col):
            f[col] = _seal_or_drop(f[col], _WS, f"eval_results.{col}")
            if col == "input" and f[col] is None:
                f[col] = ""  # the column is NOT NULL: a dropped question is stored as empty
    cols = ["run_id", "row_id", "pos", *f.keys()]
    with _db.connect() as c:
        c.execute(f"insert or replace into eval_results ({', '.join(cols)}) values ({', '.join('?' * len(cols))})", [run_id, row_id, pos, *f.values()])
        c.execute("update eval_runs set done = (select count(*) from eval_results where run_id = ?) where id = ?", (run_id, run_id))


def _eval_run(c: sqlite3.Connection, r: sqlite3.Row) -> dict[str, Any]:
    s = c.execute("select avg(score) mean, avg(case when passed is null then null else passed end) pr, avg(latency_ms) lat, sum(input_tokens) i, sum(output_tokens) o"
                  " from eval_results where run_id = ?", (r["id"],)).fetchone()
    rd = protect.Reader(_WS)
    out = {"id": r["id"], "name": r["name"], "set_id": r["set_id"], "set_name": r["set_name"], "target": {"kind": r["target_kind"], "name": r["target_name"]},
           "judge_model": r["judge_model"], "criteria": rd.text(r["criteria"], "eval_runs.criteria"), "status": r["status"], "error": rd.text(r["error"], "eval_runs.error"),
           "progress": {"done": r["done"], "total": r["total"]},
           "summary": {"mean_score": round(s["mean"], 3) if s["mean"] is not None else None, "pass_rate": round(s["pr"], 3) if s["pr"] is not None else None,
                       "avg_latency_ms": round(s["lat"]) if s["lat"] is not None else None, "input_tokens": s["i"] or 0, "output_tokens": s["o"] or 0},
           "mlflow": {"experiment_id": r["experiment_id"], "run_id": r["mlflow_run_id"]}, "created_by": r["created_by"], "started_at": r["started_at"], "finished_at": r["finished_at"]}
    if rd.refused:
        out["content_locked"] = True
    return out


def list_eval_runs(set_id: str | None = None, target: str | None = None, limit: int = 200, after: tuple[str, list[Any]] | None = None,
                   keep: Callable[[sqlite3.Row], bool] | None = None) -> list[dict[str, Any]]:
    """Newest first by (started_at, id), at most `limit` runs. `keep` decides from the raw row whether the caller may see a run and is applied before the limit, so a page
    is never short because runs were hidden; `after` is a keyset resume clause (app.pagination.sql_after over started_at, id)."""
    where, args = [], []
    if set_id:
        where.append("set_id = ?")
        args.append(set_id)
    if target:
        where.append("(target_name = ? or target_kind || ':' || target_name = ?)")
        args += [target, target]
    if after is not None and after[0]:
        where.append(after[0])
        args += after[1]
    out: list[dict[str, Any]] = []
    with _db.connect() as c:
        for r in c.execute(f"select * from eval_runs {'where ' + ' and '.join(where) if where else ''} order by started_at desc, id desc", args):
            if keep is None or keep(r):
                out.append(_eval_run(c, r))
                if len(out) >= limit:
                    break
    return out


def get_eval_run(run_id: str) -> dict[str, Any] | None:
    with _db.connect() as c:
        r = c.execute("select * from eval_runs where id = ?", (run_id,)).fetchone()
        return _eval_run(c, r) if r else None


def eval_results(run_id: str) -> list[dict[str, Any]]:
    with _db.connect() as c:
        raw = c.execute("select * from eval_results where run_id = ? order by pos", (run_id,)).fetchall()
    rd = protect.Reader(_WS)
    out = []
    for r in raw:
        d = dict(r)
        d.pop("run_id"), d.pop("pos")
        d["passed"] = None if d["passed"] is None else bool(d["passed"])
        for col in _RESULT_TEXT:
            d[col] = rd.text(d[col], f"eval_results.{col}")
        out.append(d)
    if rd.refused:
        for d in out:
            d["content_locked"] = True
    return out


def delete_eval_run(run_id: str) -> bool:
    with _db.connect() as c:
        return c.execute("delete from eval_runs where id = ?", (run_id,)).rowcount > 0


# ---------- retention (the purge job, app/ai/governance/purge.py) ----------
# `only` and `skip` select rows by agent name (for evaluation runs, by the agent they test); None for `only` means every agent. Runs that are still going are never purged.

def _eval_scope(only: Collection[str] | None, skip: Collection[str]) -> tuple[str, list[str]]:
    sql, args = "", []
    if only is not None:
        sql += f" and target_kind = 'agent' and target_name in ({retention.placeholders(len(only))})"
        args += list(only)
    if skip:
        sql += f" and not (target_kind = 'agent' and target_name in ({retention.placeholders(len(skip))}))"
        args += list(skip)
    return sql, args


def count_expired_runs(cutoff: str, only: Collection[str] | None = None, skip: Collection[str] = ()) -> int:
    scope, args = retention.scope_clause("agent", only, skip)
    with _db.connect() as c:
        return c.execute(f"select count(*) from runs where status != 'running' and started_at < ?{scope}", [cutoff, *args]).fetchone()[0]


def delete_expired_runs(cutoff: str, limit: int, only: Collection[str] | None = None, skip: Collection[str] = ()) -> int:
    """Delete up to `limit` finished runs with their steps, oldest first, in one transaction. Sealed rows go like any other."""
    scope, args = retention.scope_clause("agent", only, skip)
    with _db.connect() as c:
        ids = [r["run_id"] for r in c.execute(f"select run_id from runs where status != 'running' and started_at < ?{scope} order by started_at limit ?", [cutoff, *args, limit])]
        if ids:
            marks = retention.placeholders(len(ids))
            c.execute(f"delete from run_steps where run_id in ({marks})", ids)
            c.execute(f"delete from runs where run_id in ({marks})", ids)
    return len(ids)


def count_expired_conversations(cutoff: str, only: Collection[str] | None = None, skip: Collection[str] = ()) -> int:
    scope, args = retention.scope_clause("agent", only, skip)
    with _db.connect() as c:
        return c.execute(f"select count(*) from conversations where updated_at < ?{scope}", [cutoff, *args]).fetchone()[0]


def delete_expired_conversations(cutoff: str, limit: int, only: Collection[str] | None = None, skip: Collection[str] = ()) -> int:
    """Delete up to `limit` agent conversations with their messages, oldest first, in one transaction."""
    scope, args = retention.scope_clause("agent", only, skip)
    with _db.connect() as c:
        ids = [r["id"] for r in c.execute(f"select id from conversations where updated_at < ?{scope} order by updated_at limit ?", [cutoff, *args, limit])]
        if ids:
            marks = retention.placeholders(len(ids))
            c.execute(f"delete from conv_messages where conversation_id in ({marks})", ids)
            c.execute(f"delete from conversations where id in ({marks})", ids)
    return len(ids)


def count_expired_eval_runs(cutoff: str, only: Collection[str] | None = None, skip: Collection[str] = ()) -> int:
    scope, args = _eval_scope(only, skip)
    with _db.connect() as c:
        return c.execute(f"select count(*) from eval_runs where status != 'running' and started_at < ?{scope}", [cutoff, *args]).fetchone()[0]


def delete_expired_eval_runs(cutoff: str, limit: int, only: Collection[str] | None = None, skip: Collection[str] = ()) -> int:
    """Delete up to `limit` finished evaluation runs with their per-row results, oldest first, in one transaction."""
    scope, args = _eval_scope(only, skip)
    with _db.connect() as c:
        ids = [r["id"] for r in c.execute(f"select id from eval_runs where status != 'running' and started_at < ?{scope} order by started_at limit ?", [cutoff, *args, limit])]
        if ids:
            marks = retention.placeholders(len(ids))
            c.execute(f"delete from eval_results where run_id in ({marks})", ids)
            c.execute(f"delete from eval_runs where id in ({marks})", ids)
    return len(ids)


def fail_stale_eval_runs(alive) -> None:
    with _db.connect() as c:
        for r in c.execute("select id, worker from eval_runs where status = 'running'").fetchall():
            if not alive(r["worker"]):
                c.execute("update eval_runs set status = 'error', error = ?, finished_at = ? where id = ?",
                          (_seal_or_drop(STALE_RUN_ERROR, _WS, "eval_runs.error"), now_iso(), r["id"]))


# ---------- sealing of existing rows, the verifier's scan, legal access ----------

@dataclass(frozen=True)
class _Spec:
    """One table with sealed columns. `source` is the FROM clause (the table is `t`); `owner` names the owner id and username columns, None for workspace content."""
    table: str
    keys: tuple[str, ...]
    cols: tuple[str, ...]
    source: str
    owner: tuple[str, str] | None
    stamp_owner: bool = False


_RUNS = _Spec("runs", ("run_id",), ("input", "output_text", "output_json", "error"), "runs t", ("t.owner_id", "t.principal"), True)
_STEPS = _Spec("run_steps", ("run_id", "idx"), ("args", "result", "text"), "run_steps t join runs p on p.run_id = t.run_id", ("p.owner_id", "p.principal"))
_CONVS = _Spec("conversations", ("id",), ("title",), "conversations t", ("t.owner_id", "t.principal"), True)
_MSGS = _Spec("conv_messages", ("id",), ("content",), "conv_messages t join conversations p on p.id = t.conversation_id", ("p.owner_id", "p.principal"))
_ROWS = _Spec("eval_rows", ("id",), ("input", "expected", "rubric"), "eval_rows t", None)
_RESULTS = _Spec("eval_results", ("run_id", "row_id"), _RESULT_TEXT, "eval_results t", None)
_EVAL_RUNS = _Spec("eval_runs", ("id",), ("criteria", "error"), "eval_runs t", None)
_GROUPS: dict[str, tuple[str, tuple[_Spec, ...]]] = {
    "agent_runs": ("Agent runs and steps", (_RUNS, _STEPS)),
    "agent_conversations": ("Agent conversations (memory)", (_CONVS, _MSGS)),
    "agent_evals": ("Evaluation sets, rows and results", (_ROWS, _RESULTS, _EVAL_RUNS)),
}


def _resealed(value: str | None, subject: str, label: str) -> str | None:
    """The token that should replace `value`, or None when it is empty or already sealed under the current data key. Only under `authz.system`."""
    if value is None or value == "":
        return None
    if aiprotect.is_sealed(value):
        if aiprotect.token_version(value) == aiprotect.current_version():
            return None
        value = aiprotect.open(value, subject=subject, label=label)
    return aiprotect.seal(value, subject=subject, label=label)


def _reseal_table(spec: _Spec, limit: int, last: list[Any] | None) -> tuple[int, list[Any] | None, bool]:
    """Seals or re-seals up to `limit` rows after the key `last` in one transaction: (rows scanned, key of the last one, table finished)."""
    keys = ", ".join(f"t.{k}" for k in spec.keys)
    after = f"where ({keys}) > ({', '.join('?' * len(spec.keys))})" if last else ""
    owner_cols = f", {spec.owner[0]}, {spec.owner[1]}" if spec.owner else ""
    sql = f"select {keys}, {', '.join(f't.{c}' for c in spec.cols)}{owner_cols} from {spec.source} {after} order by {keys} limit ?"
    n_keys, n_cols = len(spec.keys), len(spec.cols)
    cache: dict[str, str] = {}
    with _db.connect() as c:
        rows = c.execute(sql, [*(last or []), limit]).fetchall()
        for r in rows:
            key = [r[i] for i in range(n_keys)]
            owner = None
            if spec.owner:
                owner = r[n_keys + n_cols] or protect.owner_id_of(r[n_keys + n_cols + 1], cache)
            subject = protect.subject_of(owner) if owner else _WS
            changes: dict[str, str] = {}
            for i, col in enumerate(spec.cols):
                try:
                    token = _resealed(r[n_keys + i], subject, f"{spec.table}.{col}")
                except aiprotect.AiProtectError as e:
                    if not (isinstance(e, (aiprotect.Erased, aiprotect.Corrupt)) or (isinstance(e, aiprotect.KeyringError) and e.status == KEY_MISSING_STATUS)):
                        raise  # a key provider that is down fails the job, it is not a property of one row
                    log.warning("%s.%s of %s cannot be opened (%s): left as it is", spec.table, col, key, e.code)
                    continue
                if token is not None:
                    changes[col] = token
            if spec.stamp_owner and owner and not r[n_keys + n_cols]:
                changes["owner_id"] = owner
            if changes:
                c.execute(f"update {spec.table} set {', '.join(f'{k} = ?' for k in changes)} where {' and '.join(f'{k} = ?' for k in spec.keys)}", [*changes.values(), *key])
    return len(rows), ([r[i] for i in range(n_keys)] if rows else last), len(rows) < limit


def _reseal_group(specs: tuple[_Spec, ...], limit: int, cursor: str | None) -> tuple[int, str | None]:
    """`cursor` is `[table index, last key]` as JSON; None starts at the first table. Returns (rows scanned, next cursor; None when every table is done)."""
    index, last = (0, None) if cursor is None else json.loads(cursor)
    with authz.system(RESEAL_REASON):
        while index < len(specs):
            n, last, finished = _reseal_table(specs[index], limit, last)
            if finished:
                index, last = index + 1, None
            if n or index >= len(specs):
                break
    if index >= len(specs):
        _compact()
    return n, (None if index >= len(specs) else json.dumps([index, last]))


def _compact() -> None:
    """Rows that were rewritten leave their old (plain) bytes in free pages and in the write-ahead log until they are overwritten; truncating the log and vacuuming the
    file once a target is fully sealed removes them. Best effort: a busy database is compacted by the next run."""
    try:
        conn = sqlite3.connect(_db.path, timeout=COMPACT_TIMEOUT_SECONDS)
        try:
            conn.execute("pragma wal_checkpoint(truncate)")
            conn.execute("vacuum")
        finally:
            conn.close()
    except sqlite3.Error:
        log.warning("could not compact the agents database after sealing: it was busy", exc_info=True)


def _plain_sql(col: str) -> str:
    return f"({col} is not null and {col} != '' and {col} not like '{aiprotect.SEALED_PREFIX}%')"


def _count_group(specs: tuple[_Spec, ...]) -> tuple[int, int]:
    sealed = plain = 0
    with _db.connect() as c:
        for s in specs:
            any_plain = " or ".join(_plain_sql(col) for col in s.cols)
            any_sealed = " or ".join(f"{col} like '{aiprotect.SEALED_PREFIX}%'" for col in s.cols)
            plain += c.execute(f"select count(*) from {s.table} where {any_plain}").fetchone()[0]
            sealed += c.execute(f"select count(*) from {s.table} where not ({any_plain}) and ({any_sealed})").fetchone()[0]
    return sealed, plain


def _versions_group(specs: tuple[_Spec, ...]) -> dict[int, int]:
    out: dict[int, int] = {}
    prefix = len(aiprotect.SEALED_PREFIX) + 1
    with _db.connect() as c:
        for s in specs:
            for col in s.cols:
                for v, n in c.execute(f"select cast(substr({col}, {prefix}, instr(substr({col}, {prefix}), '.') - 1) as integer), count(*) from {s.table}"
                                      f" where {col} like '{aiprotect.SEALED_PREFIX}%' group by 1"):
                    out[v] = out.get(v, 0) + n
    return out


def _scan_group(specs: tuple[_Spec, ...], marker: str) -> list[str]:
    """`table.column` of every column of these tables that still holds `marker` in clear."""
    pattern = "%" + marker.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    found = []
    with _db.connect() as c:
        for s in specs:
            for col in s.cols:
                if c.execute(f"select 1 from {s.table} where {col} like ? escape '\\' limit 1", (pattern,)).fetchone():
                    found.append(f"{s.table}.{col}")
    return found


def _register_targets() -> None:
    for name, (label, specs) in _GROUPS.items():
        aiprotect.register_target(aiprotect.Target(
            name=name, label=label, count=lambda s=specs: _count_group(s), reseal_batch=lambda limit, cursor, s=specs: _reseal_group(s, limit, cursor),
            plaintext_scan=lambda marker, s=specs: _scan_group(s, marker), version_counts=lambda s=specs: _versions_group(s)))


_register_targets()


def _owned(owner_id: str) -> tuple[str, list[str]]:
    """WHERE clause of the runs or conversations of one person: by owner id, or by username for rows not yet stamped with one."""
    try:
        username = settings_store.get_principal(owner_id)["username"]
    except settings_store.StoreError:
        username = ""
    return "(owner_id = ? or (owner_id is null and principal = ?))", [owner_id, username]


def _legal_page(table: str, order: str, owner_id: str, limit: int, cursor: str | None, columns: str) -> tuple[list[Any], str | None]:
    where, args = _owned(owner_id)
    if cursor:
        stamp, key = json.loads(cursor)
        where += f" and ({order}, id_) < (?, ?)"
        args += [stamp, key]
    with _db.connect() as c:
        rows = c.execute(f"select {columns} from {table} where {where} order by {order} desc, id_ desc limit ?", [*args, limit + 1]).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    return rows, json.dumps([rows[-1][order], rows[-1]["id_"]]) if more and rows else None


def _legal_runs(owner_id: str, limit: int, cursor: str | None) -> tuple[list[dict[str, Any]], str | None]:
    rows, nxt = _legal_page("runs", "started_at", owner_id, limit, cursor, "run_id id_, agent, input, started_at, status, owner_id, principal")
    rd = protect.Reader(protect.subject_of(owner_id))
    return [{"id": r["id_"], "agent": r["agent"], "status": r["status"], "started_at": r["started_at"],
             "title": (rd.text(r["input"], "runs.input") or "")[:LEGAL_TITLE_CHARS]} for r in rows], nxt


def _legal_run(owner_id: str, run_id: str) -> dict[str, Any] | None:
    run = get_run(run_id)
    return run if run is not None and run["owner_id"] == owner_id else None


def _legal_conversations(owner_id: str, limit: int, cursor: str | None) -> tuple[list[dict[str, Any]], str | None]:
    rows, nxt = _legal_page("conversations", "updated_at", owner_id, limit, cursor, "id id_, agent, title, updated_at, owner_id, principal")
    rd = protect.Reader(protect.subject_of(owner_id))
    return [{"id": r["id_"], "agent": r["agent"], "updated_at": r["updated_at"], "title": rd.text(r["title"], "conversations.title") or ""} for r in rows], nxt


def _legal_conversation(owner_id: str, cid: str) -> dict[str, Any] | None:
    conv = get_conversation(cid)
    return conv if conv is not None and conv["owner_id"] == owner_id else None


legal.register_reader("agent-run", _legal_runs, _legal_run)
legal.register_reader("agent-conversation", _legal_conversations, _legal_conversation)
