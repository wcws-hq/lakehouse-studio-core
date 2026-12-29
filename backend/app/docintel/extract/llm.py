# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The model-backed extractor.

The document is rendered as page-tagged text (tables as markdown rows), cut into windows that fit the model, and every window is sent to the model together with
the schema. The reply is parsed defensively (fences, chatter and unknown keys are dropped), checked against the JSON Schema of the output, and re-asked at most twice
when it is not valid. Answers of several windows are merged per field. Nothing here decides what is true: the engine grounds, normalizes, validates and scores every
candidate that comes back.

The model is reached only through `ctx.models`. Each answer is described by a `FieldCandidate`. The candidate of an array field is one candidate whose `value` is a
list of rows, in the same shape the rules extractor uses: `{"values": {column: raw}, "quote", "page", "confidence"}`, or `{"value", "quote", "page", "confidence"}` for scalars.
"""
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

from jsonschema import Draft202012Validator

from app.docintel import injection
from app.docintel.document import FURNITURE, Block, Document, block_markdown, normalize_text
from app.docintel.errors import DocIntelError
from app.docintel.extract import prompts, schema as schema_mod
from app.docintel.interfaces import ModelReply, RunContext, to_thread
from app.docintel.models import ExtractionSchema, ExtractOptions, FieldCandidate, FieldSpec

MAX_REPAIRS = 2  # re-asks after an unusable answer
TRUNCATED_AT = 0.95  # an unusable answer that used this share of the output budget ran into the limit: asking again would only repeat it
RESOLVED_AT = 0.6  # a scalar the model found with at least this confidence is not asked again in later windows
OUTPUT_SHARE = 0.6  # a call is planned to use at most this share of the output budget; larger field sets are split into groups
MAX_OVERLAP = 1500  # characters repeated at the start of the next window so a row or sentence on a boundary is seen whole
PAGE_MARKER = 16  # characters a "[page N]" line may add
_NULL_TEXT = {"", "null"}
_THINK = re.compile(r"<think>.*?</think>", re.S | re.I)
_FENCE = re.compile(r"```(?:json)?", re.I)
_PAGE_TAG = re.compile(r"\[page \d+\]")
_TABLE_SEPARATOR = re.compile(r"^\|?(?:\s*:?-{3,}:?\s*\|)+\s*$")


# ====================================================================== windows


@dataclass
class _Unit:
    page: int
    text: str


@dataclass
class Chunk:
    """One window of the document: what is sent to the model in one call."""
    index: int
    units: list[_Unit]
    overlap: int  # how many leading units repeat the previous window
    text: str
    redacted: str | None = None
    _norm: dict[int, str] | None = field(default=None, repr=False)

    @property
    def pages(self) -> list[int]:
        return sorted({u.page for u in self.units})

    @property
    def overlap_pages(self) -> set[int]:
        return {u.page for u in self.units[:self.overlap]}

    def page_of(self, quote: str | None) -> int | None:
        """The page of this window whose text contains the quote, or None."""
        q = normalize_text(quote or "")
        if len(q) < 2:
            return None
        if self._norm is None:
            by_page: dict[int, list[str]] = {}
            for u in self.units:
                by_page.setdefault(u.page, []).append(u.text)
            self._norm = {p: normalize_text("\n".join(t)) for p, t in by_page.items()}
        return next((p for p in sorted(self._norm) if q in self._norm[p]), None)


def _unit_text(b: Block) -> str:
    if b.type in FURNITURE:
        return b.text.strip()
    if b.type == "figure":
        f = b.figure
        return " ".join(x.strip() for x in (b.text, f.caption if f else None, f.description if f else None) if x and x.strip())
    return block_markdown(b)


def _hard_split(line: str, budget: int) -> list[str]:
    out = []
    while len(line) > budget:
        cut = line.rfind(" ", 0, budget)
        cut = cut if cut > budget // 2 else budget
        out.append(line[:cut])
        line = line[cut:].lstrip()
    return out + [line]


def _split(text: str, budget: int, table: bool) -> list[str]:
    """A block that is larger than a window is cut at line ends; a table repeats its header in every part so each part reads on its own."""
    if len(text) <= budget:
        return [text]
    lines = text.split("\n")
    head: list[str] = []
    if table:
        sep = next((i for i, ln in enumerate(lines) if _TABLE_SEPARATOR.match(ln.strip())), None)
        if sep is not None:
            head, lines = lines[:sep + 1], lines[sep + 1:]
    room = max(200, budget - sum(len(h) + 1 for h in head))
    parts: list[str] = []
    cur: list[str] = []
    size = 0
    for line in lines:
        for piece in _hard_split(line, room):
            if cur and size + len(piece) + 1 > room:
                parts.append("\n".join(head + cur))
                cur, size = [], 0
            cur.append(piece)
            size += len(piece) + 1
    if cur:
        parts.append("\n".join(head + cur))
    return parts


def _units(doc: Document, only_pages: set[int] | None, budget: int) -> list[_Unit]:
    out: list[_Unit] = []
    seen_furniture: set[str] = set()
    for b in sorted(doc.blocks, key=lambda x: x.order):
        if only_pages is not None and b.page not in only_pages:
            continue
        text = injection.neutralize(_unit_text(b))  # a line that reads like an instruction to the model is not shown to it
        if not text:
            continue
        if b.type in FURNITURE:  # a running header or footer is read once, not on every page
            key = normalize_text(text)
            if key in seen_furniture:
                continue
            seen_furniture.add(key)
        out.extend(_Unit(b.page, part) for part in _split(text, budget, b.type == "table"))
    return out


def _render(units: list[_Unit]) -> str:
    parts: list[str] = []
    last: int | None = None
    for u in units:
        if u.page != last:
            parts.append(f"[page {u.page}]")
            last = u.page
        parts.append(u.text)
    return "\n\n".join(parts)


def _tail(units: list[_Unit], budget: int, last_cap: int) -> list[_Unit]:
    """The end of a window that opens the next one: whole blocks up to `budget` characters, and the very last block even when it is longer, up to `last_cap`."""
    out: list[_Unit] = []
    total = 0
    for u in reversed(units):
        if total + len(u.text) > budget and not (not out and len(u.text) <= last_cap):
            break
        out.append(u)
        total += len(u.text)
    return out[::-1]


def build_chunks(doc: Document, *, max_chars: int, window_pages: int | None = None, only_pages: set[int] | None = None) -> list[Chunk]:
    """Windows of the document. One window when everything fits (and `window_pages`, when set, covers every page). Otherwise blocks are packed up to `max_chars`
    (and never across a `window_pages` boundary), a block is never cut when it fits, and a little text of the end of a window opens the next one."""
    units = _units(doc, only_pages, max(1000, max_chars - 4 * PAGE_MARKER))
    if not units:
        return []
    overlap = min(MAX_OVERLAP, max_chars // 12)
    window_of: dict[int, int] = {}
    if window_pages:
        window_of = {p: i // window_pages for i, p in enumerate(sorted({u.page for u in units}))}
    packed: list[tuple[list[_Unit], int]] = []
    cur: list[_Unit] = []
    n_overlap = 0
    size = 0
    for u in units:
        cost = len(u.text) + PAGE_MARKER
        crosses = bool(window_pages and cur and window_of[u.page] != window_of[cur[-1].page])
        if cur and (crosses or size + cost > max_chars):
            packed.append((cur, n_overlap))
            cur = _tail(cur, overlap, max_chars // 5)
            n_overlap = len(cur)
            size = sum(len(x.text) + PAGE_MARKER for x in cur)
            if cur and size + cost > max_chars:
                cur, n_overlap, size = [], 0, 0
        cur.append(u)
        size += cost
    packed.append((cur, n_overlap))
    return [Chunk(i, us, n, _render(us)) for i, (us, n) in enumerate(packed)]


# ====================================================================== replies


class _Invalid(Exception):
    """An answer that cannot be used; the message is shown to the model when it is asked again."""


def _scan_object(s: str, start: int) -> tuple[int, str | None]:
    """(index of the brace that closes the object opened at `start`, None) when it closes. (-1, text) when it never does: `text` is the object cut after its last
    complete value and closed, or None when not even one value is complete."""
    stack: list[str] = []
    in_str = esc = False
    cut: str | None = None
    for j in range(start, len(s)):
        c = s[j]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c in "{[":
            stack.append("}" if c == "{" else "]")
        elif c in "}]":
            if stack:
                stack.pop()
            if not stack:
                return j, None
            cut = s[start:j + 1] + "".join(reversed(stack))
    return -1, cut


def extract_json_object(content: str) -> tuple[dict[str, Any], bool]:
    """(the first balanced JSON object in `content`, whether it had to be closed because the answer was cut off). Reasoning blocks, code fences and chatter around
    the object are ignored. A cut-off answer keeps everything up to its last complete value."""
    s = _FENCE.sub("", _THINK.sub("", content or "")).strip()
    pos = 0
    problem = "the answer contains no JSON object"
    while (start := s.find("{", pos)) >= 0:
        end, cut = _scan_object(s, start)
        if end < 0:
            try:
                value = json.loads(cut) if cut else None
            except json.JSONDecodeError:
                value = None
            if isinstance(value, dict):
                return value, True
            raise _Invalid("the JSON object is not closed (the answer was cut off or has unbalanced braces)")
        try:
            value = json.loads(s[start:end + 1])
        except json.JSONDecodeError as e:
            problem = f"the answer is not valid JSON ({e.msg} at line {e.lineno} column {e.colno})"
            pos = end + 1
            continue
        if isinstance(value, dict):
            return value, False
        pos = end + 1
    raise _Invalid(problem)


def _prune(value: Any, node: dict[str, Any], path: str, dropped: list[str]) -> Any:
    """Removes every key that the JSON Schema `node` does not declare, at any depth."""
    if isinstance(value, dict) and isinstance(node.get("properties"), dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if k in node["properties"]:
                out[k] = _prune(v, node["properties"][k], f"{path}.{k}" if path else k, dropped)
            else:
                dropped.append(f"{path}.{k}" if path else k)
        return out
    if isinstance(value, list) and isinstance(node.get("items"), dict):
        return [_prune(v, node["items"], path, dropped) for v in value]
    return value


def _empty(node: dict[str, Any]) -> Any:
    """What 'nothing found' looks like for a schema node: the null wrapper of a field, an empty row list."""
    types = node.get("type")
    types = types if isinstance(types, list) else [types] if types else []
    if "null" in types or not types:
        return None
    if "object" in types:
        return {k: _empty(v) for k, v in (node.get("properties") or {}).items() if k in (node.get("required") or [])}
    if "array" in types:
        return []
    return 0 if "number" in types or "integer" in types else None


def _fix_confidence(node: Any) -> None:
    """Models write 0.9, 90 or "0.9" for a confidence; all mean the same, and a value that is not a number counts as no confidence."""
    if isinstance(node, dict):
        if "confidence" in node:
            c = node["confidence"]
            if isinstance(c, str):
                try:
                    c = float(c.strip().rstrip("%"))
                except ValueError:
                    c = 0.0
            if isinstance(c, (int, float)) and not isinstance(c, bool):
                c = c / 100 if 1 < c <= 100 else c
                node["confidence"] = min(1.0, max(0.0, float(c)))
        for v in node.values():
            _fix_confidence(v)
    elif isinstance(node, list):
        for v in node:
            _fix_confidence(v)


def parse_reply(content: str, out_schema: dict[str, Any]) -> tuple[dict[str, Any], list[str], bool]:
    """(answer, dropped keys, cut off). Raises `_Invalid` when the answer is not usable. Keys outside the schema are removed (strict output), fields the model left
    out count as 'not found', and the rest must satisfy the JSON Schema. An answer that was cut off is used when every field is present (the cut fell inside the last
    list, which then lacks its final rows); otherwise it is refused, because the missing fields were never answered."""
    obj, cut = extract_json_object(content)
    dropped: list[str] = []
    obj = _prune(obj, out_schema, "", dropped)
    props = out_schema.get("properties", {})
    missing = [k for k in props if k not in obj]
    if len(missing) == len(props):
        raise _Invalid("the answer has none of the fields of the schema; use the field names exactly as given")
    if cut and missing:
        raise _Invalid(f"the answer was cut off before the field{'s' if len(missing) > 1 else ''} {', '.join(missing[:3])}")
    for k in missing:
        obj[k] = _empty(props[k])
    for k, v in obj.items():  # the count only steers the model; an answer without it is as good as one with it
        if isinstance(v, dict) and isinstance(v.get("items"), list) and "count" in props[k].get("properties", {}):
            v.setdefault("count", len(v["items"]))
    _fix_confidence(obj)
    errors = sorted(Draft202012Validator(out_schema).iter_errors(obj), key=lambda e: [str(p) for p in e.absolute_path])
    if errors:
        lines = [f"- {'.'.join(str(p) for p in e.absolute_path) or '(answer)'}: {e.message[:200]}" for e in errors[:8]]
        raise _Invalid("the answer does not match the schema:\n" + "\n".join(lines))
    return obj, dropped, cut


# ====================================================================== candidates


def _blank(v: Any) -> bool:
    return v is None or (isinstance(v, str) and v.strip().lower() in _NULL_TEXT)


def _one_line(quote: Any, wanted: list[str]) -> str | None:
    """A quote the model spread over several lines (a label and its value, or a table row with its header) reduced to the one line that holds the most of the
    `wanted` texts, since a citation points at one line. A quote that is already one line, or whose lines hold none of them, is returned as it is."""
    if not isinstance(quote, str) or not quote.strip():
        return None
    lines = [ln.strip() for ln in quote.splitlines() if ln.strip()]
    if len(lines) < 2:
        return quote.strip()
    texts = [normalize_text(w) for w in wanted if w.strip()]
    best = max(lines, key=lambda ln: sum(t in normalize_text(ln) for t in texts))
    return best if any(t in normalize_text(best) for t in texts) else quote.strip()


def _has_placeholder(v: Any) -> bool:
    from app.docintel.pii import PLACEHOLDER

    if isinstance(v, str):
        return bool(PLACEHOLDER.search(v))
    if isinstance(v, dict):
        return any(_has_placeholder(x) for x in v.values())
    if isinstance(v, list):
        return any(_has_placeholder(x) for x in v)
    return False


def _scrub_quotes(node: Any, delimiter: str) -> None:
    """A quote is a citation, not data. Removes from it what a model sometimes copies along with the document text but that is not the document's: page tags and
    the block markers (the quote ends where the document did). A quote that repeats the instructions is dropped."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "quote" and isinstance(v, str):
                v = _PAGE_TAG.sub("", v)
                ends = [i for i in (v.find(f"END {delimiter}"), v.find(f"BEGIN {delimiter}")) if i >= 0]
                v = (v[:min(ends)] if ends else v).strip()
                node[k] = None if not v or prompts.leaks_instructions(v, delimiter) else v
            else:
                _scrub_quotes(v, delimiter)
    elif isinstance(node, list):
        for x in node:
            _scrub_quotes(x, delimiter)


def _leaks(v: Any, delimiter: str) -> bool:
    """Whether a value (quotes excluded, see `_scrub_quotes`) repeats the system prompt or the block marker."""
    if isinstance(v, str):
        return prompts.leaks_instructions(v, delimiter)
    if isinstance(v, dict):
        return any(_leaks(x, delimiter) for k, x in v.items() if k != "quote")
    if isinstance(v, list):
        return any(_leaks(x, delimiter) for x in v)
    return False


def row_content(row: Any) -> Any:
    """What a row says: its column values, or its single value."""
    if isinstance(row, dict):
        if isinstance(row.get("values"), dict):
            return row["values"]
        if "value" in row and "quote" in row:
            return row["value"]
    return row


def _row_key(row: Any) -> str:
    def norm(v: Any) -> Any:
        if isinstance(v, str):
            return normalize_text(v)
        if isinstance(v, dict):
            return {k: norm(x) for k, x in v.items() if not _blank(x)}
        return v

    return json.dumps(norm(row_content(row)), sort_keys=True, ensure_ascii=False, default=str)


@dataclass
class LlmOutcome:
    """What the model returned, with the bookkeeping the engine needs."""
    candidates: dict[str, list[FieldCandidate]] = field(default_factory=dict)
    asked: set[str] = field(default_factory=set)  # fields that got a valid answer from at least one window, null answers included
    failed: dict[str, str] = field(default_factory=dict)  # fields that never got a usable answer -> why
    redacted: set[str] = field(default_factory=set)  # fields whose answer was hidden personal data
    models: list[str] = field(default_factory=list)  # alias that answered each call
    warnings: list[str] = field(default_factory=list)
    calls: int = 0
    dropped_keys: int = 0

    def warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)


def _scalar_cost(spec: FieldSpec) -> int:
    return 60 + 40 * len(spec.fields) if spec.type == "object" else 60


def _cost(spec: FieldSpec) -> int:
    """A rough count of the output tokens a field needs, to plan how many fields one call can hold."""
    if spec.type != "array":
        return _scalar_cost(spec)
    return 12 * (30 + 18 * max(1, len(spec.fields)))


def _split_group(group: list[str], specs: dict[str, FieldSpec]) -> list[list[str]]:
    """A field group whose answer ran into the output limit, as two smaller groups: the lists apart from the single values, else halves."""
    lists = [f for f in group if specs[f].type == "array"]
    rest = [f for f in group if f not in lists]
    if lists and rest:
        return [rest, lists]
    mid = len(group) // 2
    return [group[:mid], group[mid:]]


def _groups(specs: dict[str, FieldSpec], fields: list[str], options: ExtractOptions) -> list[list[str]]:
    budget = int(options.max_output_tokens * OUTPUT_SHARE)
    groups: list[list[str]] = []
    cur: list[str] = []
    used = 0
    for f in fields:
        c = _cost(specs[f])
        if cur and used + c > budget:
            groups.append(cur)
            cur, used = [], 0
        cur.append(f)
        used += c
    if cur:
        groups.append(cur)
    return groups


def _with_row_counts(out_schema: dict[str, Any], specs: dict[str, FieldSpec]) -> dict[str, Any]:
    """Makes every list state `count`, the number of rows it will give, before its rows. A small model that has to commit to a number first stops at it; without
    the number, constrained decoding lets some models append empty rows until the output budget is spent."""
    for name, node in out_schema.get("properties", {}).items():
        if specs[name].type == "array":
            node["properties"] = {"count": {"type": "integer"}, **node["properties"]}
            node["required"] = ["count", *node["required"]]
    return out_schema


def _pages_of(cands: list[FieldCandidate]) -> set[int]:
    pages: set[int] = set()
    for c in cands:
        if c.page:
            pages.add(c.page)
        if isinstance(c.value, list):
            pages.update(r["page"] for r in c.value if isinstance(r, dict) and isinstance(r.get("page"), int))
    return pages


def _display(c: FieldCandidate) -> FieldCandidate:
    """A candidate as the verification prompt shows it: rows reduced to what they say, long lists cut."""
    value = c.value
    if isinstance(value, list):
        value = [row_content(r) for r in value[:40]]
    elif isinstance(value, dict):
        value = row_content(value)
    return FieldCandidate(value=value, quote=c.quote, page=c.page, source=c.source)


def _redact_any(v: Any, language: str | None) -> Any:
    from app.docintel.pii import redact_text

    if isinstance(v, str):
        return redact_text(v, language)
    if isinstance(v, dict):
        return {k: _redact_any(x, language) for k, x in v.items()}
    if isinstance(v, list):
        return [_redact_any(x, language) for x in v]
    return v


class LlmExtractor:
    id = "llm"
    label = "Language model"
    version = "llm-1"
    needs_model = True

    # ------------------------------------------------------------------ public

    async def extract(self, doc: Document, schema: ExtractionSchema, fields: list[str], options: ExtractOptions, ctx: RunContext) -> dict[str, list[FieldCandidate]]:
        out = await self.extract_detailed(doc, schema, fields, options, ctx)
        if out.failed and not out.asked:
            raise DocIntelError("model_output_invalid", next(iter(out.failed.values())), details={"fields": list(out.failed)})
        for w in out.warnings:
            ctx.warn(w)
        return out.candidates

    async def extract_detailed(self, doc: Document, schema: ExtractionSchema, fields: list[str], options: ExtractOptions, ctx: RunContext) -> LlmOutcome:
        """Like `extract`, but returns the whole `LlmOutcome`: which fields were answered or failed, which model answered and what to warn about. A field group whose
        answers stay unusable after the repair attempts is reported in `failed`; it never yields made-up values."""
        return await self._run(doc, schema, fields, options, ctx, seeds=None)

    async def verify(self, doc: Document, schema: ExtractionSchema, candidates: dict[str, list[FieldCandidate]], options: ExtractOptions, ctx: RunContext) -> LlmOutcome:
        """Second pass: shows the model the candidates found so far and asks it to check them against the text and give the correct value. The new answers are
        returned like `extract_detailed` does; `asked` holds every field that was answered, so a null answer is evidence against the candidate."""
        return await self._run(doc, schema, list(candidates), options, ctx, seeds=candidates)

    # ------------------------------------------------------------------ the loop

    async def _run(self, doc: Document, schema: ExtractionSchema, fields: list[str], options: ExtractOptions, ctx: RunContext, *,
                   seeds: dict[str, list[FieldCandidate]] | None) -> LlmOutcome:
        if ctx.models is None:
            raise DocIntelError("model_unavailable", "No model is connected to this run")
        specs = schema_mod.field_specs(schema)
        chosen = [f for f in fields if f in specs]
        out = LlmOutcome()
        if not chosen:
            return out
        field_pages: dict[str, set[int]] = {f: _pages_of(seeds[f]) for f in chosen} if seeds else {}
        only: set[int] | None = None
        if seeds and all(field_pages[f] for f in chosen):
            known = {p.number for p in doc.pages} or {b.page for b in doc.blocks}
            only = {q for p in set().union(*field_pages.values()) for q in (p - 1, p, p + 1) if q in known}
        chunks = build_chunks(doc, max_chars=options.max_chunk_chars, window_pages=options.window_pages, only_pages=only)
        if not chunks:
            out.warn("The document has no text for the model to read")
            return out
        groups = _groups(specs, chosen, options)
        state: dict[str, list[FieldCandidate]] = {f: [] for f in chosen}
        streak = [0] * len(groups)
        bad_pages: list[list[int]] = []
        reasons: dict[str, str] = {}
        for chunk in chunks:
            ctx.check()
            gi = 0
            while gi < len(groups):  # `groups` may grow while the loop runs, see the split below
                group = groups[gi]
                todo = [f for f in group if streak[gi] < 2 and self._wants(f, specs[f], state, out, chunk, field_pages, seeds is not None)]
                if not todo:
                    gi += 1
                    continue
                try:
                    obj = await self._call(doc, schema, specs, todo, chunk, len(chunks), options, ctx, out, seeds)
                except DocIntelError as e:
                    if e.code != "model_output_invalid":
                        raise
                    if e.details.get("truncated") and len(group) > 1:  # too much for one answer: ask for the pieces separately, here and in the windows to come
                        groups[gi:gi + 1] = _split_group(group, specs)
                        streak[gi:gi + 1] = [streak[gi]] * 2
                        continue
                    streak[gi] += 1
                    reasons.update({f: e.message for f in group})
                    bad_pages.append(chunk.pages)
                    gi += 1
                    continue
                streak[gi] = 0
                self._merge(obj, specs, todo, chunk, state, out)
                gi += 1
        out.failed = {f: reasons[f] for f in chosen if f not in out.asked and f in reasons}
        if bad_pages and out.asked:
            lost = sorted({p for pages in bad_pages for p in pages})
            where = f"page {lost[0]}" if len(lost) == 1 else f"pages {lost[0]} to {lost[-1]}"
            out.warn(f"The model gave no usable answer for {where}, so values there may be missing")
        out.candidates = {f: sorted(c, key=lambda x: -(x.confidence or 0)) for f, c in state.items() if c}
        return out

    @staticmethod
    def _wants(name: str, spec: FieldSpec, state: dict[str, list[FieldCandidate]], out: LlmOutcome, chunk: Chunk, field_pages: dict[str, set[int]], verifying: bool) -> bool:
        """Whether the window is asked about the field: arrays continue across windows; a scalar stops once it was found with confidence (extraction) or answered
        (verification, only in windows that show a page the candidate came from)."""
        if verifying:
            if name in out.asked and spec.type != "array":
                return False
            pages = field_pages.get(name)
            return not pages or bool(pages & set(chunk.pages))
        if spec.type == "array":
            return True
        return max((c.confidence or 0.0 for c in state[name]), default=-1.0) < RESOLVED_AT

    async def _call(self, doc: Document, schema: ExtractionSchema, specs: dict[str, FieldSpec], todo: list[str], chunk: Chunk, parts: int, options: ExtractOptions,
                    ctx: RunContext, out: LlmOutcome, seeds: dict[str, list[FieldCandidate]] | None) -> dict[str, Any]:
        text = chunk.text
        if options.redact_before_model:
            if chunk.redacted is None:
                from app.docintel.pii import redact_text

                chunk.redacted = await to_thread(redact_text, chunk.text, doc.language)
            text = chunk.redacted
        out_schema = _with_row_counts(schema_mod.llm_output_schema(schema, todo), specs)
        delimiter = prompts.new_delimiter(text)
        part = (chunk.index + 1, parts, chunk.pages[0], chunk.pages[-1]) if parts > 1 else None
        group_specs = [specs[f] for f in todo]
        if seeds is None:
            messages = prompts.extraction_messages(schema, group_specs, out_schema, text, delimiter, language=doc.language, part=part)
        else:
            shown = {f: [_display(c) for c in seeds[f]] for f in todo}
            if options.redact_before_model:
                shown = {f: [c.model_copy(update={"value": _redact_any(c.value, doc.language), "quote": _redact_any(c.quote, doc.language)}) for c in cs] for f, cs in shown.items()}
            messages = prompts.verify_messages(schema, group_specs, out_schema, shown, text, delimiter, language=doc.language, part=part)
        obj, dropped, alias = await self._ask(messages, out_schema, delimiter, options, ctx, out)
        out.models.append(alias)
        if dropped:
            out.dropped_keys += len(dropped)
        _scrub_quotes(obj, delimiter)
        if _leaks(obj, delimiter):
            out.warn("The model repeated its instructions in an answer; that answer was discarded")
            return {f: _empty(out_schema["properties"][f]) for f in todo}
        return obj

    async def _ask(self, messages: list[dict[str, str]], out_schema: dict[str, Any], delimiter: str, options: ExtractOptions, ctx: RunContext,
                   out: LlmOutcome) -> tuple[dict[str, Any], list[str], str]:
        """One request plus at most `MAX_REPAIRS` re-asks (temperature 0) that show the model its own answer and what is wrong with it."""
        asking = messages
        temperature = options.temperature
        last = ""
        truncated = False
        for attempt in range(MAX_REPAIRS + 1):
            ctx.check()
            t0 = time.perf_counter()
            reply: ModelReply = await ctx.models.chat(asking, model=options.model, temperature=temperature, max_tokens=options.max_output_tokens, json_schema=out_schema,
                                                       source="docintel.extract")
            ms = int((time.perf_counter() - t0) * 1000)
            ctx.usage.tokens_in += reply.tokens_in
            ctx.usage.tokens_out += reply.tokens_out
            ctx.usage.model_calls += 1
            ctx.usage.llm_ms += reply.latency_ms or ms
            out.calls += 1
            for f in reply.failed:
                out.warn(f"The model '{f.get('model')}' did not answer; '{reply.model}' was used instead")
            try:
                obj, dropped, cut = parse_reply(reply.content, out_schema)
                if cut:
                    out.warn("The model's answer was cut off; a list in it may be missing its last rows")
                return obj, dropped, reply.model
            except _Invalid as e:
                last = str(e)
                truncated = reply.tokens_out >= int(TRUNCATED_AT * options.max_output_tokens)
                if truncated or attempt == MAX_REPAIRS:
                    break
                asking = prompts.repair_messages(messages, reply.content, last)
                temperature = 0.0
        how = "ran into the output limit" if truncated else f"could not be used after {MAX_REPAIRS} corrections"
        raise DocIntelError("model_output_invalid", f"The model's answer {how}: {last.splitlines()[0]}", details={"reason": last, "truncated": truncated})

    # ------------------------------------------------------------------ merging

    def _merge(self, obj: dict[str, Any], specs: dict[str, FieldSpec], todo: list[str], chunk: Chunk, state: dict[str, list[FieldCandidate]], out: LlmOutcome) -> None:
        for name in todo:
            out.asked.add(name)
            wrapper = obj.get(name) or {}
            spec = specs[name]
            if spec.type == "array":
                self._merge_rows(name, spec, wrapper, chunk, state, out)
                continue
            value = wrapper.get("value")
            if _blank(value):
                continue
            if _has_placeholder(value):
                out.redacted.add(name)
                continue
            quote = _one_line(wrapper.get("quote"), [str(value)])
            conf = wrapper.get("confidence")
            cand = FieldCandidate(value=value, quote=quote, page=chunk.page_of(quote), confidence=float(conf) if isinstance(conf, (int, float)) else None, source="llm")
            key = normalize_text(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str))
            for i, other in enumerate(state[name]):
                if normalize_text(json.dumps(other.value, ensure_ascii=False, sort_keys=True, default=str)) == key:
                    if (cand.confidence or 0) > (other.confidence or 0):
                        state[name][i] = cand
                    break
            else:
                state[name].append(cand)

    @staticmethod
    def _merge_rows(name: str, spec: FieldSpec, wrapper: dict[str, Any], chunk: Chunk, state: dict[str, list[FieldCandidate]], out: LlmOutcome) -> None:
        existing = state[name][0].value if state[name] else []
        seen = {_row_key(r) for r in existing}
        overlap = chunk.overlap_pages
        for item in wrapper.get("items") or []:
            values = item.get("values") or {}
            if all(_blank(v) for v in values.values()):
                continue
            if _has_placeholder(values):
                out.redacted.add(name)
                continue
            quote = _one_line(item.get("quote"), [str(v) for v in values.values() if not _blank(v)])
            page = chunk.page_of(quote)
            row = {"values": values} if spec.fields else {"value": values.get("value")}
            row |= {"quote": quote, "page": page, "confidence": item.get("confidence")}
            key = _row_key(row)
            if key in seen and (page is None or page in overlap):  # the same row seen again in the overlap of two windows
                continue
            seen.add(key)
            existing.append(row)
        if existing:
            confs = [r["confidence"] for r in existing if isinstance(r.get("confidence"), (int, float))]
            state[name] = [FieldCandidate(value=existing, quote=None, page=next((r["page"] for r in existing if r.get("page")), None),
                                          confidence=sum(confs) / len(confs) if confs else None, source="llm")]
