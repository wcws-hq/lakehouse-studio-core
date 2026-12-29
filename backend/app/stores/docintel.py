# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Document Intelligence state (SQLite, `data_dir("docintel")/docintel.sqlite`): projects, documents, the parse cache index, versioned configurations,
runs, review queues, training and calibration data, evaluation sets and runs, and batches.

Files (original documents, parsed models, page images, trained classifiers) live next to the database under `data_dir("docintel")`; the rows store paths
RELATIVE to that directory, so cloning or moving an environment keeps them valid. Every JSON column holds a record that carries its own `schema_version`
where the record has one (see `app.docintel.migrations`). This module is plain persistence: no permissions, no engines, no model calls.
"""
import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from app.agents.db import Db, dumps, loads, now_iso
from app.paths import data_dir

_SCHEMA = """
create table if not exists projects (
    id text primary key, name text not null unique, description text not null default '', settings text not null default '{}',
    created_by text not null default '', created_at text not null, updated_at text not null);
create table if not exists documents (
    id text primary key, project_id text references projects(id) on delete cascade, filename text not null, mime text not null default '', size integer not null default 0,
    sha256 text not null default '', pages integer, language text, status text not null default 'stored', error text, source text not null default '{}',
    parse_hash text, blob_path text, encrypted integer not null default 0, metadata text not null default '{}', labels text not null default '[]',
    retention_until text, created_by text not null default '', created_at text not null);
create index if not exists documents_project on documents (project_id, created_at);
create index if not exists documents_sha on documents (sha256);
create table if not exists parses (
    parse_hash text primary key, file_sha256 text not null, parser text not null, parser_version text not null, ocr_engine text, options text not null default '{}',
    strategy text, pages integer not null default 0, language text, doc_path text, artifacts_dir text, encrypted integer not null default 0,
    redacted integer not null default 0, size_bytes integer not null default 0, stats text not null default '{}', warnings text not null default '[]',
    timings text not null default '{}', hits integer not null default 0, created_at text not null, last_used_at text not null);
create index if not exists parses_sha on parses (file_sha256);
create table if not exists configs (
    id text primary key, kind text not null, name text not null, description text not null default '', project_id text references projects(id) on delete cascade,
    created_by text not null default '', created_at text not null, updated_at text not null);
create unique index if not exists configs_name on configs (kind, ifnull(project_id, ''), name);
create table if not exists config_versions (
    config_id text not null references configs(id) on delete cascade, version text not null, seq integer not null, body text not null, changelog text not null default '',
    content_hash text not null, created_by text not null default '', created_at text not null, rolled_back_from text, primary key (config_id, version));
create unique index if not exists config_versions_seq on config_versions (config_id, seq);
create table if not exists runs (
    id text primary key, project_id text references projects(id) on delete cascade, document_id text, batch_id text, kind text not null, status text not null,
    progress text not null default '{}', parse_hash text, versions text not null default '{}', classification text, extraction text, decision text,
    review_item_ids text not null default '[]', usage text not null default '{}', cache text not null default '{}', error text, cache_key text, options text,
    created_by text not null default '', created_at text not null, started_at text, finished_at text, worker integer);
create index if not exists runs_project on runs (project_id, created_at);
create index if not exists runs_document on runs (document_id, created_at);
create index if not exists runs_cache on runs (cache_key);
create index if not exists runs_batch on runs (batch_id);
create table if not exists review_queues (
    id text primary key, project_id text not null references projects(id) on delete cascade, name text not null, description text not null default '', sla_hours integer,
    default_priority text not null default 'normal', assignees text not null default '[]', rr_cursor integer not null default 0, escalation_queue text,
    created_by text not null default '', created_at text not null, unique (project_id, name));
create table if not exists review_items (
    id text primary key, queue_id text not null references review_queues(id) on delete cascade, project_id text not null, document_id text, run_id text,
    status text not null default 'open', priority text not null default 'normal', assignee text, due_at text, reason text not null default '',
    proposed text not null default '{}', resolved text, version integer not null default 1, created_at text not null, updated_at text not null,
    resolved_at text, resolved_by text);
create index if not exists review_items_queue on review_items (queue_id, status, priority, created_at);
create index if not exists review_items_assignee on review_items (assignee, status);
create index if not exists review_items_run on review_items (run_id);
create index if not exists review_items_document on review_items (document_id);
create index if not exists review_items_project on review_items (project_id, status);
create table if not exists review_actions (
    id text primary key, item_id text not null references review_items(id) on delete cascade, actor text not null, action text not null,
    payload text not null default '{}', created_at text not null);
create index if not exists review_actions_item on review_actions (item_id, created_at);
create table if not exists training_examples (
    id text primary key, project_id text not null, taxonomy_id text not null, document_id text, labels text not null, text text not null, text_hash text not null,
    source text not null default 'review', created_by text not null default '', created_at text not null);
create index if not exists training_taxonomy on training_examples (taxonomy_id, created_at);
create unique index if not exists training_unique on training_examples (taxonomy_id, text_hash);
create index if not exists training_document on training_examples (document_id);
create table if not exists field_feedback (
    id text primary key, project_id text not null, schema_id text not null, schema_version text, field text not null, document_id text, run_id text,
    predicted text, corrected text, confidence real, correct integer not null, created_at text not null);
create index if not exists feedback_schema on field_feedback (schema_id, field);
create index if not exists feedback_document on field_feedback (document_id);
create table if not exists classifier_models (
    id text primary key, taxonomy_id text not null, taxonomy_version text, version integer not null, algorithm text not null, labels text not null, n_examples integer not null,
    metrics text not null default '{}', reference text not null default '{}', active integer not null default 0, path text, created_by text not null default '',
    created_at text not null, unique (taxonomy_id, version));
create table if not exists calibrators (
    schema_id text not null, field text not null, n integer not null, params text not null, created_at text not null, primary key (schema_id, field));
create table if not exists label_log (
    id integer primary key autoincrement, taxonomy_id text not null, run_id text, top_label text, confidence real, engine text, created_at text not null);
create index if not exists label_log_taxonomy on label_log (taxonomy_id, created_at);
create table if not exists eval_sets (
    id text primary key, project_id text not null references projects(id) on delete cascade, name text not null, description text not null default '',
    schema_ref text, taxonomy_ref text, thresholds text not null default '{}', auto integer not null default 0, created_by text not null default '',
    created_at text not null, updated_at text not null, unique (project_id, name));
create table if not exists eval_examples (
    id integer primary key autoincrement, set_id text not null references eval_sets(id) on delete cascade, document_id text not null,
    expected_fields text not null default '{}', expected_labels text not null default '[]', notes text not null default '', unique (set_id, document_id));
create table if not exists eval_runs (
    id text primary key, set_id text not null references eval_sets(id) on delete cascade, project_id text not null, name text not null default '', status text not null,
    progress text not null default '{}', config text not null default '{}', versions text not null default '{}', metrics text not null default '{}',
    examples text not null default '[]', gate text, mlflow text, error text, created_by text not null default '', created_at text not null, finished_at text, worker integer);
create index if not exists eval_runs_set on eval_runs (set_id, created_at);
create index if not exists eval_examples_document on eval_examples (document_id);
create table if not exists batches (
    id text primary key, project_id text not null references projects(id) on delete cascade, name text not null default '', status text not null, source text not null,
    options text not null default '{}', concurrency integer not null default 2, rate_per_minute integer, max_attempts integer not null default 3, max_items integer,
    stop_on_error_rate real, auto_resume integer not null default 1, usage text not null default '{}', error text, created_by text not null default '',
    created_at text not null, started_at text, finished_at text, worker integer);
create index if not exists batches_project on batches (project_id, created_at);
create table if not exists batch_items (
    id integer primary key autoincrement, batch_id text not null references batches(id) on delete cascade, ref text not null, status text not null default 'pending',
    document_id text, run_id text, attempts integer not null default 0, error text, started_at text, finished_at text, unique (batch_id, ref));
create index if not exists batch_items_status on batch_items (batch_id, status);
"""

_db = Db("docintel", "docintel.sqlite", _SCHEMA)


class NotFound(LookupError):
    """The record does not exist."""


class Conflict(Exception):
    """A unique name is taken, or an optimistic-concurrency check failed (`stale` is True then)."""

    def __init__(self, message: str, stale: bool = False) -> None:
        super().__init__(message)
        self.stale = stale


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def root() -> Path:
    """The directory that holds blobs, parse artifacts and classifier files. Stored paths are relative to it."""
    return data_dir("docintel")


def abs_path(rel: str | None) -> Path | None:
    """A stored relative path as an absolute one, refusing anything that would leave `root()`."""
    if not rel:
        return None
    base = root().resolve()
    p = (base / rel).resolve()
    if base != p and base not in p.parents:
        raise ValueError("stored path escapes the Document Intelligence directory")
    return p


# ---------------------------------------------------------------- row helpers

_JSON_COLS = {
    "settings", "source", "error", "metadata", "labels", "options", "stats", "warnings", "timings", "progress", "versions", "classification", "extraction", "decision",
    "review_item_ids", "usage", "cache", "assignees", "proposed", "resolved", "payload", "predicted", "corrected", "metrics", "reference", "params", "schema_ref",
    "taxonomy_ref", "thresholds", "expected_fields", "expected_labels", "config", "examples", "gate", "mlflow", "recipients",
}
_BOOL_COLS = {"encrypted", "redacted", "active", "auto", "auto_resume", "correct"}
_DEFAULTS: dict[str, Any] = {"settings": {}, "source": {}, "metadata": {}, "labels": [], "options": {}, "stats": {}, "warnings": [], "timings": {}, "progress": {}, "versions": {},
                             "review_item_ids": [], "usage": {}, "cache": {}, "assignees": [], "proposed": {}, "payload": {}, "metrics": {}, "reference": {}, "params": {},
                             "thresholds": {}, "expected_fields": {}, "expected_labels": [], "config": {}, "examples": []}


def _row(r: sqlite3.Row | None) -> dict[str, Any] | None:
    if r is None:
        return None
    d: dict[str, Any] = {}
    for k in r.keys():
        v = r[k]
        if k == "source" and isinstance(v, str) and not v.startswith("{"):
            pass  # training examples keep a plain word here (review, import); documents and batches keep JSON
        elif k in _JSON_COLS:
            v = loads(v, _DEFAULTS.get(k))
        elif k in _BOOL_COLS and v is not None:
            v = bool(v)
        d[k] = v
    return d


def _rows(rs: Iterable[sqlite3.Row]) -> list[dict[str, Any]]:
    return [_row(r) for r in rs]  # type: ignore[misc]


def _enc(v: Any) -> Any:
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (dict, list)):
        return dumps(v)
    return v


def _insert(c: sqlite3.Connection, table: str, **cols: Any) -> None:
    keys = list(cols)
    c.execute(f"insert into {table} ({', '.join(keys)}) values ({', '.join('?' for _ in keys)})", [_enc(cols[k]) for k in keys])


def _update(c: sqlite3.Connection, table: str, where: str, args: tuple[Any, ...], **cols: Any) -> int:
    if not cols:
        return 0
    sets = ", ".join(f"{k} = ?" for k in cols)
    return c.execute(f"update {table} set {sets} where {where}", [*(_enc(v) for v in cols.values()), *args]).rowcount


def _page(limit: int, offset: int) -> tuple[int, int]:
    return max(1, min(int(limit), 500)), max(0, int(offset))


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


# ================================================================ projects

def create_project(name: str, description: str, settings: dict[str, Any], user: str) -> dict[str, Any]:
    pid, now = new_id("prj"), now_iso()
    try:
        with _db.connect() as c:
            _insert(c, "projects", id=pid, name=name, description=description, settings=settings, created_by=user, created_at=now, updated_at=now)
    except sqlite3.IntegrityError as e:
        raise Conflict(f"A project named '{name}' already exists") from e
    return get_project(pid)  # type: ignore[return-value]


def get_project(project_id: str) -> dict[str, Any] | None:
    with _db.connect() as c:
        return _row(c.execute("select * from projects where id = ?", (project_id,)).fetchone())


def find_project(ref: str) -> dict[str, Any] | None:
    """By id or by exact name."""
    with _db.connect() as c:
        return _row(c.execute("select * from projects where id = ? or name = ? limit 1", (ref, ref)).fetchone())


def list_projects() -> list[dict[str, Any]]:
    with _db.connect() as c:
        return _rows(c.execute("select * from projects order by name"))


def update_project(project_id: str, **cols: Any) -> dict[str, Any]:
    cols["updated_at"] = now_iso()
    try:
        with _db.connect() as c:
            n = _update(c, "projects", "id = ?", (project_id,), **cols)
    except sqlite3.IntegrityError as e:
        raise Conflict("A project with that name already exists") from e
    if not n:
        raise NotFound(f"project {project_id} does not exist")
    return get_project(project_id)  # type: ignore[return-value]


def delete_project(project_id: str) -> None:
    """Deletes the project and, by cascade, its documents, configurations, runs, queues, evaluations and batches rows. Files are removed by the caller first."""
    with _db.connect() as c:
        for t in ("training_examples", "field_feedback"):
            c.execute(f"delete from {t} where project_id = ?", (project_id,))
        if not c.execute("delete from projects where id = ?", (project_id,)).rowcount:
            raise NotFound(f"project {project_id} does not exist")


def project_counts(project_id: str) -> dict[str, int]:
    with _db.connect() as c:
        one = lambda sql: c.execute(sql, (project_id,)).fetchone()[0]  # noqa: E731
        return {
            "documents": one("select count(*) from documents where project_id = ? and status != 'purged'"),
            "schemas": one("select count(*) from configs where project_id = ? and kind = 'schema'"),
            "taxonomies": one("select count(*) from configs where project_id = ? and kind = 'taxonomy'"),
            "policies": one("select count(*) from configs where project_id = ? and kind = 'policy'"),
            "queues": one("select count(*) from review_queues where project_id = ?"),
            "runs": one("select count(*) from runs where project_id = ?"),
            "open_reviews": one("select count(*) from review_items where project_id = ? and status in ('open','in_review','escalated')"),
            "eval_sets": one("select count(*) from eval_sets where project_id = ?"),
            "batches": one("select count(*) from batches where project_id = ?"),
        }


# ================================================================ documents

def create_document(**cols: Any) -> dict[str, Any]:
    did = cols.pop("id", None) or new_id("doc")
    cols.setdefault("created_at", now_iso())
    with _db.connect() as c:
        _insert(c, "documents", id=did, **cols)
    return get_document(did)  # type: ignore[return-value]


def get_document(document_id: str) -> dict[str, Any] | None:
    with _db.connect() as c:
        return _row(c.execute("select * from documents where id = ?", (document_id,)).fetchone())


_LATEST_RUN = "(select r.id from runs r where r.document_id = documents.id and r.kind = 'process' order by r.created_at desc, r.id desc limit 1)"


def list_documents(project_id: str | None = None, *, q: str | None = None, status: str | None = None, language: str | None = None, sha256: str | None = None,
                   label: str | None = None, needs_review: bool | None = None, outcome: str | None = None, limit: int = 50,
                   offset: int = 0, after: tuple[str, list[Any]] | None = None) -> tuple[list[dict[str, Any]], int]:
    """`needs_review` and `outcome` filter on the document's newest `process` run (status needs_review; decision outcome)."""
    where, args = ["1=1"], []
    if project_id:
        where.append("project_id = ?")
        args.append(project_id)
    if q:
        where.append("filename like ? escape '\\'")
        args.append(_like(q))
    if status:
        where.append("status = ?")
        args.append(status)
    if language:
        where.append("language = ?")
        args.append(language)
    if sha256:
        where.append("sha256 = ?")
        args.append(sha256)
    if label:
        where.append("labels like ? escape '\\'")
        args.append(_like(json.dumps(label)[1:-1]))
    if needs_review is not None:
        where.append(f"{'' if needs_review else 'not '}exists (select 1 from runs r where r.id = {_LATEST_RUN} and r.status = 'needs_review')")
    if outcome:
        where.append(f"(select json_extract(r.decision, '$.outcome') from runs r where r.id = {_LATEST_RUN}) = ?")
        args.append(outcome)
    limit, offset = _page(limit, offset)
    w = " and ".join(where)
    resume = f" and {after[0]}" if after else ""  # the keyset clause of a page_token: it narrows the page, never the total
    with _db.connect() as c:
        total = c.execute(f"select count(*) from documents where {w}", args).fetchone()[0]
        rows = _rows(c.execute(f"select * from documents where {w}{resume} order by created_at desc, id limit ? offset ?", [*args, *(after[1] if after else ()), limit, offset]))
    return rows, total


def latest_process_runs(document_ids: list[str]) -> dict[str, dict[str, Any]]:
    """The newest `process` run of each document, reduced to what a list shows (top label, confidences, outcome, review item)."""
    if not document_ids:
        return {}
    marks = ",".join("?" for _ in document_ids)
    with _db.connect() as c:
        rows = c.execute("select document_id, id, status, finished_at, json_extract(classification, '$.labels[0].label') label, json_extract(classification, '$.labels[0].confidence') lc, "
                         "json_extract(extraction, '$.overall_confidence') conf, json_extract(decision, '$.outcome') outcome, review_item_ids from runs "
                         f"where kind = 'process' and document_id in ({marks}) order by created_at, id", document_ids).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for r in rows:  # ascending, so the last row of a document is its newest run
            items = loads(r["review_item_ids"], [])
            queue = None
            if items:
                q = c.execute("select queue_id from review_items where id = ?", (items[0],)).fetchone()
                queue = q["queue_id"] if q else None
            out[r["document_id"]] = {"run_id": r["id"], "status": r["status"], "label": r["label"], "label_confidence": r["lc"], "confidence": r["conf"], "outcome": r["outcome"],
                                     "queue_id": queue, "review_item_id": items[0] if items else None, "needs_review": r["status"] == "needs_review", "finished_at": r["finished_at"]}
        return out


def update_document(document_id: str, **cols: Any) -> dict[str, Any]:
    with _db.connect() as c:
        if not _update(c, "documents", "id = ?", (document_id,), **cols) and not c.execute("select 1 from documents where id = ?", (document_id,)).fetchone():
            raise NotFound(f"document {document_id} does not exist")
    return get_document(document_id)  # type: ignore[return-value]


def delete_document(document_id: str) -> None:
    with _db.connect() as c:
        c.execute("delete from documents where id = ?", (document_id,))


def blob_referenced(sha256: str, exclude_document: str | None = None) -> bool:
    """Whether another live document row points at the same content-addressed blob."""
    with _db.connect() as c:
        return bool(c.execute("select 1 from documents where sha256 = ? and blob_path is not null and id != ? limit 1", (sha256, exclude_document or "")).fetchone())


def expired_documents(now: str, project_id: str | None = None) -> list[dict[str, Any]]:
    with _db.connect() as c:
        sql, args = "select * from documents where retention_until is not null and retention_until <= ? and status != 'purged'", [now]
        if project_id:
            sql, args = sql + " and project_id = ?", [*args, project_id]
        return _rows(c.execute(sql, args))


# ================================================================ parse cache

def get_parse(parse_hash: str) -> dict[str, Any] | None:
    with _db.connect() as c:
        return _row(c.execute("select * from parses where parse_hash = ?", (parse_hash,)).fetchone())


def put_parse(**cols: Any) -> None:
    now = now_iso()
    cols.setdefault("created_at", now)
    cols.setdefault("last_used_at", now)
    keys = list(cols)
    with _db.connect() as c:
        c.execute(f"insert or replace into parses ({', '.join(keys)}) values ({', '.join('?' for _ in keys)})", [_enc(cols[k]) for k in keys])


def touch_parse(parse_hash: str) -> None:
    with _db.connect() as c:
        c.execute("update parses set hits = hits + 1, last_used_at = ? where parse_hash = ?", (now_iso(), parse_hash))


def parses_of_sha(file_sha256: str) -> list[dict[str, Any]]:
    with _db.connect() as c:
        return _rows(c.execute("select * from parses where file_sha256 = ? order by created_at desc", (file_sha256,)))


def delete_parse(parse_hash: str) -> None:
    with _db.connect() as c:
        c.execute("delete from parses where parse_hash = ?", (parse_hash,))


def parse_cache_stats() -> dict[str, Any]:
    with _db.connect() as c:
        r = c.execute("select count(*) n, coalesce(sum(hits), 0) hits, coalesce(sum(size_bytes), 0) bytes from parses").fetchone()
    return {"entries": r["n"], "hits": r["hits"], "bytes": r["bytes"]}


# ================================================================ configurations (schemas, taxonomies, policies)

def create_config(kind: str, name: str, description: str, project_id: str | None, user: str, body: dict[str, Any], content_hash: str, changelog: str) -> dict[str, Any]:
    cid, now = new_id("cfg"), now_iso()
    try:
        with _db.connect() as c:
            _insert(c, "configs", id=cid, kind=kind, name=name, description=description, project_id=project_id, created_by=user, created_at=now, updated_at=now)
            _insert(c, "config_versions", config_id=cid, version="1.0.0", seq=1, body=body, changelog=changelog, content_hash=content_hash, created_by=user, created_at=now)
    except sqlite3.IntegrityError as e:
        raise Conflict(f"A {kind} named '{name}' already exists in this project") from e
    return get_config(cid)  # type: ignore[return-value]


def _config(c: sqlite3.Connection, r: sqlite3.Row | None) -> dict[str, Any] | None:
    d = _row(r)
    if d is None:
        return None
    last = c.execute("select version, seq, changelog, content_hash, created_by, created_at, rolled_back_from from config_versions where config_id = ? order by seq desc limit 1", (d["id"],)).fetchone()
    d["latest"] = dict(last) if last else None
    d["version_count"] = c.execute("select count(*) from config_versions where config_id = ?", (d["id"],)).fetchone()[0]
    return d


def get_config(config_id: str) -> dict[str, Any] | None:
    with _db.connect() as c:
        return _config(c, c.execute("select * from configs where id = ?", (config_id,)).fetchone())


def find_config(kind: str, name: str, project_id: str | None) -> dict[str, Any] | None:
    with _db.connect() as c:
        return _config(c, c.execute("select * from configs where kind = ? and name = ? and ifnull(project_id, '') = ifnull(?, '')", (kind, name, project_id)).fetchone())


def project_children(project_id: str) -> list[tuple[str, str]]:
    """(kind, id) of the project's own configurations (schema, taxonomy, policy) and review queues (queue)."""
    with _db.connect() as c:
        return [(r["kind"], r["id"]) for r in c.execute("select kind, id from configs where project_id = ?", (project_id,))] \
            + [("queue", r["id"]) for r in c.execute("select id from review_queues where project_id = ?", (project_id,))]


def list_configs(kind: str | None = None, project_id: str | None = None, q: str | None = None, include_shared: bool = True, limit: int = 100, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
    """With `project_id`, the project's configurations and (with `include_shared`) the workspace-level ones that have no project."""
    where, args = ["1=1"], []
    if kind:
        where.append("kind = ?")
        args.append(kind)
    if project_id:
        where.append("(project_id = ?" + (" or project_id is null)" if include_shared else ")"))
        args.append(project_id)
    if q:
        where.append("name like ? escape '\\'")
        args.append(_like(q))
    limit, offset = _page(limit, offset)
    w = " and ".join(where)
    with _db.connect() as c:
        total = c.execute(f"select count(*) from configs where {w}", args).fetchone()[0]
        rows = [_config(c, r) for r in c.execute(f"select * from configs where {w} order by name, id limit ? offset ?", [*args, limit, offset])]
    return rows, total  # type: ignore[return-value]


def update_config_meta(config_id: str, **cols: Any) -> dict[str, Any]:
    cols["updated_at"] = now_iso()
    try:
        with _db.connect() as c:
            n = _update(c, "configs", "id = ?", (config_id,), **cols)
    except sqlite3.IntegrityError as e:
        raise Conflict("A configuration with that name already exists in this project") from e
    if not n:
        raise NotFound(f"configuration {config_id} does not exist")
    return get_config(config_id)  # type: ignore[return-value]


def add_version(config_id: str, version: str, body: dict[str, Any], content_hash: str, changelog: str, user: str, rolled_back_from: str | None = None) -> dict[str, Any]:
    """Appends an immutable version; `version` must not exist. Versions are never updated or deleted (only with the whole configuration)."""
    now = now_iso()
    try:
        with _db.connect() as c:
            seq = (c.execute("select coalesce(max(seq), 0) from config_versions where config_id = ?", (config_id,)).fetchone()[0]) + 1
            _insert(c, "config_versions", config_id=config_id, version=version, seq=seq, body=body, changelog=changelog, content_hash=content_hash, created_by=user,
                    created_at=now, rolled_back_from=rolled_back_from)
            c.execute("update configs set updated_at = ? where id = ?", (now, config_id))
    except sqlite3.IntegrityError as e:
        raise Conflict(f"version {version} already exists") from e
    return get_version(config_id, version)  # type: ignore[return-value]


def taxonomy_versions() -> list[dict[str, Any]]:
    """Every stored version of every taxonomy, with its body, for data migrations (`configs.migrate_unknown_labels`)."""
    with _db.connect() as c:
        rows = [dict(r) for r in c.execute("select v.config_id, v.version, v.body, v.changelog from config_versions v join configs g on g.id = v.config_id where g.kind = 'taxonomy'")]
    for d in rows:
        d["body"] = loads(d["body"], {})
    return rows


def rewrite_version(config_id: str, version: str, body: dict[str, Any], content_hash: str, changelog: str) -> None:
    """Replaces the stored body of a version: the one exception to immutable versions, used only by data migrations."""
    with _db.connect() as c:
        _update(c, "config_versions", "config_id = ? and version = ?", (config_id, version), body=body, content_hash=content_hash, changelog=changelog)


def get_version(config_id: str, version: str | None = None) -> dict[str, Any] | None:
    """One version with its body; None selects the latest."""
    with _db.connect() as c:
        if version in (None, "latest"):
            r = c.execute("select * from config_versions where config_id = ? order by seq desc limit 1", (config_id,)).fetchone()
        else:
            r = c.execute("select * from config_versions where config_id = ? and version = ?", (config_id, version)).fetchone()
        d = dict(r) if r else None
    if d:
        d["body"] = loads(d["body"], {})
    return d


def list_versions(config_id: str, with_body: bool = False) -> list[dict[str, Any]]:
    with _db.connect() as c:
        rows = [dict(r) for r in c.execute("select * from config_versions where config_id = ? order by seq desc", (config_id,))]
    for d in rows:
        d["body"] = loads(d["body"], {}) if with_body else None
    return rows


def delete_config(config_id: str) -> None:
    with _db.connect() as c:
        if not c.execute("delete from configs where id = ?", (config_id,)).rowcount:
            raise NotFound(f"configuration {config_id} does not exist")


# ================================================================ runs

def create_run(**cols: Any) -> dict[str, Any]:
    rid = cols.pop("id", None) or new_id("run")
    cols.setdefault("created_at", now_iso())
    with _db.connect() as c:
        _insert(c, "runs", id=rid, **cols)
    return get_run(rid)  # type: ignore[return-value]


def get_run(run_id: str) -> dict[str, Any] | None:
    with _db.connect() as c:
        return _row(c.execute("select * from runs where id = ?", (run_id,)).fetchone())


def update_run(run_id: str, **cols: Any) -> None:
    with _db.connect() as c:
        _update(c, "runs", "id = ?", (run_id,), **cols)


def list_runs(project_id: str | None = None, *, document_id: str | None = None, kind: str | None = None, status: str | None = None, batch_id: str | None = None,
              created_by: str | None = None, since: str | None = None, limit: int = 50, offset: int = 0, light: bool = True,
              after: tuple[str, list[Any]] | None = None) -> tuple[list[dict[str, Any]], int]:
    """`light` leaves out the classification, extraction and decision bodies (use `get_run` for them)."""
    where, args = ["1=1"], []
    for col, v in (("project_id", project_id), ("document_id", document_id), ("kind", kind), ("status", status), ("batch_id", batch_id), ("created_by", created_by)):
        if v:
            where.append(f"{col} = ?")
            args.append(v)
    if since:
        where.append("created_at >= ?")
        args.append(since)
    limit, offset = _page(limit, offset)
    w = " and ".join(where)
    resume = f" and {after[0]}" if after else ""
    cols = "id, project_id, document_id, batch_id, kind, status, progress, parse_hash, versions, review_item_ids, usage, cache, error, cache_key, created_by, created_at, started_at, finished_at" if light else "*"
    with _db.connect() as c:
        total = c.execute(f"select count(*) from runs where {w}", args).fetchone()[0]
        rows = _rows(c.execute(f"select {cols} from runs where {w}{resume} order by created_at desc, id limit ? offset ?", [*args, *(after[1] if after else ()), limit, offset]))
    return rows, total


def find_cached_run(cache_key: str) -> dict[str, Any] | None:
    with _db.connect() as c:
        return _row(c.execute("select * from runs where cache_key = ? and status in ('succeeded', 'needs_review') order by created_at desc limit 1", (cache_key,)).fetchone())


def mark_interrupted(worker: int) -> int:
    """Runs left queued or running by a process that no longer exists become failed with code `interrupted`."""
    err = {"code": "interrupted", "message": "The server restarted while this run was in progress", "details": {}, "retryable": True}
    with _db.connect() as c:
        return c.execute("update runs set status = 'failed', error = ?, finished_at = ? where status in ('queued', 'running') and (worker is null or worker != ?)",
                         (dumps(err), now_iso(), worker)).rowcount


def delete_runs_of_document(document_id: str) -> int:
    with _db.connect() as c:
        return c.execute("delete from runs where document_id = ?", (document_id,)).rowcount


# ================================================================ review queues and items

def create_queue(project_id: str, name: str, description: str, sla_hours: int | None, default_priority: str, assignees: list[str], escalation_queue: str | None, user: str) -> dict[str, Any]:
    qid = new_id("que")
    try:
        with _db.connect() as c:
            _insert(c, "review_queues", id=qid, project_id=project_id, name=name, description=description, sla_hours=sla_hours, default_priority=default_priority,
                    assignees=assignees, escalation_queue=escalation_queue, created_by=user, created_at=now_iso())
    except sqlite3.IntegrityError as e:
        raise Conflict(f"A queue named '{name}' already exists in this project") from e
    return get_queue(qid)  # type: ignore[return-value]


def get_queue(queue_id: str) -> dict[str, Any] | None:
    with _db.connect() as c:
        d = _row(c.execute("select * from review_queues where id = ?", (queue_id,)).fetchone())
        if d:
            d["counts"] = _queue_counts(c, queue_id)
    return d


def _queue_counts(c: sqlite3.Connection, queue_id: str) -> dict[str, int]:
    now = now_iso()
    r = c.execute("select sum(status = 'open') o, sum(status = 'in_review') i, sum(status in ('open','in_review','escalated') and due_at is not null and due_at < ?) od, "
                  "sum(status in ('accepted','corrected','rejected','closed')) done from review_items where queue_id = ?", (now, queue_id)).fetchone()
    return {"open": r["o"] or 0, "in_review": r["i"] or 0, "overdue": r["od"] or 0, "resolved": r["done"] or 0}


def list_queues(project_id: str | None = None) -> list[dict[str, Any]]:
    with _db.connect() as c:
        rows = _rows(c.execute("select * from review_queues" + (" where project_id = ?" if project_id else "") + " order by name", (project_id,) if project_id else ()))
        for d in rows:
            d["counts"] = _queue_counts(c, d["id"])
    return rows


def update_queue(queue_id: str, **cols: Any) -> dict[str, Any]:
    try:
        with _db.connect() as c:
            n = _update(c, "review_queues", "id = ?", (queue_id,), **cols)
    except sqlite3.IntegrityError as e:
        raise Conflict("A queue with that name already exists in this project") from e
    if not n:
        raise NotFound(f"queue {queue_id} does not exist")
    return get_queue(queue_id)  # type: ignore[return-value]


def delete_queue(queue_id: str) -> None:
    with _db.connect() as c:
        if not c.execute("delete from review_queues where id = ?", (queue_id,)).rowcount:
            raise NotFound(f"queue {queue_id} does not exist")
        c.execute("update review_queues set escalation_queue = null where escalation_queue = ?", (queue_id,))


def next_assignee(queue_id: str) -> str | None:
    """Round robin over the queue's assignees (advances the cursor atomically)."""
    with _db.connect() as c:
        c.execute("begin immediate")
        r = c.execute("select assignees, rr_cursor from review_queues where id = ?", (queue_id,)).fetchone()
        people = loads(r["assignees"], []) if r else []
        if not people:
            return None
        c.execute("update review_queues set rr_cursor = ? where id = ?", ((r["rr_cursor"] + 1) % len(people), queue_id))
        return people[r["rr_cursor"] % len(people)]


def create_review_item(**cols: Any) -> dict[str, Any]:
    rid = cols.pop("id", None) or new_id("rev")
    now = now_iso()
    cols.setdefault("created_at", now)
    cols.setdefault("updated_at", now)
    with _db.connect() as c:
        _insert(c, "review_items", id=rid, **cols)
    return get_review_item(rid)  # type: ignore[return-value]


def _item(d: dict[str, Any] | None) -> dict[str, Any] | None:
    if d is not None:
        d["overdue"] = bool(d.get("due_at") and d["due_at"] < now_iso() and d["status"] in ("open", "in_review", "escalated"))
    return d


def review_extras(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """File name and the run's overall confidence for a page of review items, in two queries."""
    docs = sorted({i["document_id"] for i in items if i.get("document_id")})
    runs = sorted({i["run_id"] for i in items if i.get("run_id")})
    names: dict[str, str] = {}
    confs: dict[str, float | None] = {}
    with _db.connect() as c:
        if docs:
            names = {r["id"]: r["filename"] for r in c.execute(f"select id, filename from documents where id in ({','.join('?' for _ in docs)})", docs)}
        if runs:
            for r in c.execute("select id, json_extract(extraction, '$.overall_confidence') e, json_extract(classification, '$.labels[0].confidence') l from runs "
                               f"where id in ({','.join('?' for _ in runs)})", runs):
                confs[r["id"]] = r["e"] if r["e"] is not None else r["l"]
    return {i["id"]: {"document_name": names.get(i.get("document_id") or ""), "confidence": confs.get(i.get("run_id") or "")} for i in items}


def get_review_item(item_id: str) -> dict[str, Any] | None:
    with _db.connect() as c:
        return _item(_row(c.execute("select * from review_items where id = ?", (item_id,)).fetchone()))


_REVIEW_RANK = "case priority when 'urgent' then 0 when 'high' then 1 when 'normal' then 2 else 3 end"
_REVIEW_ORDER = f"{_REVIEW_RANK}, ifnull(due_at, '9999'), created_at, id"


def review_key(item: dict[str, Any]) -> list[Any]:
    """The sort key of a review item (what `list_review_items` orders by): the keyset a page_token resumes after."""
    return [{"urgent": 0, "high": 1, "normal": 2}.get(item["priority"], 3), item["due_at"] or "9999", item["created_at"], item["id"]]


def review_after(key: list[Any]) -> tuple[str, list[Any]]:
    return f"({_REVIEW_ORDER}) > (?, ?, ?, ?)", key


def list_review_items(*, queue_id: str | None = None, project_id: str | None = None, status: str | None = None, assignee: str | None = None, document_id: str | None = None,
                      run_id: str | None = None, overdue: bool | None = None, priority: str | None = None, open_only: bool = False, limit: int = 50,
                      offset: int = 0, queue_ids: Iterable[str] | None = None, after: tuple[str, list[Any]] | None = None) -> tuple[list[dict[str, Any]], int]:
    """`queue_ids` restricts the rows (and the total) to those queues, before the page is cut; `after` is the keyset clause of a page_token."""
    where, args = ["1=1"], []
    for col, v in (("queue_id", queue_id), ("project_id", project_id), ("status", status), ("assignee", assignee), ("document_id", document_id), ("run_id", run_id), ("priority", priority)):
        if v:
            where.append(f"{col} = ?")
            args.append(v)
    if queue_ids is not None:
        ids = list(queue_ids)
        where.append(f"queue_id in ({','.join('?' for _ in ids)})" if ids else "0 = 1")
        args.extend(ids)
    if open_only:
        where.append("status in ('open', 'in_review', 'escalated')")
    if overdue:
        where.append("due_at is not null and due_at < ? and status in ('open', 'in_review', 'escalated')")
        args.append(now_iso())
    limit, offset = _page(limit, offset)
    w = " and ".join(where)
    resume = f" and {after[0]}" if after else ""
    with _db.connect() as c:
        total = c.execute(f"select count(*) from review_items where {w}", args).fetchone()[0]
        rows = [_item(d) for d in _rows(c.execute(f"select * from review_items where {w}{resume} order by {_REVIEW_ORDER} limit ? offset ?",
                                                  [*args, *(after[1] if after else ()), limit, offset]))]
    return rows, total  # type: ignore[return-value]


def update_review_item(item_id: str, expected_version: int, **cols: Any) -> dict[str, Any]:
    """Optimistic concurrency: the row changes only when its `version` is `expected_version`; it is then incremented. Raises Conflict(stale=True) otherwise."""
    cols["updated_at"] = now_iso()
    with _db.connect() as c:
        sets = ", ".join(f"{k} = ?" for k in cols)
        n = c.execute(f"update review_items set {sets}, version = version + 1 where id = ? and version = ?", [*(_enc(v) for v in cols.values()), item_id, expected_version]).rowcount
        if not n:
            if not c.execute("select 1 from review_items where id = ?", (item_id,)).fetchone():
                raise NotFound(f"review item {item_id} does not exist")
            raise Conflict("This item was changed by someone else. Reload it and try again.", stale=True)
    return get_review_item(item_id)  # type: ignore[return-value]


def add_review_action(item_id: str, actor: str, action: str, payload: dict[str, Any]) -> dict[str, Any]:
    aid = new_id("act")
    with _db.connect() as c:
        _insert(c, "review_actions", id=aid, item_id=item_id, actor=actor, action=action, payload=payload, created_at=now_iso())
        return _row(c.execute("select * from review_actions where id = ?", (aid,)).fetchone())  # type: ignore[return-value]


def list_review_actions(item_id: str) -> list[dict[str, Any]]:
    with _db.connect() as c:
        return _rows(c.execute("select * from review_actions where item_id = ? order by created_at, rowid", (item_id,)))


def open_item_for_run(run_id: str, queue_id: str) -> dict[str, Any] | None:
    with _db.connect() as c:
        return _item(_row(c.execute("select * from review_items where run_id = ? and queue_id = ? and status in ('open','in_review','escalated') limit 1", (run_id, queue_id)).fetchone()))


# ================================================================ training and calibration data

def add_training_example(project_id: str, taxonomy_id: str, document_id: str | None, labels: list[str], text: str, text_hash: str, source: str, user: str) -> bool:
    """One reviewed (text, labels) pair. A text already stored for the taxonomy is replaced by the newer labels. Returns True when a new row was added."""
    with _db.connect() as c:
        exists = c.execute("select id from training_examples where taxonomy_id = ? and text_hash = ?", (taxonomy_id, text_hash)).fetchone()
        if exists:
            c.execute("update training_examples set labels = ?, source = ?, created_by = ?, created_at = ? where id = ?", (dumps(labels), source, user, now_iso(), exists["id"]))
            return False
        _insert(c, "training_examples", id=new_id("trn"), project_id=project_id, taxonomy_id=taxonomy_id, document_id=document_id, labels=labels, text=text, text_hash=text_hash,
                source=source, created_by=user, created_at=now_iso())
        return True


def _training_filter(taxonomy_id: str, q: str | None, label: str | None) -> tuple[str, list[Any]]:
    where, args = ["taxonomy_id = ?"], [taxonomy_id]
    if q:
        where.append("text like ? escape '\\'")
        args.append(_like(q))
    if label:
        where.append("labels like ? escape '\\'")
        args.append(_like(json.dumps(label)))  # the quoted label, so `finance/invoice` does not match `finance/invoice2`
    return " and ".join(where), args


def list_training_examples(taxonomy_id: str, limit: int = 100000, offset: int = 0, q: str | None = None, label: str | None = None,
                           after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """Reviewed (text, labels) pairs of a taxonomy, oldest first; `q` is a case-insensitive substring of the text, `label` an exact label path the example carries."""
    w, args = _training_filter(taxonomy_id, q, label)
    resume = f" and {after[0]}" if after else ""
    with _db.connect() as c:
        return [{**d, "labels": d["labels"] or []} for d in _rows(c.execute(f"select * from training_examples where {w}{resume} order by created_at, id limit ? offset ?",
                                                                           [*args, *(after[1] if after else ()), limit, offset]))]


def count_training_examples(taxonomy_id: str, q: str | None = None, label: str | None = None) -> int:
    w, args = _training_filter(taxonomy_id, q, label)
    with _db.connect() as c:
        return c.execute(f"select count(*) from training_examples where {w}", args).fetchone()[0]


def label_counts(taxonomy_id: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for e in list_training_examples(taxonomy_id):
        for lab in e["labels"] if isinstance(e["labels"], list) else loads(e["labels"], []):
            out[lab] = out.get(lab, 0) + 1
    return out


def add_field_feedback(project_id: str, schema_id: str, schema_version: str | None, field: str, document_id: str | None, run_id: str | None, predicted: Any, corrected: Any,
                       confidence: float | None, correct: bool) -> None:
    """The reviewer's verdict on one field of one run. A run's field has one verdict: a repeated or changed decision replaces the earlier row, so a double submit or a
    reopened item never counts the same value twice in calibration."""
    with _db.connect() as c:
        if run_id:
            c.execute("delete from field_feedback where schema_id = ? and run_id = ? and field = ?", (schema_id, run_id, field))
        c.execute("insert into field_feedback (id, project_id, schema_id, schema_version, field, document_id, run_id, predicted, corrected, confidence, correct, created_at) values (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (new_id("fbk"), project_id, schema_id, schema_version, field, document_id, run_id, dumps(predicted), dumps(corrected), confidence, int(correct), now_iso()))


def get_field_feedback(schema_id: str, run_id: str, field: str) -> dict[str, Any] | None:
    """The verdict already on record for one field of one run (`predicted` is the model's own output), or None."""
    with _db.connect() as c:
        r = c.execute("select * from field_feedback where schema_id = ? and run_id = ? and field = ?", (schema_id, run_id, field)).fetchone()
        return {**dict(r), "predicted": loads(r["predicted"]), "corrected": loads(r["corrected"]), "correct": bool(r["correct"])} if r else None


def list_field_feedback(schema_id: str, field: str | None = None) -> list[dict[str, Any]]:
    with _db.connect() as c:
        rows = c.execute("select * from field_feedback where schema_id = ?" + (" and field = ?" if field else "") + " order by created_at", (schema_id, field) if field else (schema_id,))
        return [{**dict(r), "predicted": loads(r["predicted"]), "corrected": loads(r["corrected"]), "correct": bool(r["correct"])} for r in rows]


def save_calibrator(schema_id: str, field: str, n: int, params: dict[str, Any]) -> None:
    with _db.connect() as c:
        c.execute("insert or replace into calibrators (schema_id, field, n, params, created_at) values (?,?,?,?,?)", (schema_id, field, n, dumps(params), now_iso()))


def get_calibrators(schema_id: str) -> dict[str, dict[str, Any]]:
    with _db.connect() as c:
        return {r["field"]: {"n": r["n"], **loads(r["params"], {})} for r in c.execute("select * from calibrators where schema_id = ?", (schema_id,))}


# ================================================================ classifier models and prediction log

def save_classifier_model(taxonomy_id: str, taxonomy_version: str | None, algorithm: str, labels: list[str], n_examples: int, metrics: dict[str, Any], reference: dict[str, Any],
                          path: str, user: str, active: bool) -> dict[str, Any]:
    with _db.connect() as c:
        version = (c.execute("select coalesce(max(version), 0) from classifier_models where taxonomy_id = ?", (taxonomy_id,)).fetchone()[0]) + 1
        cid = new_id("clf")
        if active:
            c.execute("update classifier_models set active = 0 where taxonomy_id = ?", (taxonomy_id,))
        _insert(c, "classifier_models", id=cid, taxonomy_id=taxonomy_id, taxonomy_version=taxonomy_version, version=version, algorithm=algorithm, labels=labels, n_examples=n_examples,
                metrics=metrics, reference=reference, active=active, path=path, created_by=user, created_at=now_iso())
        return _row(c.execute("select * from classifier_models where id = ?", (cid,)).fetchone())  # type: ignore[return-value]


def list_classifier_models(taxonomy_id: str) -> list[dict[str, Any]]:
    with _db.connect() as c:
        return _rows(c.execute("select * from classifier_models where taxonomy_id = ? order by version desc", (taxonomy_id,)))


def active_classifier_model(taxonomy_id: str) -> dict[str, Any] | None:
    with _db.connect() as c:
        return _row(c.execute("select * from classifier_models where taxonomy_id = ? and active = 1", (taxonomy_id,)).fetchone())


def activate_classifier_model(taxonomy_id: str, model_id: str) -> None:
    with _db.connect() as c:
        c.execute("update classifier_models set active = 0 where taxonomy_id = ?", (taxonomy_id,))
        if not c.execute("update classifier_models set active = 1 where id = ? and taxonomy_id = ?", (model_id, taxonomy_id)).rowcount:
            raise NotFound(f"classifier model {model_id} does not exist for this taxonomy")


def log_prediction(taxonomy_id: str, run_id: str | None, top_label: str | None, confidence: float | None, engine: str) -> None:
    with _db.connect() as c:
        c.execute("insert into label_log (taxonomy_id, run_id, top_label, confidence, engine, created_at) values (?,?,?,?,?,?)", (taxonomy_id, run_id, top_label, confidence, engine, now_iso()))


def prediction_log(taxonomy_id: str, since: str | None = None, limit: int = 100000) -> list[dict[str, Any]]:
    with _db.connect() as c:
        return [dict(r) for r in c.execute("select * from label_log where taxonomy_id = ?" + (" and created_at >= ?" if since else "") + " order by id desc limit ?",
                                           (taxonomy_id, since, limit) if since else (taxonomy_id, limit))]


# ================================================================ evaluation

def create_eval_set(project_id: str, name: str, description: str, schema_ref: dict[str, Any] | None, taxonomy_ref: dict[str, Any] | None, thresholds: dict[str, Any], auto: bool,
                    user: str) -> dict[str, Any]:
    sid, now = new_id("evs"), now_iso()
    try:
        with _db.connect() as c:
            _insert(c, "eval_sets", id=sid, project_id=project_id, name=name, description=description, schema_ref=schema_ref, taxonomy_ref=taxonomy_ref, thresholds=thresholds,
                    auto=auto, created_by=user, created_at=now, updated_at=now)
    except sqlite3.IntegrityError as e:
        raise Conflict(f"An evaluation set named '{name}' already exists in this project") from e
    return get_eval_set(sid)  # type: ignore[return-value]


def get_eval_set(set_id: str) -> dict[str, Any] | None:
    with _db.connect() as c:
        d = _row(c.execute("select * from eval_sets where id = ?", (set_id,)).fetchone())
        if d:
            d["example_count"] = c.execute("select count(*) from eval_examples where set_id = ?", (set_id,)).fetchone()[0]
    return d


def find_eval_set(project_id: str, name: str) -> dict[str, Any] | None:
    with _db.connect() as c:
        r = c.execute("select id from eval_sets where project_id = ? and name = ?", (project_id, name)).fetchone()
    return get_eval_set(r["id"]) if r else None


def list_eval_sets(project_id: str | None = None) -> list[dict[str, Any]]:
    with _db.connect() as c:
        ids = [r["id"] for r in c.execute("select id from eval_sets" + (" where project_id = ?" if project_id else "") + " order by name", (project_id,) if project_id else ())]
    return [get_eval_set(i) for i in ids]  # type: ignore[misc]


def update_eval_set(set_id: str, **cols: Any) -> dict[str, Any]:
    cols["updated_at"] = now_iso()
    try:
        with _db.connect() as c:
            n = _update(c, "eval_sets", "id = ?", (set_id,), **cols)
    except sqlite3.IntegrityError as e:
        raise Conflict("An evaluation set with that name already exists in this project") from e
    if not n:
        raise NotFound(f"evaluation set {set_id} does not exist")
    return get_eval_set(set_id)  # type: ignore[return-value]


def delete_eval_set(set_id: str) -> None:
    with _db.connect() as c:
        if not c.execute("delete from eval_sets where id = ?", (set_id,)).rowcount:
            raise NotFound(f"evaluation set {set_id} does not exist")


def upsert_eval_example(set_id: str, document_id: str, expected_fields: dict[str, Any], expected_labels: list[str], notes: str = "", merge: bool = False) -> None:
    """Adds or replaces the example for a document. With `merge`, expected fields and labels are merged into an existing example (review corrections)."""
    with _db.connect() as c:
        old = c.execute("select * from eval_examples where set_id = ? and document_id = ?", (set_id, document_id)).fetchone()
        if old and merge:
            expected_fields = {**loads(old["expected_fields"], {}), **expected_fields}
            expected_labels = expected_labels or loads(old["expected_labels"], [])
            notes = notes or old["notes"]
        if old:
            c.execute("update eval_examples set expected_fields = ?, expected_labels = ?, notes = ? where id = ?", (dumps(expected_fields), dumps(expected_labels), notes, old["id"]))
        else:
            _insert(c, "eval_examples", set_id=set_id, document_id=document_id, expected_fields=expected_fields, expected_labels=expected_labels, notes=notes)
        c.execute("update eval_sets set updated_at = ? where id = ?", (now_iso(), set_id))


def list_eval_examples(set_id: str, limit: int = 100000, offset: int = 0) -> list[dict[str, Any]]:
    with _db.connect() as c:
        return _rows(c.execute("select * from eval_examples where set_id = ? order by id limit ? offset ?", (set_id, limit, offset)))


def delete_eval_example(set_id: str, document_id: str) -> None:
    with _db.connect() as c:
        c.execute("delete from eval_examples where set_id = ? and document_id = ?", (set_id, document_id))


def create_eval_run(set_id: str, project_id: str, name: str, config: dict[str, Any], user: str, worker: int | None = None) -> dict[str, Any]:
    rid = new_id("evr")
    with _db.connect() as c:
        _insert(c, "eval_runs", id=rid, set_id=set_id, project_id=project_id, name=name, status="queued", config=config, created_by=user, created_at=now_iso(), worker=worker)
    return get_eval_run(rid)  # type: ignore[return-value]


def get_eval_run(run_id: str) -> dict[str, Any] | None:
    with _db.connect() as c:
        return _row(c.execute("select * from eval_runs where id = ?", (run_id,)).fetchone())


def update_eval_run(run_id: str, **cols: Any) -> None:
    with _db.connect() as c:
        _update(c, "eval_runs", "id = ?", (run_id,), **cols)


def list_eval_runs(set_id: str | None = None, project_id: str | None = None, light: bool = True, limit: int = 50, offset: int = 0,
                   after: tuple[str, list[Any]] | None = None) -> tuple[list[dict[str, Any]], int]:
    where, args = ["1=1"], []
    if set_id:
        where.append("set_id = ?")
        args.append(set_id)
    if project_id:
        where.append("project_id = ?")
        args.append(project_id)
    limit, offset = _page(limit, offset)
    w = " and ".join(where)
    resume = f" and {after[0]}" if after else ""
    cols = "id, set_id, project_id, name, status, progress, config, versions, metrics, gate, mlflow, error, created_by, created_at, finished_at" if light else "*"
    with _db.connect() as c:
        total = c.execute(f"select count(*) from eval_runs where {w}", args).fetchone()[0]
        rows = _rows(c.execute(f"select {cols} from eval_runs where {w}{resume} order by created_at desc, id limit ? offset ?", [*args, *(after[1] if after else ()), limit, offset]))
    return rows, total


def mark_interrupted_evals(worker: int) -> int:
    err = {"code": "interrupted", "message": "The server restarted while this evaluation was running", "details": {}, "retryable": True}
    with _db.connect() as c:
        return c.execute("update eval_runs set status = 'failed', error = ?, finished_at = ? where status in ('queued', 'running') and (worker is null or worker != ?)",
                         (dumps(err), now_iso(), worker)).rowcount


# ================================================================ batches

def create_batch(project_id: str, name: str, status: str, source: dict[str, Any], options: dict[str, Any], concurrency: int, rate_per_minute: int | None, max_attempts: int,
                 max_items: int | None, stop_on_error_rate: float | None, auto_resume: bool, user: str) -> dict[str, Any]:
    bid = new_id("bat")
    with _db.connect() as c:
        _insert(c, "batches", id=bid, project_id=project_id, name=name, status=status, source=source, options=options, concurrency=concurrency, rate_per_minute=rate_per_minute,
                max_attempts=max_attempts, max_items=max_items, stop_on_error_rate=stop_on_error_rate, auto_resume=auto_resume, created_by=user, created_at=now_iso())
    return get_batch(bid)  # type: ignore[return-value]


def batch_counts(c: sqlite3.Connection, batch_id: str) -> dict[str, int]:
    r = c.execute("select count(*) total, coalesce(sum(status='pending'),0) pending, coalesce(sum(status='running'),0) running, coalesce(sum(status='succeeded'),0) succeeded, "
                  "coalesce(sum(status='failed'),0) failed, coalesce(sum(status='skipped'),0) skipped, coalesce(sum(status='cancelled'),0) cancelled from batch_items where batch_id = ?", (batch_id,)).fetchone()
    return {k: r[k] for k in r.keys()}


def get_batch(batch_id: str) -> dict[str, Any] | None:
    with _db.connect() as c:
        d = _row(c.execute("select * from batches where id = ?", (batch_id,)).fetchone())
        if d:
            d["counts"] = batch_counts(c, batch_id)
    return d


def list_batches(project_id: str | None = None, status: str | None = None, limit: int = 50, offset: int = 0,
                 after: tuple[str, list[Any]] | None = None) -> tuple[list[dict[str, Any]], int]:
    where, args = ["1=1"], []
    if project_id:
        where.append("project_id = ?")
        args.append(project_id)
    if status:
        where.append("status = ?")
        args.append(status)
    limit, offset = _page(limit, offset)
    w = " and ".join(where)
    resume = f" and {after[0]}" if after else ""
    with _db.connect() as c:
        total = c.execute(f"select count(*) from batches where {w}", args).fetchone()[0]
        rows = _rows(c.execute(f"select * from batches where {w}{resume} order by created_at desc, id limit ? offset ?", [*args, *(after[1] if after else ()), limit, offset]))
        for d in rows:
            d["counts"] = batch_counts(c, d["id"])
    return rows, total


def update_batch(batch_id: str, **cols: Any) -> None:
    with _db.connect() as c:
        _update(c, "batches", "id = ?", (batch_id,), **cols)


def add_batch_items(batch_id: str, refs: list[str]) -> int:
    with _db.connect() as c:
        n = 0
        for ref in refs:
            n += c.execute("insert or ignore into batch_items (batch_id, ref) values (?, ?)", (batch_id, ref)).rowcount
        return n


def claim_batch_items(batch_id: str, n: int) -> list[dict[str, Any]]:
    """Takes up to `n` pending items and marks them running (one attempt counted), atomically."""
    with _db.connect() as c:
        c.execute("begin immediate")
        rows = c.execute("select * from batch_items where batch_id = ? and status = 'pending' order by id limit ?", (batch_id, n)).fetchall()
        now = now_iso()
        for r in rows:
            c.execute("update batch_items set status = 'running', attempts = attempts + 1, started_at = ? where id = ?", (now, r["id"]))
        return [{**(_row(r) or {}), "attempts": r["attempts"] + 1} for r in rows]


def update_batch_item(item_id: int, **cols: Any) -> None:
    with _db.connect() as c:
        _update(c, "batch_items", "id = ?", (item_id,), **cols)


def list_batch_items(batch_id: str, status: str | None = None, limit: int = 100, offset: int = 0, after_id: int | None = None) -> tuple[list[dict[str, Any]], int]:
    """`after_id` resumes a page_token: items are listed by ascending id, the total ignores it."""
    limit, offset = _page(limit, offset)
    where = "batch_id = ?" + (" and status = ?" if status else "")
    args: list[Any] = [batch_id, status] if status else [batch_id]
    with _db.connect() as c:
        total = c.execute(f"select count(*) from batch_items where {where}", args).fetchone()[0]
        resume = " and id > ?" if after_id is not None else ""
        rows = _rows(c.execute(f"select * from batch_items where {where}{resume} order by id limit ? offset ?", [*args, *([after_id] if after_id is not None else []), limit, offset]))
    return rows, total


def requeue_batch_items(batch_id: str, statuses: tuple[str, ...] = ("running",), only_retryable: bool = False) -> int:
    """Resume: items that were running when the process stopped (and with `statuses` including failed, failed ones) go back to pending."""
    q = ",".join("?" for _ in statuses)
    with _db.connect() as c:
        return c.execute(f"update batch_items set status = 'pending', error = null where batch_id = ? and status in ({q})", (batch_id, *statuses)).rowcount


def cancel_pending_items(batch_id: str) -> int:
    with _db.connect() as c:
        return c.execute("update batch_items set status = 'cancelled', finished_at = ? where batch_id = ? and status = 'pending'", (now_iso(), batch_id)).rowcount


def unfinished_batches() -> list[dict[str, Any]]:
    with _db.connect() as c:
        return _rows(c.execute("select * from batches where status in ('queued', 'running', 'cancelling')"))


# ================================================================ statistics

def day_floor(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="milliseconds")


def run_rows_for_stats(project_id: str | None, since: str) -> list[dict[str, Any]]:
    with _db.connect() as c:
        return _rows(c.execute("select id, project_id, kind, status, usage, cache, error, versions, created_at, started_at, finished_at from runs where created_at >= ?" +
                               (" and project_id = ?" if project_id else ""), (since, project_id) if project_id else (since,)))


def review_backlog(project_id: str | None) -> dict[str, int]:
    with _db.connect() as c:
        now = now_iso()
        args: tuple[Any, ...] = (now, project_id) if project_id else (now,)
        r = c.execute("select count(*) n, coalesce(sum(due_at is not null and due_at < ?), 0) od from review_items where status in ('open','in_review','escalated')" +
                      (" and project_id = ?" if project_id else ""), args).fetchone()
        return {"open": r["n"], "overdue": r["od"]}


# ================================================================ retention and statistics support (used by app.docintel.retention and app.docintel.stats)

def documents_created_before(cutoff: str, project_id: str | None = None) -> list[dict[str, Any]]:
    """Live (not purged) documents created before `cutoff` (ISO time), oldest first."""
    sql, args = "select * from documents where created_at < ? and status != 'purged'", [cutoff]
    if project_id:
        sql, args = sql + " and project_id = ?", [*args, project_id]
    with _db.connect() as c:
        return _rows(c.execute(sql + " order by created_at, id", args))


def _in(ids: list[str]) -> str:
    return ",".join("?" for _ in ids)


def count_document_results(document_ids: list[str]) -> dict[str, int]:
    """How many derived rows `scrub_document_results` would touch for these documents."""
    out = {"runs": 0, "field_feedback": 0, "review_items": 0, "training_examples": 0, "eval_examples": 0}
    tables = {"runs": "runs", "field_feedback": "field_feedback", "review_items": "review_items", "training_examples": "training_examples", "eval_examples": "eval_examples"}
    with _db.connect() as c:
        for i in range(0, len(document_ids), 500):
            part = document_ids[i:i + 500]
            for key, table in tables.items():
                out[key] += c.execute(f"select count(*) from {table} where document_id in ({_in(part)})", part).fetchone()[0]
    return out


def scrub_document_results(document_id: str) -> dict[str, int]:
    """Removes what the system derived from a document's text and keeps the audit skeleton: run rows lose their classification, extraction and decision (status,
    usage, versions and errors stay); field feedback loses its predicted and corrected values (confidence and correctness stay for calibration); review items lose
    their proposed and resolved payloads, items still waiting are closed, and their actions lose their payloads; training examples and evaluation examples of the
    document are deleted. Returns the rows touched per kind."""
    now = now_iso()
    with _db.connect() as c:
        runs = c.execute("update runs set classification = null, extraction = null, decision = null where document_id = ? and "
                         "(classification is not null or extraction is not null or decision is not null)", (document_id,)).rowcount
        feedback = c.execute("update field_feedback set predicted = null, corrected = null where document_id = ? and (predicted is not null or corrected is not null)",
                             (document_id,)).rowcount
        c.execute("update review_actions set payload = '{}' where item_id in (select id from review_items where document_id = ?)", (document_id,))
        items = c.execute("update review_items set proposed = '{}', resolved = null, "
                          "resolved_at = case when status in ('open','in_review','escalated') then ? else resolved_at end, "
                          "resolved_by = case when status in ('open','in_review','escalated') then 'retention' else resolved_by end, "
                          "status = case when status in ('open','in_review','escalated') then 'closed' else status end, "
                          "version = version + 1, updated_at = ? where document_id = ?", (now, now, document_id)).rowcount
        training = c.execute("delete from training_examples where document_id = ?", (document_id,)).rowcount
        evals = c.execute("delete from eval_examples where document_id = ?", (document_id,)).rowcount
    return {"runs": runs, "field_feedback": feedback, "review_items": items, "training_examples": training, "eval_examples": evals}


def delete_config_state(config_id: str) -> dict[str, int]:
    """Rows keyed by a schema or taxonomy id that no foreign key removes: classifier model versions (the caller removes their files first), the prediction log,
    calibrators, training examples and field feedback."""
    out: dict[str, int] = {}
    with _db.connect() as c:
        for key, table, col in (("classifier_models", "classifier_models", "taxonomy_id"), ("label_log", "label_log", "taxonomy_id"), ("training_examples", "training_examples", "taxonomy_id"),
                                ("calibrators", "calibrators", "schema_id"), ("field_feedback", "field_feedback", "schema_id")):
            out[key] = c.execute(f"delete from {table} where {col} = ?", (config_id,)).rowcount
    return out


def review_resolution_seconds(project_id: str | None, since: str) -> list[float]:
    """Seconds from creation to resolution of the review items resolved since `since` (ISO time)."""
    sql, args = "select created_at, resolved_at from review_items where resolved_at is not null and resolved_at >= ?", [since]
    if project_id:
        sql, args = sql + " and project_id = ?", [*args, project_id]
    with _db.connect() as c:
        rows = c.execute(sql, args).fetchall()
    return [max(0.0, (datetime.fromisoformat(r["resolved_at"]) - datetime.fromisoformat(r["created_at"])).total_seconds()) for r in rows]
