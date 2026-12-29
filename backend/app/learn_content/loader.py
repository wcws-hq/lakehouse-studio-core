# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Learn content: courses and lessons authored as markdown files in this folder.

Layout
    learn_content/<course-slug>/course.yaml
    learn_content/<course-slug>/<NN>-<lesson-slug>.md

course.yaml keys
    title, summary   required
    kind             "course" (default), "tutorial" (a short, hands-on guide), "demo" (a guided example with a
                     landing page) or "tour" (a walk through a page of the app). The Learn page groups cards by kind:
                     Take a course, Explore interactive demos, Product tours and Interactive Learning.
    category         label above the title on the card, for example "Data analyst"
    level            for example "Beginner"
    color            cover gradient: purple, blue, green, orange, pink or teal
    icon             cover icon: sql, dbt, dashboard, jobs, catalog or spark
    order            position on the Learn page (default 100)
    learn            demos only: list of "What you'll learn" bullets shown on the demo landing page
  Lessons are the *.md files of the folder in file name order. A lesson's slug is its file name without
  the numeric prefix, so 02-filtering.md is the lesson "filtering".

Lesson file: YAML front matter between two "---" lines, then a markdown body.
    title, summary, minutes   required
    section                   optional heading that groups consecutive lessons in the lesson outline
    pass_mark                 percent needed to pass the quiz (default 70)
    quiz                      optional list of questions:
        - question: text
          choices: [text, text, ...]
          answer: [1]         0-based indexes of the correct choices. One index is single choice,
                              several are multiple choice (all of them, and nothing else, must be picked)
          explanation: text   shown to the learner only after they submit the quiz

Body: GitHub flavoured markdown. A fenced block whose info string is `sql run` becomes a runnable block
(a Run button with an inline result table). Every runnable statement must be read-only or write only to
the scratch schema `learn`, which this loader enforces, so a lesson can never damage the sample
warehouse. All other fenced blocks stay plain markdown. Fences of runnable blocks must start at column 0.

Answer keys never leave this module: `public_lesson` builds the browser payload without them and
`grade` is the only code that reads them.
"""
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent
DEFAULT_PASS_MARK = 70
COLORS = ("purple", "blue", "green", "orange", "pink", "teal")
ICONS = ("sql", "dbt", "dashboard", "jobs", "catalog", "spark")
KINDS = ("course", "tutorial", "demo", "tour")
RESERVED_SLUGS = ("achievements",)


class ContentError(ValueError):
    """A course or lesson file does not follow the content format."""


@dataclass(frozen=True)
class Question:
    question: str
    choices: tuple[str, ...]
    answer: frozenset[int]
    explanation: str

    @property
    def multiple(self) -> bool:
        return len(self.answer) > 1


@dataclass(frozen=True)
class Lesson:
    slug: str
    title: str
    summary: str
    minutes: int
    pass_mark: int
    blocks: tuple[dict[str, str], ...]
    quiz: tuple[Question, ...]
    section: str

    @property
    def practice_count(self) -> int:
        return sum(1 for b in self.blocks if b["type"] == "sql")


@dataclass(frozen=True)
class Course:
    slug: str
    title: str
    summary: str
    kind: str
    category: str
    level: str
    color: str
    icon: str
    order: int
    lessons: tuple[Lesson, ...]
    learn: tuple[str, ...]

    @property
    def minutes(self) -> int:
        return sum(lesson.minutes for lesson in self.lessons)


# ---------------------------------------------------------------- runnable SQL safety

_READ_START = ("select", "with", "describe", "show", "summarize", "explain", "from", "values")
_WRITE_WORDS = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|copy|attach|detach|install|load|export|import|call|pragma|merge)\b", re.I)
_SCRATCH_SCHEMA = re.compile(r"create\s+schema\s+if\s+not\s+exists\s+learn", re.I)
_SCRATCH_CTAS = re.compile(r"create\s+or\s+replace\s+(?:table|view)\s+learn\.\w+\s+as\s", re.I)
_SCRATCH_DROP = re.compile(r"drop\s+(?:table|view)\s+if\s+exists\s+learn\.\w+", re.I)
_COMMENTS = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)


def _check_runnable(sql: str, where: str) -> None:
    statements = [s.strip() for s in _COMMENTS.sub("", sql).split(";") if s.strip()]
    if not statements:
        raise ContentError(f"{where}: runnable SQL block is empty")
    for s in statements:
        if _SCRATCH_SCHEMA.fullmatch(s) or _SCRATCH_DROP.fullmatch(s):
            continue
        ctas = _SCRATCH_CTAS.match(s)
        if ctas:
            if _WRITE_WORDS.search(s[ctas.end():]):
                raise ContentError(f"{where}: the query inside a scratch CREATE TABLE must be read-only")
            continue
        if not s.lower().startswith(_READ_START) or _WRITE_WORDS.search(s):
            raise ContentError(f"{where}: runnable SQL must be read-only or write only to schema learn: {s[:60]!r}")


# ---------------------------------------------------------------- parsing

_FENCE = re.compile(r"^```(\S*)[ \t]*(.*)$")


def _split_blocks(body: str, where: str) -> tuple[dict[str, str], ...]:
    blocks: list[dict[str, str]] = []
    text: list[str] = []
    lines = body.strip("\n").split("\n")
    i = 0

    def flush() -> None:
        chunk = "\n".join(text).strip("\n")
        if chunk.strip():
            blocks.append({"type": "markdown", "text": chunk})
        text.clear()

    while i < len(lines):
        m = _FENCE.match(lines[i])
        if not m:
            text.append(lines[i])
            i += 1
            continue
        end = next((j for j in range(i + 1, len(lines)) if lines[j].rstrip() == "```"), None)
        if end is None:
            raise ContentError(f"{where}: unclosed code fence starting at body line {i + 1}")
        if m.group(1) == "sql" and m.group(2).split()[:1] == ["run"]:
            flush()
            sql = "\n".join(lines[i + 1:end]).strip()
            _check_runnable(sql, f"{where}, body line {i + 1}")
            blocks.append({"type": "sql", "sql": sql})
        else:
            text.extend(lines[i:end + 1])
        i = end + 1
    flush()
    return tuple(blocks)


def _question(raw: Any, where: str) -> Question:
    if not isinstance(raw, dict):
        raise ContentError(f"{where}: a quiz entry must be a mapping")
    text, choices, answer, explanation = (raw.get(k) for k in ("question", "choices", "answer", "explanation"))
    if not isinstance(text, str) or not text.strip():
        raise ContentError(f"{where}: question text is missing")
    if not isinstance(choices, list) or len(choices) < 2 or not all(isinstance(c, str) and c.strip() for c in choices):
        raise ContentError(f"{where}: needs at least two text choices")
    if not isinstance(answer, list) or not answer or len(set(answer)) != len(answer) or \
            not all(isinstance(a, int) and not isinstance(a, bool) and 0 <= a < len(choices) for a in answer):
        raise ContentError(f"{where}: answer must list unique 0-based choice indexes")
    if not isinstance(explanation, str) or not explanation.strip():
        raise ContentError(f"{where}: explanation is missing")
    return Question(text.strip(), tuple(c.strip() for c in choices), frozenset(answer), explanation.strip())


_FRONT = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*\n(.*)\Z", re.S)


def _lesson(path: Path) -> Lesson:
    where = f"{path.parent.name}/{path.name}"
    m = _FRONT.match(path.read_text(encoding="utf-8"))
    if not m:
        raise ContentError(f"{where}: missing YAML front matter between --- lines")
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError as e:
        raise ContentError(f"{where}: invalid front matter: {e}") from e
    if not isinstance(meta, dict):
        raise ContentError(f"{where}: front matter must be a mapping")
    for key in ("title", "summary"):
        if not isinstance(meta.get(key), str) or not meta[key].strip():
            raise ContentError(f"{where}: front matter needs {key}")
    if not isinstance(meta.get("minutes"), int) or meta["minutes"] < 1:
        raise ContentError(f"{where}: front matter needs minutes (a positive integer)")
    pass_mark = meta.get("pass_mark", DEFAULT_PASS_MARK)
    if not isinstance(pass_mark, int) or not 1 <= pass_mark <= 100:
        raise ContentError(f"{where}: pass_mark must be between 1 and 100")
    raw_quiz = meta.get("quiz") or []
    if not isinstance(raw_quiz, list):
        raise ContentError(f"{where}: quiz must be a list")
    quiz = tuple(_question(q, f"{where} quiz #{n}") for n, q in enumerate(raw_quiz, 1))
    slug = re.sub(r"^\d+-", "", path.stem)
    return Lesson(slug, meta["title"].strip(), meta["summary"].strip(), meta["minutes"], pass_mark,
                  _split_blocks(m.group(2), where), quiz, str(meta.get("section", "")).strip())


def _course(folder: Path) -> Course:
    if folder.name in RESERVED_SLUGS:
        raise ContentError(f"{folder.name}: this slug is reserved for a Learn page")
    where = f"{folder.name}/course.yaml"
    try:
        meta = yaml.safe_load((folder / "course.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as e:
        raise ContentError(f"{where}: cannot read: {e}") from e
    if not isinstance(meta, dict):
        raise ContentError(f"{where}: must be a mapping")
    for key in ("title", "summary"):
        if not isinstance(meta.get(key), str) or not meta[key].strip():
            raise ContentError(f"{where}: needs {key}")
    kind, color, icon = meta.get("kind", "course"), meta.get("color", "blue"), meta.get("icon", "sql")
    for key, value, allowed in (("kind", kind, KINDS), ("color", color, COLORS), ("icon", icon, ICONS)):
        if value not in allowed:
            raise ContentError(f"{where}: {key} must be one of {', '.join(allowed)}")
    lessons = tuple(_lesson(p) for p in sorted(folder.glob("*.md")))
    if not lessons:
        raise ContentError(f"{folder.name}: no lesson files")
    slugs = [lesson.slug for lesson in lessons]
    if len(set(slugs)) != len(slugs):
        raise ContentError(f"{folder.name}: duplicate lesson slugs")
    learn = meta.get("learn") or []
    if not isinstance(learn, list) or not all(isinstance(x, str) and x.strip() for x in learn):
        raise ContentError(f"{where}: learn must be a list of texts")
    if learn and kind != "demo":
        raise ContentError(f"{where}: only demos have a learn list")
    return Course(folder.name, meta["title"].strip(), meta["summary"].strip(), kind, str(meta.get("category", "")).strip(),
                  str(meta.get("level", "")).strip(), color, icon, int(meta.get("order", 100)), lessons, tuple(x.strip() for x in learn))


_lock = threading.Lock()
_cache: tuple[tuple[tuple[str, int], ...], dict[str, Course]] | None = None


def _signature() -> tuple[tuple[str, int], ...]:
    files = [*ROOT.glob("*/course.yaml"), *ROOT.glob("*/*.md")]
    return tuple(sorted((str(p), p.stat().st_mtime_ns) for p in files))


def load() -> dict[str, Course]:
    """All courses keyed by slug, ordered by their `order` then title. Reloads when a content file changes."""
    global _cache
    sig = _signature()
    with _lock:
        if _cache is None or _cache[0] != sig:
            courses = [_course(p.parent) for p in sorted(ROOT.glob("*/course.yaml"))]
            courses.sort(key=lambda c: (c.order, c.title))
            _cache = (sig, {c.slug: c for c in courses})
        return _cache[1]


# ---------------------------------------------------------------- quizzes

def public_lesson(lesson: Lesson) -> dict[str, Any]:
    """Browser payload of a lesson. Contains no answers and no explanations."""
    quiz = None
    if lesson.quiz:
        quiz = {"pass_mark": lesson.pass_mark,
                "questions": [{"question": q.question, "choices": list(q.choices), "multiple": q.multiple} for q in lesson.quiz]}
    return {"slug": lesson.slug, "title": lesson.title, "summary": lesson.summary, "minutes": lesson.minutes,
            "blocks": list(lesson.blocks), "quiz": quiz}


def grade(lesson: Lesson, answers: list[list[int]]) -> dict[str, Any]:
    """Score one submission: a list of picked choice indexes per question."""
    if len(answers) != len(lesson.quiz):
        raise ValueError(f"expected answers for {len(lesson.quiz)} questions, got {len(answers)}")
    results = []
    for q, picked in zip(lesson.quiz, answers):
        if any(not 0 <= i < len(q.choices) for i in picked):
            raise ValueError("an answer refers to a choice that does not exist")
        results.append({"correct": set(picked) == q.answer, "explanation": q.explanation})
    correct = sum(r["correct"] for r in results)
    score = round(100 * correct / len(results))
    return {"score": score, "correct": correct, "total": len(results), "pass_mark": lesson.pass_mark,
            "passed": score >= lesson.pass_mark, "results": results}
