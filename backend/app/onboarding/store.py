# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The setup companion's own state, in one small SQLite file per environment (`<data root>/onboarding/onboarding.sqlite`).

* workspace level, shared by everybody: the profile, skipped steps (with reason), applied preset batches (with the previous values), the sample content manifest,
  the last self-test result, the go-live sign-off, the companion settings and the ask-admin ledger;
* per person: the tour state (completed, dismissed, dismissed hints, job title).

Nothing here says a step is done: that is always computed from the real system (engine.py). Every write is one transaction and idempotent.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from app.paths import data_dir

_SCHEMA = """
create table if not exists kv (key text primary key, value text not null);
create table if not exists step_state (step_id text primary key, status text not null, reason text not null default '', by text not null default '', at text not null);
create table if not exists tour (principal_id text primary key, completed integer not null default 0, dismissed integer not null default 0,
  hints text not null default '[]', job_title text not null default '', theme text not null default '', updated_at text not null);
create table if not exists preset_batches (apply_id text primary key, idempotency_key text unique, at text not null, by text not null, by_id text not null,
  items text not null, answer text not null, undone_at text);
create table if not exists sample_items (kind text not null, ref text not null, name text not null, href text, created_at text not null, primary key (kind, ref));
create table if not exists ask_log (principal_id text not null, step_id text not null, at real not null, primary key (principal_id, step_id));
"""
_lock = threading.Lock()
_ready: set[str] = set()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    path = data_dir("onboarding") / "onboarding.sqlite"
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        if str(path) not in _ready:
            with _lock:
                if str(path) not in _ready:
                    conn.execute("pragma journal_mode=wal")
                    conn.executescript(_SCHEMA)
                    _ready.add(str(path))
        yield conn
        conn.commit()
    finally:
        conn.close()


# ------------------------------------------------------------------------------------------------------------------------------------ key value


def _get(key: str) -> Any:
    with _db() as c:
        r = c.execute("select value from kv where key=?", (key,)).fetchone()
    return json.loads(r["value"]) if r else None


def _put(key: str, value: Any) -> None:
    with _db() as c:
        c.execute("insert into kv (key,value) values (?,?) on conflict(key) do update set value=excluded.value", (key, json.dumps(value)))


def get_profile() -> dict[str, Any] | None:
    return _get("profile")


def save_profile(profile: dict[str, Any] | None) -> None:
    _put("profile", profile)


def get_settings() -> dict[str, Any]:
    return {"invited_tour_enabled": True, **(_get("settings") or {})}


def save_settings(values: dict[str, Any]) -> dict[str, Any]:
    merged = {**get_settings(), **values}
    _put("settings", merged)
    return merged


def selftest_last() -> dict[str, Any] | None:
    return _get("selftest")


def selftest_save(result: dict[str, Any]) -> None:
    _put("selftest", result)


def signoff() -> dict[str, Any] | None:
    return _get("signoff")


def save_signoff(value: dict[str, Any]) -> None:
    _put("signoff", value)


# ------------------------------------------------------------------------------------------------------------------------------------ steps


def step_states() -> dict[str, dict[str, Any]]:
    """Stored marks by step id: {status: "skipped" or "started", reason, by, at}."""
    with _db() as c:
        return {r["step_id"]: {"status": r["status"], "reason": r["reason"], "by": r["by"], "at": r["at"]} for r in c.execute("select * from step_state")}


def mark_step(step_id: str, status: str, reason: str, by: str) -> bool:
    """Set the mark; False when it was already exactly that (so a repeat call reports no change)."""
    with _db() as c:
        row = c.execute("select status, reason from step_state where step_id=?", (step_id,)).fetchone()
        if row and row["status"] == status and (status != "skipped" or row["reason"] == reason):
            return False
        c.execute("insert into step_state (step_id,status,reason,by,at) values (?,?,?,?,?) on conflict(step_id) do update set status=excluded.status, reason=excluded.reason, by=excluded.by, at=excluded.at",
                  (step_id, status, reason, by, _now()))
    return True


def clear_step(step_id: str, only: str | None = None) -> bool:
    """Remove the mark (optionally only when it has status `only`); False when there was none."""
    with _db() as c:
        if only:
            return c.execute("delete from step_state where step_id=? and status=?", (step_id, only)).rowcount > 0
        return c.execute("delete from step_state where step_id=?", (step_id,)).rowcount > 0


# ------------------------------------------------------------------------------------------------------------------------------------ tour


def _tour_row(r: sqlite3.Row | None) -> dict[str, Any]:
    if r is None:
        return {"completed": False, "dismissed": False, "hints": [], "job_title": "", "theme": "", "known": False}
    return {"completed": bool(r["completed"]), "dismissed": bool(r["dismissed"]), "hints": json.loads(r["hints"]), "job_title": r["job_title"], "theme": r["theme"], "known": True}


def get_tour(pid: str) -> dict[str, Any]:
    with _db() as c:
        return _tour_row(c.execute("select * from tour where principal_id=?", (pid,)).fetchone())


def set_tour(pid: str, *, completed: bool | None = None, dismissed: bool | None = None, hint: tuple[str, bool] | None = None, job_title: str | None = None,
             theme: str | None = None) -> bool:
    """Update one person's tour state; False when nothing changed."""
    with _db() as c:
        row = c.execute("select * from tour where principal_id=?", (pid,)).fetchone()
        cur = _tour_row(row)
        new = dict(cur)
        if completed is not None:
            new["completed"] = completed
        if dismissed is not None:
            new["dismissed"] = dismissed
        if hint is not None:
            hints = [h for h in cur["hints"] if h != hint[0]]
            new["hints"] = sorted({*hints, hint[0]}) if hint[1] else hints
        if job_title is not None:
            new["job_title"] = job_title
        if theme is not None:
            new["theme"] = theme
        if row is not None and all(new[k] == cur[k] for k in ("completed", "dismissed", "hints", "job_title", "theme")):
            return False
        c.execute("insert into tour (principal_id,completed,dismissed,hints,job_title,theme,updated_at) values (?,?,?,?,?,?,?) on conflict(principal_id) do update set "
                  "completed=excluded.completed, dismissed=excluded.dismissed, hints=excluded.hints, job_title=excluded.job_title, theme=excluded.theme, updated_at=excluded.updated_at",
                  (pid, int(new["completed"]), int(new["dismissed"]), json.dumps(new["hints"]), new["job_title"], new["theme"], _now()))
    return True


def reset_tour(pid: str) -> bool:
    """Forget a person's completed and dismissed flags (their hints and job title stay); False when they had none set."""
    with _db() as c:
        row = c.execute("select completed, dismissed from tour where principal_id=?", (pid,)).fetchone()
        if row is None or not (row["completed"] or row["dismissed"]):
            return False
        c.execute("update tour set completed=0, dismissed=0, updated_at=? where principal_id=?", (_now(), pid))
    return True


def themes_chosen() -> int:
    """How many people picked an interface theme through the companion (the choice itself lives in their browser; this is the record that they made it)."""
    with _db() as c:
        return c.execute("select count(*) n from tour where theme != ''").fetchone()["n"]


# ------------------------------------------------------------------------------------------------------------------------------------ presets


def batch_by_key(key: str) -> dict[str, Any] | None:
    with _db() as c:
        r = c.execute("select * from preset_batches where idempotency_key=?", (key,)).fetchone()
    return _batch(r) if r else None


def _batch(r: sqlite3.Row) -> dict[str, Any]:
    return {"apply_id": r["apply_id"], "idempotency_key": r["idempotency_key"], "at": r["at"], "by": r["by"], "by_id": r["by_id"], "items": json.loads(r["items"]),
            "answer": json.loads(r["answer"]), "undone_at": r["undone_at"]}


def add_batch(key: str, by: str, by_id: str, items: list[dict[str, Any]], answer: dict[str, Any]) -> dict[str, Any]:
    """Record an apply. `items` = [{id, label, from, to, token}] for what was really changed."""
    apply_id = uuid.uuid4().hex[:12]
    answer = {**answer, "apply_id": apply_id}
    with _db() as c:
        c.execute("insert into preset_batches (apply_id,idempotency_key,at,by,by_id,items,answer) values (?,?,?,?,?,?,?)",
                  (apply_id, key, _now(), by, by_id, json.dumps(items), json.dumps(answer)))
    return answer


def list_batches() -> list[dict[str, Any]]:
    with _db() as c:
        return [_batch(r) for r in c.execute("select * from preset_batches order by rowid desc limit 50")]


def get_batch(apply_id: str) -> dict[str, Any] | None:
    with _db() as c:
        r = c.execute("select * from preset_batches where apply_id=?", (apply_id,)).fetchone()
    return _batch(r) if r else None


def mark_undone(apply_id: str) -> bool:
    with _db() as c:
        return c.execute("update preset_batches set undone_at=? where apply_id=? and undone_at is null", (_now(), apply_id)).rowcount > 0


# ------------------------------------------------------------------------------------------------------------------------------------ sample content


def sample_manifest() -> list[dict[str, Any]]:
    """What the sample loader created, oldest first: [{kind, ref, name, href, created_at}]. `ref` is whatever the loader needs to find the object again (an id or a full name)."""
    with _db() as c:
        return [dict(r) for r in c.execute("select kind, ref, name, href, created_at from sample_items order by rowid")]


def sample_record(kind: str, ref: str, name: str, href: str | None = None) -> None:
    """Remember an object the loader created (idempotent on kind and ref). Call it right after the object exists, so a failure half way still leaves a manifest the remover can use."""
    with _db() as c:
        c.execute("insert into sample_items (kind,ref,name,href,created_at) values (?,?,?,?,?) on conflict(kind,ref) do update set name=excluded.name, href=excluded.href",
                  (kind, ref, name, href, _now()))


def sample_forget(kind: str, ref: str) -> None:
    with _db() as c:
        c.execute("delete from sample_items where kind=? and ref=?", (kind, ref))


# ------------------------------------------------------------------------------------------------------------------------------------ ask admin


def ask_seen(pid: str, step_id: str, window_seconds: int) -> bool:
    """True when this person already asked about this step within the window; otherwise record the ask now and return False (one transaction, so two clicks make one ask)."""
    now = time.time()
    with _db() as c:
        c.execute("begin immediate")
        row = c.execute("select at from ask_log where principal_id=? and step_id=?", (pid, step_id)).fetchone()
        if row and now - row["at"] < window_seconds:
            return True
        c.execute("insert into ask_log (principal_id,step_id,at) values (?,?,?) on conflict(principal_id,step_id) do update set at=excluded.at", (pid, step_id, now))
    return False


def ask_recent(pid: str, step_id: str, window_seconds: int) -> bool:
    with _db() as c:
        row = c.execute("select at from ask_log where principal_id=? and step_id=?", (pid, step_id)).fetchone()
    return bool(row and time.time() - row["at"] < window_seconds)
