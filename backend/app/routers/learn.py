# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Learn: courses, demos, product tours and tutorials, server-side graded quizzes, progress, achievements and feedback.

Content comes from app/learn_content (see loader.py for the format), progress from stores/learn.py.
Product achievements are computed from the other stores on every request, and each achievement keeps
the time it was first seen unlocked.
"""
import logging
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app import learn_data
from app.auth import rbac
from app.governance import context as governance
from app.learn_content import loader
from app.pagination_routes import bounded
from app.routers.settings import current_principal
from app.stores import alerts, catalog, dashboards, history, jobs, queries, workspace
from app.stores import learn as store

log = logging.getLogger("uvicorn.error")
router = APIRouter(prefix="/api/learn", tags=["learn"])

STREAK_WINDOW_DAYS = 400


# ---------------------------------------------------------------- stats and achievements

@dataclass(frozen=True)
class Achievement:
    id: str
    group: str
    title: str
    description: str
    measure: str
    target: int = 1


ACHIEVEMENTS = (
    Achievement("first_steps", "learning", "First Steps", "Complete a lesson", "lessons_completed"),
    Achievement("quick_learner", "learning", "Quick Learner", "Complete 5 lessons", "lessons_completed", 5),
    Achievement("quiz_champion", "learning", "Quiz Champion", "Pass a lesson quiz", "quizzes_passed"),
    Achievement("perfect_score", "learning", "Perfect Score", "Score 100 percent on a quiz", "perfect_quizzes"),
    Achievement("course_complete", "learning", "Course Complete", "Finish every lesson of a course", "courses_completed"),
    Achievement("course_collector", "learning", "Course Collector", "Finish 3 courses", "courses_completed", 3),
    Achievement("on_a_roll", "learning", "On a Roll", "Be active 3 days in a row", "day_streak", 3),
    Achievement("demo_explorer", "learning", "Demo Explorer", "Complete a step of a demo", "demos_started"),
    Achievement("tour_taker", "learning", "Tour Taker", "Finish a product tour", "tours_completed"),
    Achievement("query_runner", "product", "Query Runner", "Run a query", "queries_run"),
    Achievement("query_author", "product", "Query Author", "Save a query", "saved_queries"),
    Achievement("notebook_builder", "product", "Notebook Builder", "Create a notebook", "notebooks"),
    Achievement("table_maker", "product", "Table Maker", "Create a table", "datasets_created"),
    Achievement("dashboard_builder", "product", "Dashboard Builder", "Create a dashboard", "dashboards"),
    Achievement("dashboard_publisher", "product", "Dashboard Publisher", "Publish a dashboard", "dashboards_published"),
    Achievement("alert_setter", "product", "Alert Setter", "Create an alert", "alerts"),
    Achievement("catalog_explorer", "product", "Catalog Explorer", "Open an object in the Catalog", "catalog_opened"),
    Achievement("job_runner", "product", "Job Runner", "Run a job successfully", "job_runs"),
    Achievement("job_scheduler", "product", "Job Scheduler", "Put a job on a schedule", "scheduled_jobs"),
    Achievement("pipeline_starter", "product", "Pipeline Starter", "Run an ETL pipeline successfully", "pipeline_runs"),
    Achievement("dbt_runner", "product", "dbt Runner", "Run a dbt command successfully", "dbt_runs"),
)


def _safe(label: str, fn: Callable[[], int]) -> int:
    """A store that cannot be read counts as zero instead of breaking the whole Learn page."""
    try:
        return int(fn())
    except Exception as e:  # noqa: BLE001 - any failure of another slice's store must stay local to its achievement
        log.warning("learn: could not read %s: %s", label, e)
        return 0


def _peek(db_path: Path, sql: str, args: tuple = ()) -> list[tuple]:
    """Read-only query on another slice's SQLite file, for aggregates its store does not offer."""
    with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)) as c:
        return c.execute(sql, args).fetchall()


_CREATE_TABLE = re.compile(
    r"(?:\A|;)\s*create\s+(?:or\s+replace\s+)?(temp(?:orary)?\s+)?table\s+(?:if\s+not\s+exists\s+)?"
    r"((?:\"[^\"]+\"|`[^`]+`|[\w$]+)(?:\.(?:\"[^\"]+\"|`[^`]+`|[\w$]+))*)", re.I)
_NAME_PART = re.compile(r"\"[^\"]+\"|`[^`]+`|[\w$]+")
_COMMENTS = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)


def _table_key(name: str, schema_name: str | None) -> str:
    """schema.table, lower case, so main.t, warehouse.main.t and an unqualified t all count once."""
    parts = [p.strip("\"`").lower() for p in _NAME_PART.findall(name)]
    if len(parts) == 1:
        parts = [(schema_name or "main").lower(), parts[0]]
    return ".".join(parts[-2:])


def _datasets_created() -> int:
    """Distinct tables created by the learner: finished CREATE TABLE and CREATE TABLE AS statements in the
    query history (temporary tables excluded), plus tables made with the Catalog's Create table dialog."""
    keys: set[str] = set()

    def from_history() -> int:
        rows = _peek(history.DB_PATH, "select schema_name, statement from history where status = 'FINISHED' and statement like '%create%table%'")
        for schema_name, statement in rows:
            for m in _CREATE_TABLE.finditer(_COMMENTS.sub("", statement)):
                if not m.group(1):
                    keys.add(_table_key(m.group(2), schema_name))
        return 0

    def from_catalog() -> int:
        keys.update(_table_key(fqn, None) for (fqn,) in _peek(catalog.DB_PATH, "select distinct fqn from events where operation = 'CREATE TABLE'"))
        return 0

    _safe("history tables", from_history)
    _safe("catalog events", from_catalog)
    return len(keys)


def _active_days() -> set[date]:
    """Local calendar days with learn activity or at least one statement in the query history."""
    days = {date.fromisoformat(d) for d in store.activity_days()}
    cutoff = (datetime.now(timezone.utc) - timedelta(days=STREAK_WINDOW_DAYS)).isoformat()

    def from_history() -> int:
        for (minute,) in _peek(history.DB_PATH, "select distinct substr(started_at, 1, 16) from history where started_at >= ?", (cutoff,)):
            days.add(datetime.strptime(minute, "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc).astimezone().date())
        return 0

    _safe("history days", from_history)
    return days


def _streak() -> int:
    """Consecutive active days ending today. A streak that reached yesterday stays alive until today ends."""
    days = _active_days()
    day = date.today()
    if day not in days:
        day -= timedelta(days=1)
    n = 0
    while day in days:
        n += 1
        day -= timedelta(days=1)
    return n


def _jobs_seen(pid: str, kind: str | None = None) -> list[dict[str, Any]]:
    """The jobs (of one kind) person `pid` may see: another person's job, its schedule and its runs do not count towards an achievement of theirs."""
    every = [j for j in jobs.list_jobs() if kind is None or j["kind"] == kind]
    shown = rbac.visible(pid, "job", [str(j["id"]) for j in every])
    return [j for j in every if str(j["id"]) in shown]


def _measures(pid: str, done: set[tuple[str, str]], summary: dict[tuple[str, str], dict[str, Any]], wanted: set[str]) -> dict[str, int]:
    """The numbers the achievements still locked are computed from (workspace items count only when person `pid` can view them). A measure
    nobody asks for is not read, so a page whose remaining achievements are few does not scan the stores behind the ones already unlocked."""
    courses = loader.load()
    finished = [c for c in courses.values() if all((c.slug, lesson.slug) in done for lesson in c.lessons)]
    measures: dict[str, Callable[[], int]] = {
        "lessons_completed": lambda: len(done),
        "quizzes_passed": lambda: sum(1 for s in summary.values() if s["passed"]),
        "perfect_quizzes": lambda: sum(1 for s in summary.values() if s["best_score"] == 100),
        "courses_completed": lambda: len(finished),
        "demos_started": lambda: sum(1 for c in courses.values() if c.kind == "demo" and any((c.slug, lesson.slug) in done for lesson in c.lessons)),
        "tours_completed": lambda: sum(1 for c in finished if c.kind == "tour"),
        "day_streak": _streak,
        "datasets_created": _datasets_created,
        "queries_run": lambda: _safe("query history", lambda: history.search(
            text=None, status="FINISHED", engine=None, source=None, user=None, statement_id=None, min_duration_ms=None,
            max_duration_ms=None, since=None, limit=1, offset=0)[1]),
        "saved_queries": lambda: _safe("saved queries", lambda: len(rbac.visible(
            pid, "query", [q["id"] for q in queries.list_all(text=None, owner=None, favorite=False, modified_since=None)]))),
        "notebooks": lambda: _safe("notebooks", lambda: len(rbac.visible(
            pid, "notebook", [n["id"] for n in workspace.resources("modified", 100_000) if n["kind"] == "notebook"]))),
        "dashboards": lambda: _safe("dashboards", lambda: len(rbac.visible(pid, "dashboard", [d["id"] for d in dashboards.list_dashboards()]))),
        "dashboards_published": lambda: _safe("published dashboards", lambda: len(rbac.visible(
            pid, "dashboard", [d["id"] for d in dashboards.list_dashboards(published=True)]))),
        "alerts": lambda: _safe("alerts", lambda: len(rbac.visible(pid, "alert", [a["id"] for a in alerts.list_all(text=None, state=None, owner=None)], "CAN_RUN"))),
        "catalog_opened": lambda: _safe("catalog recents", lambda: len(catalog.recents(governance.current_principal()["username"], 1))),
        "job_runs": lambda: _safe("job runs", lambda: jobs.count_runs([j["id"] for j in _jobs_seen(pid, "job")], "success")),
        "pipeline_runs": lambda: _safe("pipeline runs", lambda: jobs.count_runs([j["id"] for j in _jobs_seen(pid, "pipeline")], "success")),
        "scheduled_jobs": lambda: _safe("scheduled jobs", lambda: sum(1 for j in _jobs_seen(pid) if j["schedule"])),
        "dbt_runs": lambda: _safe("dbt runs", lambda: sum(1 for r in jobs.list_dbt_runs(200) if r["status"] == "success")),
    }
    return {name: measure() for name, measure in measures.items() if name in wanted}


def _state(pid: str) -> tuple[dict[str, int], list[dict[str, Any]], list[dict[str, Any]]]:
    """Evaluate achievements, persisting unlocks. Returns (counts, achievements, newly unlocked). Only achievements not unlocked yet are
    measured, and nothing is written when none of them reached its target."""
    courses = loader.load()
    lessons = {(c.slug, lesson.slug) for c in courses.values() for lesson in c.lessons}
    done = set(store.completions()) & lessons
    summary = {key: s for key, s in store.quiz_summary().items() if key in lessons}
    unlocked_at = store.unlocked()
    locked = [a for a in ACHIEVEMENTS if a.id not in unlocked_at]
    m = _measures(pid, done, summary, {a.measure for a in locked})
    reached = [a.id for a in locked if m[a.measure] >= a.target]
    fresh = set(store.unlock(reached)) if reached else set()
    if fresh:
        unlocked_at = store.unlocked()
    achievements = [{
        "id": a.id, "group": a.group, "title": a.title, "description": a.description, "target": a.target,
        "current": a.target if a.id in unlocked_at else min(m[a.measure], a.target),
        "unlocked_at": unlocked_at.get(a.id),
    } for a in ACHIEVEMENTS]
    stats = {"achievements_unlocked": sum(1 for a in achievements if a["unlocked_at"]), "achievements_total": len(achievements)}
    return stats, achievements, [a for a in achievements if a["id"] in fresh]


def _new(fresh: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [{"id": a["id"], "title": a["title"], "description": a["description"]} for a in fresh]


# ---------------------------------------------------------------- content lookups

def _content() -> dict[str, loader.Course]:
    try:
        return loader.load()
    except loader.ContentError as e:
        raise HTTPException(status_code=500, detail=f"Learn content is invalid: {e}") from e


def _course(slug: str) -> loader.Course:
    course = _content().get(slug)
    if course is None:
        raise HTTPException(status_code=404, detail="course not found")
    return course


def _lesson(course: loader.Course, slug: str) -> tuple[int, loader.Lesson]:
    for i, lesson in enumerate(course.lessons):
        if lesson.slug == slug:
            return i, lesson
    raise HTTPException(status_code=404, detail="lesson not found")


def _start_lesson(course: loader.Course, done: set[tuple[str, str]]) -> str:
    """The lesson a card opens: the first one not completed yet, or the first lesson once the course is finished."""
    return next((lesson.slug for lesson in course.lessons if (course.slug, lesson.slug) not in done), course.lessons[0].slug)


def _course_summary(course: loader.Course, done: set[tuple[str, str]]) -> dict[str, Any]:
    completed = sum(1 for lesson in course.lessons if (course.slug, lesson.slug) in done)
    return {
        "slug": course.slug, "title": course.title, "summary": course.summary, "kind": course.kind, "category": course.category,
        "level": course.level, "color": course.color, "icon": course.icon, "minutes": course.minutes,
        "lesson_count": len(course.lessons), "completed_count": completed, "percent": round(100 * completed / len(course.lessons)),
        "start_lesson": _start_lesson(course, done),
    }


# ---------------------------------------------------------------- routes

@router.get("", **bounded("the courses are content files shipped with the application (app/learn_content), not user data"))
def overview(p: dict[str, Any] = Depends(current_principal)):
    courses = _content()
    done = set(store.completions())
    _, _, fresh = _state(p["id"])
    return {"courses": [_course_summary(c, done) for c in courses.values()], "new_achievements": _new(fresh)}


@router.get("/achievements", **bounded("the achievements are a fixed list defined in code (ACHIEVEMENTS)"))
def achievements(p: dict[str, Any] = Depends(current_principal)):
    _content()
    stats, items, fresh = _state(p["id"])
    return {"stats": stats, "achievements": items, "new_achievements": _new(fresh)}


@router.get("/sample-data")
def sample_data(course: str, p: dict[str, Any] = Depends(current_principal)):
    """Whether the practice queries of `course` read the tutorial tables, whether those exist yet and whether the caller may make them."""
    tables = re.compile(r"\b(" + "|".join(learn_data.table_names()) + r")\b")
    needed = any(b["type"] == "sql" and tables.search(b["sql"]) for lesson in _course(course).lessons for b in lesson.blocks)
    return {**learn_data.status(), "needed": needed, "can_load": rbac.has_any(p["id"], "catalog.write", "admin.manage")}


@router.post("/sample-data")
def load_sample_data(p: dict[str, Any] = Depends(current_principal)):
    """Make the tutorial tables that are missing (idempotent). The write gate (read-only roles) and the catalog's CAN_EDIT on the schema decide who may."""
    return learn_data.load(p)


@router.get("/courses/{course_slug}")
def course_detail(course_slug: str):
    course = _course(course_slug)
    done = store.completions()
    quizzes = store.quiz_summary()
    lessons = []
    for lesson in course.lessons:
        key = (course.slug, lesson.slug)
        q = quizzes.get(key)
        lessons.append({
            "slug": lesson.slug, "title": lesson.title, "summary": lesson.summary, "minutes": lesson.minutes, "section": lesson.section,
            "question_count": len(lesson.quiz), "practice_count": lesson.practice_count, "completed": key in done,
            "completed_at": done.get(key), "best_score": q["best_score"] if q else None, "quiz_passed": bool(q and q["passed"]),
        })
    return {**_course_summary(course, set(done)), "learn": list(course.learn), "lessons": lessons}


@router.get("/courses/{course_slug}/lessons/{lesson_slug}")
def lesson_detail(course_slug: str, lesson_slug: str):
    course = _course(course_slug)
    index, lesson = _lesson(course, lesson_slug)
    key = (course.slug, lesson.slug)
    completed_at = store.completions().get(key)
    q = store.quiz_summary().get(key)

    def link(other: loader.Lesson | None) -> dict[str, str] | None:
        return {"slug": other.slug, "title": other.title} if other else None

    return {
        **loader.public_lesson(lesson),
        "course": {"slug": course.slug, "title": course.title, "kind": course.kind},
        "index": index, "total": len(course.lessons),
        "prev": link(course.lessons[index - 1] if index > 0 else None),
        "next": link(course.lessons[index + 1] if index + 1 < len(course.lessons) else None),
        "progress": {"completed": completed_at is not None, "completed_at": completed_at,
                     "attempts": q["attempts"] if q else 0, "best_score": q["best_score"] if q else None,
                     "quiz_passed": bool(q and q["passed"])},
    }


class QuizIn(BaseModel):
    answers: list[list[int]]


def _course_done(course: loader.Course) -> bool:
    done = store.completions()
    return all((course.slug, lesson.slug) in done for lesson in course.lessons)


@router.post("/courses/{course_slug}/lessons/{lesson_slug}/quiz")
def submit_quiz(course_slug: str, lesson_slug: str, body: QuizIn, p: dict[str, Any] = Depends(current_principal)):
    course = _course(course_slug)
    _, lesson = _lesson(course, lesson_slug)
    if not lesson.quiz:
        raise HTTPException(status_code=409, detail="this lesson has no quiz")
    try:
        result = loader.grade(lesson, body.answers)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    store.add_attempt(course.slug, lesson.slug, result["score"], result["passed"], body.answers)
    if result["passed"]:
        store.complete(course.slug, lesson.slug)
    _, _, fresh = _state(p["id"])
    return {**result, "lesson_completed": (course.slug, lesson.slug) in store.completions(),
            "course_completed": _course_done(course), "new_achievements": _new(fresh)}


@router.post("/courses/{course_slug}/lessons/{lesson_slug}/complete")
def complete_lesson(course_slug: str, lesson_slug: str, p: dict[str, Any] = Depends(current_principal)):
    course = _course(course_slug)
    _, lesson = _lesson(course, lesson_slug)
    q = store.quiz_summary().get((course.slug, lesson.slug))
    if lesson.quiz and not (q and q["passed"]):
        raise HTTPException(status_code=409, detail=f"Pass the quiz ({lesson.pass_mark} percent) to complete this lesson")
    completed_at = store.complete(course.slug, lesson.slug)
    _, _, fresh = _state(p["id"])
    return {"completed": True, "completed_at": completed_at, "course_completed": _course_done(course), "new_achievements": _new(fresh)}


class FeedbackIn(BaseModel):
    page: Literal["learn", "achievements", "course", "lesson"]
    course: str | None = None
    lesson: str | None = None
    rating: Literal["up", "down"] | None = None
    message: str = Field("", max_length=2000)


@router.post("/feedback")
def send_feedback(body: FeedbackIn):
    """Store feedback about a page, a demo or course, or one lesson. Needs a rating, a message or both."""
    message = body.message.strip()
    if body.rating is None and not message:
        raise HTTPException(status_code=400, detail="Add a rating or a message")
    scope = body.page
    if body.page in ("course", "lesson"):
        course = _course(body.course or "")
        scope = course.slug
        if body.page == "lesson":
            _, lesson = _lesson(course, body.lesson or "")
            scope = f"{course.slug}/{lesson.slug}"
    store.add_feedback(scope, body.rating, message)
    return {"saved": True}
