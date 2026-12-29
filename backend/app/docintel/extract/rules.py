# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The rule extractor: deterministic extraction with no model, driven by `FieldSpec.rules` over the canonical `Document`.

Rule kinds (see `RuleSpec`): `regex`, `anchor`, `key_value`, `table_cell`, `table_column`. A rule that matches gives one candidate; the rules of a field run
in order and every distinct value found becomes a candidate, best first (rule order, then `occurrence`), so candidates[0] is what the first matching rule says.
`rule.page` limits a rule to one page; `occurrence` picks the nth match (or "last") of a regex, and the nth matching line of an anchor or key_value rule.
An anchor takes what follows its label on the same line (`take`: `rest_of_line`, `number`, `date`, `amount`, `token`); when that line has no value it tries the
visual line (below), and for the typed takes then the next line. `next_line` takes the next line in reading order.
Visual lines: OCR and layout parsers often put `Total:` and `1,344.70 EUR` in two blocks on one visual line, in either reading order. Blocks of a page whose
vertical centres fall within one line height are joined left to right with single spaces (`grounding.visual_lines`); regex, anchor and key_value rules also read
these lines, but only when the blocks themselves give no match, so a block-level match always wins. The quote of such a match is the joined text, and
`grounding.ground` locates it again and unites the boxes of the blocks it spans.
Regular expressions run under the `regex` module's time limit; a rule that times out is skipped and a warning is added to the run.

Implicit mode: a field with no rules is read from its name, its aliases and its humanized name (`invoice_number` is looked for as `Invoice number`, `Invoice no.`,
`Invoice #`) when the run's engine is `rules` (or the field's own `engine` is), so a schema works offline with no configuration. A typed field (date, number,
integer, currency) uses an anchor with the matching `take`, the others a `key_value` rule and then anchors for the rest of the line and the next line; a list of
objects uses a `table_column` rule over its nested fields' names and aliases. The first implicit rule that finds a value is the answer, with `rule_id` `<field>#auto`
and a prior confidence of 0.7 or lower. Explicit rules are never second-guessed: `rule_id` is `<field>#<index>` (0-based position in `rules`).

Candidate shapes, by field kind (`FieldCandidate.value`, `.quote`, `.page`; `confidence` is the rule's prior, `source` is "rule"):

* simple field: `value` is the raw text as the document writes it (normalize it with `schema.normalize`); `quote` is the line (or table row, cells joined by " | ")
  that holds it, verbatim, so `Document.locate` finds it again; `page` is its page.
* array of simple values (regex rules only): `value` is a list of `{"value": raw, "quote": line, "page": n}`, one per distinct match; `quote` is None.
* array of objects (`table_column`): `value` is a list of rows, one per table body row, each
  `{"values": {field: raw text or None}, "quotes": {field: cell text}, "quote": "<every cell of the row joined by ' | '>", "page": n, "block_id": "<table block>", "bbox": {x0,y0,x1,y1}}`;
  rows come from the parsed table itself (`bbox` is the row's box), summary rows (total, subtotal, VAT...) and repeated header rows are left out, and a table that
  continues on the next page is followed. `quote` of the candidate is the table's header row and `page` its page.
* object: `value` is ONE row of the same shape (`values`, `quotes`, `quote`, `page`; no `bbox`), built from the object's nested fields, each read by its own rules.
  Only simple nested fields are read.

`grounding.ground` and `grounding.ground_items` take these shapes as they are.
"""
import re
from bisect import bisect_right
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import regex
from rapidfuzz import fuzz

from app.docintel.document import BBox, Block, Document, b_text
from app.docintel.errors import DocIntelError
from app.docintel.extract import schema as S
from app.docintel.extract import values as V
from app.docintel.extract.grounding import row_bbox, text_units, visual_lines
from app.docintel.interfaces import RunContext, to_thread
from app.docintel.models import ExtractionSchema, ExtractOptions, FieldCandidate, FieldSpec, RuleSpec

_IMPLICIT_CONFIDENCE = 0.7
_HEADER_MATCH = 80  # similarity (0..100) a table header needs to count as the requested column
_MAX_QUOTE = 300
_MAX_LIST = 500
_MAX_SCAN = 20000
_COLLAPSE = re.compile(r"\s+")
_LEAD = re.compile(r"^(?:[\s:\uff1a=|]|[-\u2013\u2014.](?=\s))+")
_TAIL = re.compile(r"[\s|]+$")
_TOTAL_WORDS = ("grand total", "total due", "amount due", "balance due", "net total", "total ttc", "total ht", "montant total", "importe total", "total", "subtotal", "sub-total",
                "sub total", "sous-total", "sous total", "gesamtbetrag", "gesamtsumme", "gesamt", "zwischensumme", "summe", "totale", "totaal", "subtotaal", "imponibile", "saldo",
                "vat", "tax", "mwst", "ust", "tva", "iva", "btw", "nettobetrag", "bruttobetrag")
_TOTAL_RE = re.compile(r"(?<![a-z])(?:" + "|".join(re.escape(w) for w in sorted(_TOTAL_WORDS, key=len, reverse=True)) + r")(?![a-z])")
_SUMMARY_FILLER = frozenset("incl inkl excl zzgl plus inc ex net gross netto brutto due amount of de la le el".split()) | {c.lower() for c in V.CURRENCY_CODES}


def _clean(s: str) -> str:
    return _COLLAPSE.sub(" ", s).strip()


def _rest(s: str) -> str:
    """What follows a label: leading separators (colon, equals, bar, dash and dot before a space) and trailing bars dropped."""
    return _clean(_TAIL.sub("", _LEAD.sub("", s)))


def _clip(text: str, at: int) -> str:
    """A quote of at most 300 characters that still holds position `at`."""
    t = _clean(text)
    if len(t) <= _MAX_QUOTE:
        return t
    return t[max(0, at - 20): max(0, at - 20) + _MAX_QUOTE]


# ====================================================================== indexes over the document

@dataclass
class _Unit:
    """One line of text (or one table row) with where it is."""
    page: int
    block: Block
    text: str
    bbox: BBox | None
    cells: list[str] | None = None


@dataclass
class _Hit:
    value: str
    quote: str
    page: int


class _View:
    """Pieces of text (blocks, or visual lines) joined into one string, with the means to find which piece holds an offset. Blocks are joined the way
    `Document.text` joins them."""

    def __init__(self, pieces: list[tuple[str, int]], sep: str) -> None:
        """`pieces` are `(text, page)`."""
        self.pieces = pieces
        self.spans: list[tuple[int, int]] = []
        pos = 0
        for t, _ in pieces:
            self.spans.append((pos, pos + len(t)))
            pos += len(t) + len(sep)
        self.text = sep.join(t for t, _ in pieces)
        self._starts = [s for s, _ in self.spans]

    def piece_at(self, pos: int) -> tuple[str, int, int] | None:
        """(text, page, offset inside the text) of the piece holding `pos`."""
        i = bisect_right(self._starts, pos) - 1
        if i < 0:
            return None
        return self.pieces[i][0], self.pieces[i][1], pos - self._starts[i]


class _Index:
    def __init__(self, doc: Document) -> None:
        self.doc = doc
        self._units: list[_Unit] = []
        for b in doc.blocks:
            if b.type == "table" and b.table:
                for r, row in enumerate(b.table.grid()):
                    self._units.append(_Unit(b.page, b, " | ".join(row), row_bbox(b, r), list(row)))
            else:
                self._units.extend(_Unit(b.page, b, text, box) for text, box in text_units(b))
        self.tables = [b for b in doc.blocks if b.type == "table" and b.table]
        self._vlines = visual_lines(doc)
        self._by_page: dict[tuple[int | None, bool], list[_Unit]] = {}
        self._views: dict[tuple[int | None, bool], _View] = {}

    def units(self, page: int | None, visual: bool = False) -> list[_Unit]:
        """The lines of the document (`visual`: the visual lines that join several blocks instead), optionally of one page."""
        key = (page, visual)
        if key not in self._by_page:
            if visual:
                first = {b.id: b for b in self.doc.blocks}
                self._by_page[key] = [_Unit(v.page, first[v.parts[0][0]], v.text, v.bbox) for v in self._vlines if page is None or v.page == page]
            else:
                self._by_page[key] = self._units if page is None else [u for u in self._units if u.page == page]
        return self._by_page[key]

    def view(self, page: int | None, visual: bool = False) -> _View:
        key = (page, visual)
        if key not in self._views:
            if visual:
                self._views[key] = _View([(v.text, v.page) for v in self._vlines if page is None or v.page == page], "\n")
            else:
                self._views[key] = _View([(b_text(b), b.page) for b in self.doc.blocks if page is None or b.page == page], "\n\n")
        return self._views[key]

    def tables_on(self, page: int | None) -> list[Block]:
        return [t for t in self.tables if page is None or t.page == page]


# ====================================================================== labels

@lru_cache(maxsize=256)
def _label_regexes(labels: tuple[str, ...]) -> tuple["re.Pattern[str]", "re.Pattern[str]", "re.Pattern[str]"]:
    """(anchor, key_value, whole-cell) patterns for a set of labels: case-insensitive, spaces/underscores/hyphens interchangeable, whole words."""
    alts: list[str] = []
    for label in sorted({x.strip() for x in labels if x.strip()}, key=len, reverse=True):
        words = [w for w in re.split(r"[\s_\-]+", label) if w]
        body = r"[\s_\-]+".join(re.escape(w) for w in words)
        alts.append((r"(?<!\w)" if re.match(r"\w", label) else "") + body + (r"(?!\w)" if re.search(r"\w$", label) else ""))
    alt = "|".join(alts)
    flags = re.IGNORECASE
    return (re.compile(f"(?:{alt})", flags), re.compile(rf"^\W*(?:{alt})(?:\s*\([^)]{{0,30}}\))?\s*[:\uff1a=]\s*(?P<v>.*\S)\s*$", flags),
            re.compile(rf"^\W*(?:{alt})\W*$", flags))


def _label_variants(spec: FieldSpec) -> list[str]:
    words = V.humanize(spec.name).split()
    variants = [*spec.aliases, V.humanize(spec.name), spec.name]
    if len(words) > 1 and words[-1].lower() in ("number", "num", "no", "nr", "id"):
        base = " ".join(words[:-1])
        variants += [f"{base} {tail}" for tail in ("no.", "no", "nr.", "nr", "#", "number", "num", "id")]
    seen: set[str] = set()
    out = []
    for v in variants:
        key = v.strip().casefold()
        if key and key not in seen:
            seen.add(key)
            out.append(v.strip())
    return out


def _implicit_rules(spec: FieldSpec) -> list[RuleSpec]:
    if spec.type == "array":
        if not spec.fields:
            return []
        columns: dict[str, str | list[str]] = {f.name: [V.humanize(f.name), *f.aliases, f.name] for f in spec.fields}
        return [RuleSpec(kind="table_column", columns=columns, confidence=_IMPLICIT_CONFIDENCE)]
    if spec.type == "object":
        return []
    labels = _label_variants(spec)
    take = {"date": "date", "number": "number", "integer": "number", "currency": "amount"}.get(spec.type)
    if take:
        return [RuleSpec(kind="anchor", labels=labels, take=take, confidence=_IMPLICIT_CONFIDENCE)]  # type: ignore[arg-type]
    return [RuleSpec(kind="key_value", labels=labels, confidence=_IMPLICIT_CONFIDENCE), RuleSpec(kind="anchor", labels=labels, confidence=0.6),
            RuleSpec(kind="anchor", labels=labels, take="next_line", confidence=0.5)]


# ====================================================================== anchor and key_value

def _typed_take(kind: str, s: str) -> str | None:
    """The first number, amount, date or token in `s`."""
    if kind == "rest_of_line":
        return _rest(s) or None
    if kind == "token":
        m = re.match(r"[^\s|;,]+", _rest(s))
        return m.group(0).rstrip(".:;,") if m else None
    spans = {"number": V.find_numbers, "amount": V.find_amounts, "date": V.find_dates}[kind](s)
    return _clean(s[spans[0][0]:spans[0][1]]) if spans else None


def _anchor_hits(rule: RuleSpec, units: list[_Unit], *, next_unit: bool = False) -> list[_Hit]:
    """Hits of an anchor rule. By default the value is on the label's own line (or, for `next_line`, the line after it). With `next_unit`, typed takes whose
    label line has no value look at the next line instead: the last resort, after the visual lines."""
    anchor_rx = _label_regexes(tuple(rule.labels))[0]
    typed = rule.take in ("number", "date", "amount", "token")
    if next_unit and not typed:
        return []
    hits: list[_Hit] = []
    for i, u in enumerate(units):
        m = anchor_rx.search(u.text)
        if not m:
            continue
        nxt = units[i + 1] if i + 1 < len(units) and units[i + 1].page == u.page else None
        value: str | None
        value_unit = u
        if rule.take == "next_line":
            value, value_unit = (_rest(nxt.text) if nxt else None), nxt  # type: ignore[assignment]
        else:
            value = _typed_take(rule.take, u.text[m.end():])
            if next_unit:
                if value is not None or nxt is None:
                    continue
                value, value_unit = _typed_take(rule.take, nxt.text), nxt
            elif value is None:
                continue
        if not value:
            continue
        if value_unit is u:
            quote = _clip(u.text, m.start())
        elif value_unit is nxt and value_unit.block.id == u.block.id and u.cells is None:
            quote = _clip(f"{u.text} {value_unit.text}", m.start())  # both lines sit in one block, so the pair is contiguous text
        else:
            quote = _clip(value_unit.text, 0)
        hits.append(_Hit(value, quote, value_unit.page))
    return hits


def _key_value_hits(rule: RuleSpec, units: list[_Unit]) -> list[_Hit]:
    _, kv_rx, whole_rx = _label_regexes(tuple(rule.labels))
    hits: list[_Hit] = []
    for u in units:
        value: str | None = None
        if u.cells is not None:
            filled = [c.strip() for c in u.cells if c.strip()]
            if not filled:
                continue
            m = kv_rx.match(filled[0])
            if m:
                value = _clean(m.group("v"))
            elif whole_rx.match(filled[0]) and len(filled) > 1:
                value = _clean(filled[1])
        else:
            m = kv_rx.match(u.text)
            value = _clean(m.group("v")) if m else None
        if value:
            hits.append(_Hit(value, _clip(u.text, 0), u.page))
    return hits


# ====================================================================== regex

def _regex_hits(rule: RuleSpec, view: _View, limit: int | None, rule_path: str) -> list[_Hit]:
    """Valid matches of a regex rule in document order, at most `limit` (None: all, capped)."""
    try:
        rx = S.compile_pattern(rule.pattern or "", rule.flags)
    except (regex.error, ValueError) as e:
        raise DocIntelError("schema_invalid", f"{rule_path}: the regular expression does not compile: {e}") from e
    group: str | int = rule.group if rule.group is not None else (1 if rx.groups else 0)
    hits: list[_Hit] = []
    for n, m in enumerate(rx.finditer(view.text, timeout=S.REGEX_TIMEOUT)):
        if n >= _MAX_SCAN:
            break
        try:
            span = m.span(group)
            raw = m.group(group)
        except (IndexError, regex.error):
            raise DocIntelError("schema_invalid", f"{rule_path}: the pattern has no group {group!r}") from None
        if raw is None or not raw.strip():
            continue

        found = view.piece_at(span[0])
        if found is None:
            continue
        text, page, off = found
        local_end = off + (span[1] - span[0])
        if local_end > len(text) or "\n" in text[off:local_end]:  # the match crosses lines or blocks: quote the match itself
            quote = _clip(view.text[span[0]:span[1]], 0)
        else:
            line_start = text.rfind("\n", 0, off) + 1
            line_end = text.find("\n", local_end)
            quote = _clip(text[line_start:len(text) if line_end < 0 else line_end], off - line_start)
        hits.append(_Hit(_clean(raw), quote, page))
        if limit is not None and len(hits) >= limit:
            break
    return hits


# ====================================================================== tables

def _header_score(wanted: str, header: str) -> float:
    a, b = V._enum_key(wanted), V._enum_key(header)
    if not a or not b:
        return 0.0
    return 100.0 if a == b else min(95.0, fuzz.token_set_ratio(a, b))


def _map_columns(requested: dict[str, list[str]], names: list[str]) -> dict[str, tuple[int, float]]:
    """Each requested field to the best distinct table column, as {field: (column, score)}; weaker than the header match threshold means unmatched."""
    scored = [(max(_header_score(alias, h) for alias in aliases), field, col) for field, aliases in requested.items() for col, h in enumerate(names)]
    out: dict[str, tuple[int, float]] = {}
    used: set[int] = set()
    for score, field, col in sorted(scored, key=lambda x: -x[0]):
        if score >= _HEADER_MATCH and field not in out and col not in used:
            out[field] = (col, score)
            used.add(col)
    return out


def _is_summary(cells: list[str]) -> bool:
    """A total, subtotal or tax row: its first cell is empty and some cell names a total, or its first cell is such a label (and nothing else)."""
    first = cells[0].strip() if cells else ""
    if not first:
        return any(_TOTAL_RE.search(V.fold(c)) for c in cells[1:])
    f = V.fold(first)
    m = _TOTAL_RE.match(f)
    if not m:
        return False
    words = re.findall(r"[a-z]+", f[m.end():])
    return all(w in _SUMMARY_FILLER for w in words)


def _same_row(cells: list[str], names: list[str], mapping: dict[str, tuple[int, float]]) -> bool:
    """A header row repeated inside the body (continued tables)."""
    cols = [c for c, _ in mapping.values()]
    return bool(cols) and sum(1 for c in cols if V._enum_key(cells[c]) == V._enum_key(names[c])) >= max(1, int(0.8 * len(cols)))


def _body_rows(table: Block, start: int, mapping: dict[str, tuple[int, float]], names: list[str]) -> list[dict[str, Any]]:
    t = table.table
    assert t is not None
    grid = t.grid()
    rows: list[dict[str, Any]] = []
    for r in range(start, len(grid)):
        cells = grid[r]
        values = {field: (_clean(cells[col]) or None) for field, (col, _) in mapping.items()}
        if all(v is None for v in values.values()) or _is_summary(cells) or _same_row(cells, names, mapping):
            continue
        box = row_bbox(table, r)
        rows.append({"values": values, "quotes": {f: _clean(cells[c]) for f, (c, _) in mapping.items() if _clean(cells[c])}, "quote": " | ".join(cells),
                     "page": table.page, "block_id": table.id, "bbox": box.model_dump() if box else None})
    return rows


def _table_column(rule: RuleSpec, tables: list[Block]) -> tuple[list[dict[str, Any]], Block] | None:
    requested = {k: ([v] if isinstance(v, str) else list(v)) for k, v in rule.columns.items()}
    if not requested:
        return None
    best: tuple[tuple[float, float], int, dict[str, tuple[int, float]]] | None = None
    for ti, tb in enumerate(tables):
        names = tb.table.header_names()  # type: ignore[union-attr]
        mapping = _map_columns(requested, names)
        frac = len(mapping) / len(requested)
        if not mapping or frac < rule.min_match:
            continue
        key = (frac, sum(s for _, s in mapping.values()) / len(mapping))  # a tie goes to the earlier table
        if best is None or key > best[0]:
            best = (key, ti, mapping)
    if best is None:
        return None
    _, ti, mapping = best
    primary = tables[ti]
    assert primary.table is not None
    header = primary.table.header_names()
    rows = _body_rows(primary, max(primary.table.header_rows, 1), mapping, header)
    last = primary
    for nxt in tables[ti + 1:]:  # a table that carries on over the page break
        if nxt.page != last.page + 1 or nxt.table is None or nxt.table.cols != primary.table.cols:
            break
        repeated = len(_map_columns(requested, nxt.table.header_names())) / len(requested) >= rule.min_match
        rows += _body_rows(nxt, max(nxt.table.header_rows, 1) if repeated else 0, mapping, header)
        last = nxt
    return (rows, primary) if rows else None


def _table_cell_hits(rule: RuleSpec, tables: list[Block]) -> list[_Hit]:
    hits: list[_Hit] = []
    want_row = V.fold(rule.row_label or "")
    for tb in tables:
        t = tb.table
        assert t is not None
        names = t.header_names()
        scores = [_header_score(rule.column or "", h) for h in names]
        if not scores or max(scores) < _HEADER_MATCH:
            continue
        col = scores.index(max(scores))
        grid = t.grid()
        for r in range(max(t.header_rows, 1), len(grid)):
            row = grid[r]
            head = next((c for c in row if c.strip()), "")
            fh = V.fold(head).rstrip(" :.")
            if fh and (fh == want_row or fh.startswith(want_row) or fuzz.ratio(fh, want_row) >= 90) and _clean(row[col]):
                hits.append(_Hit(_clean(row[col]), _clip(" | ".join(row), 0), tb.page))
    return hits


# ====================================================================== the extractor

def _pick(hits: list[_Hit], occurrence: int | str) -> _Hit | None:
    if not hits:
        return None
    if occurrence == "last":
        return hits[-1]
    return hits[occurrence - 1] if isinstance(occurrence, int) and occurrence <= len(hits) else None


class RulesExtractor:
    """Deterministic extractor: regex, anchor, key_value, table_cell and table_column rules, plus the implicit key-value mode (see the module text)."""

    id = "rules"
    label = "Rules (no model)"
    version = "rules-2"  # bump when extraction behaviour changes: it is part of the result cache key
    needs_model = False

    async def extract(self, doc: Document, schema: ExtractionSchema, fields: list[str], options: ExtractOptions, ctx: RunContext) -> dict[str, list[FieldCandidate]]:
        return await to_thread(self._extract, doc, schema, fields, options, ctx)

    def _extract(self, doc: Document, schema: ExtractionSchema, fields: list[str], options: ExtractOptions, ctx: RunContext) -> dict[str, list[FieldCandidate]]:
        specs = S.field_specs(schema)
        idx = _Index(doc)
        out: dict[str, list[FieldCandidate]] = {}
        for name in fields:
            ctx.check()
            spec = specs.get(name)
            if spec is None:
                raise DocIntelError("invalid_input", f"The schema has no field named '{name}'")
            found = self._field(spec, idx, ctx, implicit=options.engine == "rules" or spec.engine == "rules", path=name)
            if found:
                out[name] = found
        return out

    # ------------------------------------------------------------ one field

    def _field(self, spec: FieldSpec, idx: _Index, ctx: RunContext, *, implicit: bool, path: str) -> list[FieldCandidate]:
        if spec.type == "object":
            cand = self._object(spec, idx, ctx, implicit, path)
            return [cand] if cand else []
        auto = not spec.rules
        rules = _implicit_rules(spec) if auto and implicit else list(spec.rules)
        out: list[FieldCandidate] = []
        seen: set[Any] = set()
        for i, rule in enumerate(rules):
            rid = f"{path}#auto" if auto else f"{path}#{i}"
            for cand in self._rule(spec, rule, idx, ctx, rid):
                key = (V.fold(cand.value), cand.page) if isinstance(cand.value, str) else rid
                if key not in seen:
                    seen.add(key)
                    out.append(cand)
            if auto and out:  # implicit rules are a guess: the first one that finds something is the answer
                break
        return out

    def _object(self, spec: FieldSpec, idx: _Index, ctx: RunContext, implicit: bool, path: str) -> FieldCandidate | None:
        values: dict[str, Any] = {}
        quotes: dict[str, str] = {}
        rule_ids: list[str] = []
        confidence = 1.0
        page: int | None = None
        for sub in spec.fields:
            if sub.type in ("array", "object"):
                continue
            found = self._field(sub, idx, ctx, implicit=implicit, path=f"{path}.{sub.name}")
            if not found:
                continue
            best = found[0]
            values[sub.name] = best.value
            if best.quote:
                quotes[sub.name] = best.quote
            rule_ids.append(best.rule_id or "")
            confidence = min(confidence, best.confidence if best.confidence is not None else 1.0)
            page = page if page is not None else best.page
        if not values:
            return None
        row = {"values": values, "quotes": quotes, "quote": next(iter(quotes.values()), None), "page": page}
        return FieldCandidate(value=row, quote=row["quote"], page=page, confidence=confidence, source="rule", rule_id=",".join(r for r in rule_ids if r) or None)

    @staticmethod
    def _timed(fn: Any, ctx: RunContext, rid: str) -> list[_Hit]:
        try:
            return fn()
        except TimeoutError:
            ctx.warn(f"The rule {rid} took too long and was skipped")
            return []

    # ------------------------------------------------------------ one rule

    def _rule(self, spec: FieldSpec, rule: RuleSpec, idx: _Index, ctx: RunContext, rid: str) -> list[FieldCandidate]:
        def cand(hit: _Hit) -> FieldCandidate:
            return FieldCandidate(value=hit.value, quote=hit.quote, page=hit.page, confidence=rule.confidence, source="rule", rule_id=rid)

        if rule.kind == "table_column":
            found = _table_column(rule, idx.tables_on(rule.page))
            if found is None:
                return []
            rows, primary = found
            t = primary.table
            assert t is not None
            header = " | ".join(t.grid()[0]) if t.rows else None
            return [FieldCandidate(value=rows, quote=header, page=primary.page, confidence=rule.confidence, source="rule", rule_id=rid)]
        if rule.kind == "regex":
            def regex_hits(visual: bool, limit: int | None) -> list[_Hit]:
                return self._timed(lambda: _regex_hits(rule, idx.view(rule.page, visual), limit, rid), ctx, rid)

            if spec.type == "array":
                hits = regex_hits(False, _MAX_LIST)
                items: list[dict[str, Any]] = []
                seen: set[str] = set()
                for h in [*hits, *regex_hits(True, _MAX_LIST)]:  # visual lines only add what the block split hid
                    if h.value not in seen:
                        seen.add(h.value)
                        items.append({"value": h.value, "quote": h.quote, "page": h.page})
                return [FieldCandidate(value=items, quote=None, page=items[0]["page"], confidence=rule.confidence, source="rule", rule_id=rid)] if items else []
            n = rule.occurrence if isinstance(rule.occurrence, int) else None
            picked = _pick(regex_hits(False, n), rule.occurrence) or _pick(regex_hits(True, n), rule.occurrence)
        elif rule.kind == "anchor":
            # the label's own line, then the visual line that joins it with a value in the next block, then the next line
            picked = (_pick(_anchor_hits(rule, idx.units(rule.page)), rule.occurrence) or _pick(_anchor_hits(rule, idx.units(rule.page, True)), rule.occurrence)
                      or _pick(_anchor_hits(rule, idx.units(rule.page), next_unit=True), rule.occurrence))
        elif rule.kind == "key_value":
            picked = _pick(_key_value_hits(rule, idx.units(rule.page)), rule.occurrence) or _pick(_key_value_hits(rule, idx.units(rule.page, True)), rule.occurrence)
        else:  # table_cell
            picked = _pick(_table_cell_hits(rule, idx.tables_on(rule.page)), rule.occurrence)
        return [cand(picked)] if picked else []
