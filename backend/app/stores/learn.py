# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Learn progress store (SQLite, backend/data/learn.sqlite).

Holds lesson completions, quiz attempts, the days the learner was active in Learn, the achievements
unlocked so far with the time they were first seen, and the feedback the learner sent. Course content
lives in app/learn_content, not here.
"""
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator
from app.paths import data_file

DB_PATH = data_file("learn.sqlite")

_SCHEMA = """
create table if not exists completions (
    course text not null,
    lesson text not null,
    completed_at text not null,
    primary key (course, lesson)
);
create table if not exists quiz_attempts (
    id integer primary key autoincrement,
    course text not null,
    lesson text not null,
    score integer not null,
    passed integer not null,
    answers text not null,
    attempted_at text not null
);
create index if not exists quiz_attempts_lesson on quiz_attempts (course, lesson);
create table if not exists activity (day text primary key);
create table if not exists achievements (id text primary key, unlocked_at text not null);
create table if not exists feedback (
    id integer primary key autoincrement,
    scope text not null,
    rating text,
    message text not null,
    created_at text not null
);
"""

_init_lock = threading.Lock()
_initialized = False


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    global _initialized
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        if not _initialized:
            with _init_lock:
                conn.executescript(_SCHEMA)
                _initialized = True
        yield conn
        conn.commit()
    finally:
        conn.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _today() -> str:
    """The learner's local calendar day, which is what a day streak counts."""
    return datetime.now().astimezone().date().isoformat()


def _touch_day(c: sqlite3.Connection) -> None:
    c.execute("insert or ignore into activity (day) values (?)", (_today(),))


def complete(course: str, lesson: str) -> str:
    """Mark a lesson complete. Completing it again keeps the first completion time."""
    with _connect() as c:
        c.execute("insert or ignore into completions (course, lesson, completed_at) values (?,?,?)", (course, lesson, _now()))
        _touch_day(c)
        return c.execute("select completed_at from completions where course = ? and lesson = ?", (course, lesson)).fetchone()[0]


def completions() -> dict[tuple[str, str], str]:
    with _connect() as c:
        return {(r["course"], r["lesson"]): r["completed_at"] for r in c.execute("select * from completions")}


def add_attempt(course: str, lesson: str, score: int, passed: bool, answers: list[list[int]]) -> None:
    with _connect() as c:
        c.execute("insert into quiz_attempts (course, lesson, score, passed, answers, attempted_at) values (?,?,?,?,?,?)",
                  (course, lesson, score, int(passed), json.dumps(answers), _now()))
        _touch_day(c)


def quiz_summary() -> dict[tuple[str, str], dict[str, Any]]:
    """Per lesson: attempt count, best score and whether any attempt passed."""
    with _connect() as c:
        rows = c.execute("select course, lesson, count(*) as attempts, max(score) as best, max(passed) as passed "
                         "from quiz_attempts group by course, lesson").fetchall()
    return {(r["course"], r["lesson"]): {"attempts": r["attempts"], "best_score": r["best"], "passed": bool(r["passed"])} for r in rows}


def activity_days() -> set[str]:
    with _connect() as c:
        return {r["day"] for r in c.execute("select day from activity")}


def unlocked() -> dict[str, str]:
    with _connect() as c:
        return {r["id"]: r["unlocked_at"] for r in c.execute("select id, unlocked_at from achievements")}


def unlock(ids: list[str]) -> list[str]:
    """Record achievements as unlocked now. Returns the ids that were not unlocked before."""
    fresh = []
    with _connect() as c:
        for achievement_id in ids:
            if c.execute("insert or ignore into achievements (id, unlocked_at) values (?,?)", (achievement_id, _now())).rowcount:
                fresh.append(achievement_id)
    return fresh


def add_feedback(scope: str, rating: str | None, message: str) -> None:
    """Store one piece of feedback. `scope` says what it is about: a page, or course/lesson for a lesson."""
    with _connect() as c:
        c.execute("insert into feedback (scope, rating, message, created_at) values (?,?,?,?)", (scope, rating, message, _now()))
