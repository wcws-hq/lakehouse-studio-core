# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The documentation served by the in-app Help center: markdown files in the repository's `docs/` directory.

One place decides which files exist, in which order they are listed and how they are searched:

* `docs_dir()` is `LAKEHOUSE_DOCS_DIR` when set, else `docs/` at the repository root (next to `backend/` and `frontend/`).
* `GROUPS` is the fixed display order. A file named there is listed in that position and may be absent (the Help center
  simply does not show it). Any other `docs/*.md` file is appended after the named ones, alphabetically by slug, in the
  group `EXTRA_GROUP`.
* A slug is a file name without `.md`. It is only ever looked up in the directory listing, never joined into a path, so a
  request cannot reach a file outside the directory.
* Each document starts with a single `# Title` line. Headings get GitHub style anchors (`anchor()`), which the Help page
  mirrors in `frontend/src/components/help/anchors.ts`: keep the two in step.
"""
from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

# (group title, slugs in order). The Help center shows documents in exactly this order.
GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Get started", ("getting-started", "concepts")),
    ("Work with data", ("sql-editor", "dashboard-visualizations", "dashboard-trash-and-files", "dashboard-pdf", "ai-functions", "catalog", "managed-postgresql", "ingestion", "dbt", "notebooks", "jobs", "vyx", "knowledge-graph", "data-quality")),
    ("Document intelligence", ("docintel-guide", "docintel", "docintel-sql")),
    ("Administer", ("governance", "environments", "account-console", "sign-in-and-accounts", "access-requests", "sso-setup", "scim", "security-guide", "ai-governance", "operations", "diagnostics")),
    ("Build and extend", ("sdk-cli", "rest-conventions", "jobs-api", "clusters-api", "secrets", "onboarding-contract")),
    ("Deploy and license", ("deploy", "licensing")),
    ("Reference", ("faq",)),
)
EXTRA_GROUP = "More"

_FENCE = re.compile(r"^\s{0,3}(```|~~~)")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_NOT_PROSE = re.compile(r"^\s*(?:[|>#]|[-*+]\s|\d+[.)]\s|-{3,}|\*{3,}|_{3,})")  # table rows, quotes, headings, list items and rules do not describe a document
SUMMARY_LIMIT = 240
_TERM = re.compile(r"[a-z0-9_][a-z0-9_./-]*")
MAX_TERMS = 8
MAX_RESULTS = 30
MAX_PER_DOC = 4


def docs_dir() -> Path:
    override = os.environ.get("LAKEHOUSE_DOCS_DIR", "").strip()
    return Path(override).expanduser() if override else Path(__file__).resolve().parents[2] / "docs"


def plain(text: str) -> str:
    """Heading or paragraph text without inline markdown markers (code ticks, emphasis, link targets)."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return text.replace("`", "").replace("*", "").strip()


def anchor(text: str) -> str:
    """The id of a heading: lower case, only letters, digits, `_`, `-` and spaces kept, spaces become hyphens."""
    return re.sub(r"[^a-z0-9_ -]", "", plain(text).lower()).replace(" ", "-")


@dataclass(frozen=True)
class Section:
    heading: str
    anchor: str
    level: int
    text: str  # body up to the next heading, markdown markers kept except fences


@dataclass(frozen=True)
class Doc:
    slug: str
    title: str
    group: str
    markdown: str
    summary: str
    sections: tuple[Section, ...] = field(default_factory=tuple)

    @property
    def headings(self) -> list[dict]:
        return [{"level": s.level, "text": s.heading, "anchor": s.anchor} for s in self.sections if s.level > 1]


def _parse(slug: str, group: str, markdown: str) -> Doc:
    title, sections, summary = "", [], ""
    heading, level, body, fenced = None, 0, [], False

    def close() -> None:
        if heading is not None:
            sections.append(Section(heading, anchor(heading), level, "\n".join(body).strip()))

    for line in markdown.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
            continue
        m = None if fenced else _HEADING.match(line)
        if m:
            close()
            heading, level, body = plain(m.group(2)), len(m.group(1)), []
            if level == 1 and not title:
                title = heading
            continue
        body.append(line)
        if not summary and not fenced and heading and level == 1 and line.strip() and not _NOT_PROSE.match(line):
            summary = plain(line)
    close()
    return Doc(slug, title or slug.replace("-", " ").capitalize(), group, markdown, _clip(summary), tuple(sections))


def _clip(text: str, limit: int = SUMMARY_LIMIT) -> str:
    """`text` cut at a word boundary to at most `limit` characters, with "..." when something was left out."""
    if len(text) <= limit:
        return text
    return text[: limit - 3].rsplit(" ", 1)[0].rstrip(",.;:") + "..."


_lock = threading.Lock()
_cache: dict[str, tuple[tuple[int, int], Doc]] = {}  # slug -> ((mtime_ns, size), parsed)


def _order(found: set[str]) -> list[tuple[str, str]]:
    ordered = [(slug, title) for title, slugs in GROUPS for slug in slugs if slug in found]
    named = {s for s, _ in ordered}
    return ordered + [(slug, EXTRA_GROUP) for slug in sorted(found - named)]


def missing() -> list[str]:
    """Documents named in GROUPS that are not on disk (other authors may not have written them yet)."""
    found = {p.stem for p in docs_dir().glob("*.md")}
    return [slug for _, slugs in GROUPS for slug in slugs if slug not in found]


def all_docs() -> list[Doc]:
    """Every document in display order. Files are re-read only when their size or modification time changed."""
    root = docs_dir()
    files = {p.stem: p for p in root.glob("*.md") if p.is_file() and _SLUG.match(p.stem)} if root.is_dir() else {}
    out: list[Doc] = []
    with _lock:
        for stale in set(_cache) - set(files):
            del _cache[stale]
        for slug, group in _order(set(files)):
            stat = files[slug].stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
            hit = _cache.get(slug)
            if hit is None or hit[0] != stamp or hit[1].group != group:
                hit = (stamp, _parse(slug, group, files[slug].read_text(encoding="utf-8")))
                _cache[slug] = hit
            out.append(hit[1])
    return out


def get(slug: str) -> tuple[Doc, Doc | None, Doc | None] | None:
    """(document, previous, next) for a slug that is in the directory listing, else None."""
    docs = all_docs()
    for i, d in enumerate(docs):
        if d.slug == slug:
            return d, docs[i - 1] if i > 0 else None, docs[i + 1] if i + 1 < len(docs) else None
    return None


def terms_of(query: str) -> list[str]:
    seen: list[str] = []
    for t in _TERM.findall(query.lower()):
        t = t.strip("./-")
        if len(t) >= 2 and t not in seen:
            seen.append(t)
    return seen[:MAX_TERMS]


def _snippet(text: str, terms: list[str], width: int = 220) -> str:
    flat = re.sub(r"\s+", " ", plain(re.sub(r"^[#>|\-\s]+", "", text, flags=re.M)).replace("|", " ")).strip()
    low = flat.lower()
    at = min((i for i in (low.find(t) for t in terms) if i >= 0), default=0)
    start = max(0, at - width // 3)
    if start > 0:
        start = flat.rfind(" ", 0, start) + 1 or start
    end = min(len(flat), start + width)
    if end < len(flat):
        end = flat.rfind(" ", start, end) if flat.rfind(" ", start, end) > start else end
    return ("... " if start > 0 else "") + flat[start:end].strip() + (" ..." if end < len(flat) else "")


def search(query: str) -> tuple[list[str], list[dict]]:
    """Ranked sections for the query: (terms, hits). A section must contain every term (in its heading, body or document
    title); when nothing does, sections that contain any term are returned instead. Heading hits outweigh body hits."""
    terms = terms_of(query)
    if not terms:
        return [], []
    phrase = " ".join(terms)
    scored: list[tuple[float, Doc, Section, bool]] = []
    for doc in all_docs():
        title_low = doc.title.lower()
        for sec in doc.sections:
            head, body = sec.heading.lower(), sec.text.lower()
            found = [t for t in terms if t in head or t in body or t in title_low]
            if not found:
                continue
            score = 0.0
            for t in found:
                score += (12 if t in head else 0) + (6 if t in title_low else 0) + min(body.count(t), 5)
            if len(terms) > 1 and (phrase in head or phrase in body):
                score += 10
            if sec.level == 1:
                score += 4  # the title section is the document's front door
            scored.append((score, doc, sec, len(found) == len(terms)))
    pool = [s for s in scored if s[3]] or scored
    pool.sort(key=lambda s: (-s[0], s[1].slug, s[2].anchor))
    hits, per_doc = [], {}
    for score, doc, sec, _all in pool:
        if per_doc.get(doc.slug, 0) >= MAX_PER_DOC:
            continue
        per_doc[doc.slug] = per_doc.get(doc.slug, 0) + 1
        hits.append({"slug": doc.slug, "title": doc.title, "group": doc.group, "heading": sec.heading,
                     "anchor": "" if sec.level == 1 else sec.anchor, "snippet": _snippet(sec.text or sec.heading, terms), "score": round(score, 1)})
        if len(hits) >= MAX_RESULTS:
            break
    return terms, hits
