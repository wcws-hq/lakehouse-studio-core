# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The extraction engine: chooses extractors per field, then turns their candidates into trustworthy field results.

Extractors only propose. Every candidate goes through the same steps here, whichever extractor made it:

1. normalize to the field's type and check it against the field's constraints (`schema.normalize`, `schema.validate_value`),
2. ground the quote in the parsed document (`grounding.ground`), which also yields the page and box of the citation,
3. compare with the other candidates (other extractor, second pass, other windows) to get an agreement score,
4. combine model confidence, grounding, validity and agreement into one number (`calibration.combine`), calibrated from review feedback for stored schemas.

A value is reported only when it is valid and found in the document. Anything else stays in `candidates` with the reasons, so a person can see what was tried and
nothing made up ever reaches `value` or `values`.
"""
import json
from dataclasses import dataclass, field
from typing import Any

from app.docintel import injection, registry
from app.docintel.document import Document, normalize_text
from app.docintel.errors import DocIntelError
from app.docintel.extract import calibration, grounding, schema as schema_mod
from app.docintel.extract.llm import LlmOutcome, row_content
from app.docintel.interfaces import RunContext, to_thread
from app.docintel.models import Citation, ExtractionResult, ExtractionSchema, ExtractOptions, FieldCandidate, FieldResult, FieldSpec, ItemResult, ResolvedRef

RULE_MIN_CONFIDENCE = 0.6  # a rule result below this is checked by the model too (hybrid)
MIN_CONFIDENCE = 0.2  # a valid value below this is listed as a candidate, not reported as found
AMBIGUITY_GAP = 0.15  # two valid values closer than this are ambiguous
LOW_AGREEMENT = 0.5  # a value that fewer than this share of the passes agree on is ambiguous
AMBIGUOUS_CAP = 0.5  # an ambiguous field never reports more confidence than this
RULES, MODEL, VERIFY = "rules", "llm", "verify"  # the passes that produce candidates

NO_MODEL = "No model is available; extracted with rules only"
_INJECTED = "The value comes from text that reads like an instruction to an AI model, not from the content of the document"
_UNGROUNDED = "The quoted text was not found in the document"


@dataclass
class _Evidence:
    """Everything proposed for one field: candidates by pass, and which passes were asked (a pass that was asked and found nothing is not an opinion)."""
    cands: dict[str, list[FieldCandidate]] = field(default_factory=dict)
    asked: set[str] = field(default_factory=set)


@dataclass
class _Eval:
    raw: Any
    norm: Any
    key: str
    pass_name: str
    source: str  # rule | llm
    conf: float | None  # what the extractor said: model confidence, or the rule's prior
    quote: str | None
    page: int | None
    rule_id: str | None
    citations: list[Citation]
    gscore: float | None  # None when grounding is off
    errors: list[str]
    notes: list[str] = field(default_factory=list)  # cautions that do not make the value invalid, such as an ambiguous date order

    @property
    def valid(self) -> bool:
        return not self.errors

    @property
    def validator(self) -> float:
        return 0.0 if self.errors else 0.7 if self.notes else 1.0


@dataclass
class _Group:
    """Candidates that agree on one normalized value."""
    key: str
    members: list[_Eval]
    best: _Eval
    conf: float = 0.0
    components: dict[str, float | None] = field(default_factory=dict)
    agreement: float | None = None

    @property
    def valid(self) -> bool:
        return self.best.valid


@dataclass
class _Row:
    raw: Any  # {column: raw} for object rows, the raw value for scalar rows
    norm: Any
    key: str
    pass_name: str
    source: str
    conf: float | None
    quote: str | None
    citations: list[Citation]
    gscore: float | None
    errors: list[str]
    conf_final: float = 0.0
    agreement: float | None = None


# ====================================================================== small helpers


def _text(v: Any) -> str:
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)


def _blank(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _canon(v: Any) -> Any:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return round(float(v), 6)
    if isinstance(v, str):
        return normalize_text(v)
    if isinstance(v, dict):
        return {k: _canon(x) for k, x in sorted(v.items())}
    if isinstance(v, list):
        return [_canon(x) for x in v]
    return v


def _key(norm: Any, raw: Any) -> str:
    return json.dumps(_canon(norm) if norm is not None else {"unreadable": _canon(raw)}, sort_keys=True, ensure_ascii=False, default=str)


def _empty_row(row: dict[str, Any]) -> bool:
    content = row_content(row)
    return all(_blank(v) for v in (content.values() if isinstance(content, dict) else [content]))


def _same_row(a: Any, b: Any) -> bool:
    if not isinstance(a, dict) or not isinstance(b, dict):
        return _canon(a) == _canon(b)
    shared = [k for k in a if a[k] is not None and b.get(k) is not None]
    return len(shared) >= min(2, sum(v is not None for v in a.values())) and all(_canon(a[k]) == _canon(b[k]) for k in shared)


def _citation_key(c: Citation) -> tuple[Any, ...]:
    return (c.page, c.block_id, round(c.bbox.x0, 3) if c.bbox else None, round(c.bbox.y0, 3) if c.bbox else None, normalize_text(c.quote)[:60])


def _model_state(ctx: RunContext, options: ExtractOptions) -> tuple[bool, DocIntelError | None]:
    """(a model may be used, why not). The explicit model alias, or else the `docintel` route, is checked through every gate, so the reason is the real one (external-model gate, access list, no route)."""
    if ctx.models is None:
        return False, DocIntelError("model_unavailable", "No model is connected to this run")
    try:
        return bool(ctx.models.candidates("chat", None if options.model in (None, "auto") else options.model)), None
    except DocIntelError as e:
        return False, e


# ====================================================================== evaluation (pure, run in a worker thread)


class _Assembler:
    """Turns the evidence of every field into `FieldResult`s. Blocking (grounding scans the document, calibration reads the store), so it runs in a worker thread."""

    def __init__(self, doc: Document, schema: ExtractionSchema, specs: dict[str, FieldSpec], options: ExtractOptions, schema_id: str | None, tainted: list[str],
                 engines: dict[str, str], model: str | None) -> None:
        self.doc, self.schema, self.specs, self.options = doc, schema, specs, options
        self.tainted = tainted
        self.engines = engines
        self.model = model
        self.lang = doc.language
        self.schema_id = schema_id
        self.calibrator = calibration.Calibrator() if schema_id else None

    def run(self, evidence: dict[str, _Evidence]) -> dict[str, FieldResult]:
        out: dict[str, FieldResult] = {}
        for name, spec in self.specs.items():
            ev = evidence[name]
            out[name] = self._array(name, spec, ev) if spec.type == "array" else self._scalar(name, spec, ev)
        return out

    # ------------------------------------------------------------------ shared

    def _calibrate(self, name: str, conf: float) -> float:
        return round(self.calibrator.apply(self.schema_id, name, conf), 4) if self.calibrator and self.schema_id else round(conf, 4)

    def _provenance(self, name: str, ev: _Evidence, best: _Eval | _Row | None, agree: float | None) -> dict[str, Any]:
        prov: dict[str, Any] = {"engine": "hybrid" if RULES in ev.asked and (MODEL in ev.asked or VERIFY in ev.asked) else (RULES if RULES in ev.asked else MODEL),
                                "passes": len(ev.asked), "configured": self.engines[name]}
        if any(p in ev.asked for p in (MODEL, VERIFY)) and self.model:
            prov["model"] = self.model
        rule = next((c.rule_id for c in ev.cands.get(RULES, []) if c.rule_id), None)
        if rule and best is not None and best.source == "rule":
            prov["rule"] = rule
        if agree is not None:
            prov["agreement"] = f"{round(agree * 100)}%"
        return prov

    def _ground_scalar(self, spec: FieldSpec, quote: str | None, raw: Any, page: int | None, source: str) -> tuple[list[Citation], float | None]:
        if not self.options.ground:
            return ([Citation(page=page, quote=quote or "", grounded=False, source=source)] if quote else []), None  # type: ignore[arg-type]
        return grounding.ground(self.doc, quote, raw, spec, min_score=self.options.ground_min_score, page_hint=page, source=source)  # type: ignore[arg-type]

    def _label_clash(self, name: str, spec: FieldSpec, e: _Eval) -> str | None:
        """Why the label next to the cited value says it belongs to another field (see `grounding.label_clash`); only for simple values that were grounded."""
        if not self.options.ground or spec.type in ("array", "object", "boolean", "enum"):
            return None
        cite = next((c for c in e.citations if c.grounded and c.bbox is not None), None)
        return grounding.label_clash(self.doc, self.specs, name, cite, e.raw) if cite else None

    # ------------------------------------------------------------------ scalars and objects

    def _evaluate(self, spec: FieldSpec, c: FieldCandidate, pass_name: str) -> _Eval | None:
        raw = c.value
        quote = (c.quote or "").strip() or None
        page = c.page
        if spec.type == "object":
            row = raw[0] if isinstance(raw, list) and raw else raw
            if isinstance(row, dict) and isinstance(row.get("values"), dict):  # an object found by rules arrives as one row
                quote, page, raw = (row.get("quote") or quote), (row.get("page") or page), row["values"]
            elif isinstance(row, dict):
                raw = row
        if _blank(raw) or (isinstance(raw, dict) and all(_blank(v) for v in raw.values())):
            return None
        source = "rule" if c.source == "rule" else "llm"
        errors: list[str] = []
        if injection.quoted_from(quote, self.tainted):
            errors.append(_INJECTED)
        norm, messages = schema_mod.normalize(spec, raw, lang=self.lang)
        notes: list[str] = []
        if norm is None:
            errors.extend(messages or [f"The value could not be read as {spec.type}"])
        else:
            errors.extend(schema_mod.validate_value(spec, norm))
            notes = messages
        citations, gscore = self._ground_scalar(spec, quote, raw, page, source)
        if gscore is not None and gscore < self.options.ground_min_score and _UNGROUNDED not in errors:
            errors.append(_UNGROUNDED)
        if _INJECTED in errors:
            citations = [x.model_copy(update={"grounded": False}) for x in citations]
        return _Eval(raw=raw if isinstance(raw, dict) else _text(raw), norm=norm, key=_key(norm, raw), pass_name=pass_name, source=source, conf=c.confidence, quote=quote,
                     page=page or next((x.page for x in citations if x.page), None), rule_id=c.rule_id, citations=citations, gscore=gscore, errors=errors, notes=notes)

    def _scalar(self, name: str, spec: FieldSpec, ev: _Evidence) -> FieldResult:
        evals = [e for p, cs in ev.cands.items() for c in cs if (e := self._evaluate(spec, c, p)) is not None]
        voters = {p for p in ev.asked if p == VERIFY or any(e.pass_name == p for e in evals)}
        groups: dict[str, _Group] = {}
        for e in evals:
            g = groups.setdefault(e.key, _Group(key=e.key, members=[], best=e))
            g.members.append(e)
            if (e.valid, e.conf or 0) > (g.best.valid, g.best.conf or 0):
                g.best = e
        for g in groups.values():
            self._score(name, g, evals, voters)
        ranked = sorted(groups.values(), key=lambda g: (g.valid, g.conf), reverse=True)
        valid = [g for g in ranked if g.valid]
        res = FieldResult(name=name, type=spec.type, provenance=self._provenance(name, ev, ranked[0].best if ranked else None, ranked[0].agreement if ranked else None))
        res.candidates = [self._candidate(g) for g in ranked] if len(ranked) > 1 or (ranked and not ranked[0].valid) else []
        if not valid or valid[0].conf < MIN_CONFIDENCE:
            if ranked:
                res.confidence_components = ranked[0].components
                res.validation_errors = list(dict.fromkeys(m for g in ranked for m in g.best.errors))
            return res
        top = valid[0]
        clash = self._label_clash(name, spec, top.best)
        ambiguous = (len(valid) > 1 and top.conf - valid[1].conf < AMBIGUITY_GAP) or (top.agreement is not None and top.agreement < LOW_AGREEMENT) or clash is not None
        res.status = "ambiguous" if ambiguous else "found"
        res.value, res.normalized_value = top.best.raw, top.best.norm
        res.confidence = min(top.conf, AMBIGUOUS_CAP) if ambiguous else top.conf
        res.confidence_components = top.components
        res.validation_errors = [*top.best.notes, *([clash] if clash else [])]
        seen: set[tuple[Any, ...]] = set()
        for m in sorted(top.members, key=lambda x: (x is not top.best, -(x.conf or 0))):
            for c in m.citations:
                if (m is top.best or c.grounded) and _citation_key(c) not in seen:
                    seen.add(_citation_key(c))
                    res.citations.append(c)
        return res

    def _score(self, name: str, g: _Group, evals: list[_Eval], voters: set[str]) -> None:
        if len(voters) >= 2:
            g.agreement = round(sum(1 for p in voters if any(e.pass_name == p and e.key == g.key for e in evals)) / len(voters), 4)
        rule = max((m for m in g.members if m.source == "rule"), key=lambda m: m.conf or 0, default=None)
        model = max((m for m in g.members if m.source == "llm"), key=lambda m: m.conf or 0, default=None)
        grounding_score = None if not self.options.ground else max((m.gscore or 0.0) for m in g.members)
        conf, comps = calibration.combine(model.conf if model else None, grounding_score, g.best.validator, g.agreement, source="rule" if rule else "llm",
                                          rule_prior=rule.conf if rule else None)
        g.conf = self._calibrate(name, conf) if g.valid else round(conf, 4)
        g.components = comps

    @staticmethod
    def _candidate(g: _Group) -> dict[str, Any]:
        b = g.best
        out: dict[str, Any] = {"value": b.raw, "normalized_value": b.norm, "confidence": g.conf, "quote": b.quote, "page": b.page, "source": b.source}
        if b.errors:
            out["errors"] = b.errors
        if g.agreement is not None:
            out["agreement"] = g.agreement
        return out

    # ------------------------------------------------------------------ arrays

    def _row_cells(self, spec: FieldSpec, row: dict[str, Any]) -> tuple[Any, Any, list[str]]:
        """(raw, normalized, errors) of one row."""
        errors: list[str] = []
        if not schema_mod.is_object_array(spec):
            item = schema_mod.item_spec(spec)
            raw = row.get("value")
            norm, problems = schema_mod.normalize(item, raw, lang=self.lang) if not _blank(raw) else (None, [])
            if norm is None:
                errors.extend(problems or ["The entry could not be read"])
            else:
                errors.extend(schema_mod.validate_value(item, norm))
            return raw, norm, errors
        values = row.get("values") if isinstance(row.get("values"), dict) else {}
        raw: dict[str, Any] = {}
        norm: dict[str, Any] = {}
        for col in spec.fields:
            cell = values.get(col.name)
            raw[col.name] = cell
            if _blank(cell):
                norm[col.name] = None
                if col.required:
                    errors.append(f"{col.name}: a value is required")
                continue
            n, problems = schema_mod.normalize(col, cell, lang=self.lang)
            norm[col.name] = n
            errors.extend(f"{col.name}: {p}" for p in (problems if n is None else schema_mod.validate_value(col, n)))
        if not self.schema.strict:
            for k, v in values.items():
                if k not in raw:
                    raw[k] = norm[k] = v
        return raw, norm, errors

    def _rows(self, spec: FieldSpec, cand: FieldCandidate, pass_name: str) -> list[_Row]:
        source = "rule" if cand.source == "rule" else "llm"
        items = [r if isinstance(r, dict) else {"value": r} for r in (cand.value if isinstance(cand.value, list) else [])]
        items = [r for r in items if not _empty_row(r)]
        if not items:
            return []
        if self.options.ground:
            grounded = grounding.ground_items(self.doc, items, spec, min_score=self.options.ground_min_score, page_hint=cand.page, source=source)  # type: ignore[arg-type]
        else:
            grounded = [([Citation(page=r.get("page"), quote=r.get("quote") or "", grounded=False, source=source)] if r.get("quote") else [], None) for r in items]  # type: ignore[arg-type]
        rows: list[_Row] = []
        for r, (citations, gscore) in zip(items, grounded):
            raw, norm, errors = self._row_cells(spec, r)
            if gscore is not None and gscore < self.options.ground_min_score:
                errors = [_UNGROUNDED, *errors]
            if injection.quoted_from(r.get("quote"), self.tainted):
                errors = [_INJECTED, *errors]
            conf = r.get("confidence") if isinstance(r.get("confidence"), (int, float)) else cand.confidence
            rows.append(_Row(raw=raw, norm=norm, key=_key(norm, raw), pass_name=pass_name, source=source, conf=conf, quote=r.get("quote"), citations=citations, gscore=gscore,
                             errors=errors))
        return rows

    @staticmethod
    def _accepted(r: _Row) -> bool:
        return _UNGROUNDED not in r.errors and _INJECTED not in r.errors

    def _array(self, name: str, spec: FieldSpec, ev: _Evidence) -> FieldResult:
        sets: dict[str, list[_Row]] = {}
        for p, cs in ev.cands.items():
            for c in cs:
                rows = self._rows(spec, c, p)
                if rows:
                    sets.setdefault(p, []).extend(rows)
        voters = {p for p in ev.asked if p == VERIFY or p in sets}
        evidence_sets = [p for p in sets if p != VERIFY] or list(sets)
        primary = max(evidence_sets, key=lambda p: (sum(self._accepted(r) for r in sets[p]), p == RULES), default=None)
        res = FieldResult(name=name, type=spec.type)
        if primary is None:
            res.provenance = self._provenance(name, ev, None, None)
            return res
        kept = [r for r in sets[primary] if self._accepted(r)]
        dropped = [r for r in sets[primary] if not self._accepted(r)]
        others = [p for p in voters if p != primary]
        for r in kept:
            if len(voters) >= 2:
                hits = sum(1 for p in others if any(_same_row(r.norm, o.norm) for o in sets.get(p, [])))
                r.agreement = round((1 + hits) / len(voters), 4)
            grounding_score = None if not self.options.ground else (r.gscore or 0.0)
            ok = 1.0 if not r.errors else max(0.0, 1.0 - len(r.errors) / max(1, len(spec.fields) or 1))
            conf, _ = calibration.combine(r.conf if r.source == "llm" else None, grounding_score, ok, r.agreement, source=r.source, rule_prior=r.conf if r.source == "rule" else None)
            r.conf_final = round(conf, 4)
        agree = round(sum(r.agreement for r in kept if r.agreement is not None) / max(1, sum(1 for r in kept if r.agreement is not None)), 4) if len(voters) >= 2 and kept else None
        res.provenance = self._provenance(name, ev, kept[0] if kept else dropped[0], agree)
        res.validation_errors = [f"row {i + 1}: {m}" for i, r in enumerate(sets[primary]) for m in r.errors]
        for p in others:
            alt = sets.get(p)
            if alt:
                res.candidates.append({"value": [r.norm for r in alt], "confidence": None, "quote": None, "source": alt[0].source, "pass": p})
        if not kept:
            return res
        completeness = self._completeness(spec, kept)
        mean = sum(r.conf_final for r in kept) / len(kept)
        conf = self._calibrate(name, mean * completeness)
        ambiguous = agree is not None and agree < LOW_AGREEMENT
        if conf < MIN_CONFIDENCE:
            return res
        res.status = "ambiguous" if ambiguous else "found"
        res.confidence = min(conf, AMBIGUOUS_CAP) if ambiguous else conf
        res.confidence_components = {"model": self._mean([r.conf for r in kept if r.source == "llm"]), "grounding": self._mean([r.gscore for r in kept]),
                                     "validator": round(sum(not r.errors for r in kept) / len(kept), 4), "agreement": agree, "completeness": round(completeness, 4)}
        res.value = [r.raw for r in kept]
        res.normalized_value = [r.norm for r in kept]
        res.items = [ItemResult(values=r.norm if isinstance(r.norm, dict) else {"value": r.norm}, raw=r.raw if isinstance(r.raw, dict) else {"value": r.raw}, confidence=r.conf_final,
                                citations=r.citations, source=r.source) for r in kept]
        res.citations = [c for r in kept for c in r.citations if c.grounded][:50]
        return res

    @staticmethod
    def _mean(values: list[float | None]) -> float | None:
        v = [x for x in values if x is not None]
        return round(sum(v) / len(v), 4) if v else None

    @staticmethod
    def _completeness(spec: FieldSpec, rows: list[_Row]) -> float:
        """How fully the rows are filled: the required columns when the schema names some, else the columns most rows have."""
        if not schema_mod.is_object_array(spec):
            return 1.0
        cols = [c.name for c in spec.fields if c.required]
        if not cols:
            cols = [c.name for c in spec.fields if sum(r.norm.get(c.name) is not None for r in rows) * 2 >= len(rows)]
        if not cols:
            return 1.0
        return sum(sum(r.norm.get(c) is not None for c in cols) / len(cols) for r in rows) / len(rows)


# ====================================================================== orchestration


def _rule_usable(spec: FieldSpec, cands: list[FieldCandidate], lang: str | None) -> bool:
    """Whether a rule's result is good enough that the model need not look at the field: it has enough confidence and reads as the field's type."""
    best = [c for c in cands if (c.confidence or 0.0) >= RULE_MIN_CONFIDENCE]
    if not best:
        return False
    if spec.type == "array":
        return any(isinstance(c.value, list) and c.value for c in best)
    for c in best:
        raw = c.value
        row = raw[0] if isinstance(raw, list) and raw else raw
        if isinstance(row, dict) and isinstance(row.get("values"), dict):
            raw = row["values"]
        if _blank(raw):
            continue
        norm, _ = schema_mod.normalize(spec, raw, lang=lang)
        if norm is not None and not schema_mod.validate_value(spec, norm):
            return True
    return False


def _most_common(models: list[str]) -> str | None:
    return max(set(models), key=models.count) if models else None


def _seed(spec: FieldSpec, ev: _Evidence) -> list[FieldCandidate]:
    """What the second pass is asked to check: the candidates found so far, most confident first (an array: the longest list of rows)."""
    flat = [c for p, cs in ev.cands.items() if p != VERIFY for c in cs]
    if spec.type == "array":
        flat = [max(flat, key=lambda c: len(c.value) if isinstance(c.value, list) else 0)]
    return sorted(flat, key=lambda c: -(c.confidence or 0))[:3]


class _Run:
    """One extraction: plans the extractors per field, collects their candidates, assembles the results and runs the optional second pass."""

    def __init__(self, doc: Document, schema: ExtractionSchema, schema_ref: ResolvedRef | None, options: ExtractOptions, ctx: RunContext) -> None:
        self.doc, self.schema, self.ref, self.options, self.ctx = doc, schema, schema_ref, options, ctx
        self.specs = schema_mod.field_specs(schema)
        self.names = list(self.specs)
        self.model_ok, self.why = _model_state(ctx, options)
        self.degraded = options.engine == "auto" and not self.model_ok
        self.mode = options.engine if options.engine != "auto" else ("hybrid" if self.model_ok else "rules")
        self.plan = {n: s.engine if s.engine != "auto" else self.mode for n, s in self.specs.items()}
        self.evidence = {n: _Evidence() for n in self.names}
        self.models: list[str] = []
        self.warnings: list[str] = [f"{NO_MODEL}. {self.why.message}" if self.why else NO_MODEL] if self.degraded else []
        self.stored = schema_ref.id if schema_ref and not schema_ref.id.startswith("inline:") else None
        self.scan = injection.Scan([], [])

    def warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)

    async def execute(self) -> ExtractionResult:
        self.scan = await to_thread(injection.scan, self.doc)
        if self.scan:
            self.warn(injection.warning(self.scan.findings))
        await self._rules()
        await self._first_model_pass()
        results = await self._assemble()
        results = await self._second_pass(results)
        if self.degraded:
            bare = [n for n in self.names if not self.specs[n].rules and results[n].status == "missing"]
            if bare:
                self.warn(f"These fields have no rules and are missing because no model is available: {', '.join(bare)}")
        return self._build(results)

    # ------------------------------------------------------------------ passes

    async def _rules(self) -> None:
        """Every field planned for rules, and the fields of hybrid mode that have rules."""
        fields = [n for n in self.names if self.plan[n] == "rules" or (self.plan[n] == "hybrid" and self.specs[n].rules)]
        if not fields:
            return
        self.ctx.check()
        got = await registry.get("extractor", "rules").extract(self.doc, self.schema, fields, self.options.model_copy(update={"engine": self.mode}), self.ctx)
        for n in fields:
            self.evidence[n].asked.add(RULES)
            self.evidence[n].cands[RULES] = got.get(n, [])

    async def _first_model_pass(self) -> None:
        """Fields planned for the model, and hybrid fields whose rules found nothing usable."""
        fields = [n for n in self.names if self.plan[n] == "llm" or (self.plan[n] == "hybrid" and (not self.specs[n].rules or not _rule_usable(
            self.specs[n], self.evidence[n].cands.get(RULES, []), self.doc.language)))]
        if not fields:
            return
        if not self.model_ok:
            if self.options.engine in ("llm", "hybrid"):
                raise self.why or DocIntelError("model_unavailable", "No model is available")
            if not self.degraded:
                self.warn(f"No model is available, so these fields were not read by a model: {', '.join(fields)}")
            return
        out = await self._ask(MODEL, fields)
        for n in fields:
            if n in out.asked:
                self.evidence[n].asked.add(MODEL)
            self.evidence[n].cands[MODEL] = out.candidates.get(n, [])

    async def _second_pass(self, results: dict[str, FieldResult]) -> dict[str, FieldResult]:
        """Asks the model once to check the fields that are ambiguous or below the threshold (all of them for `always`). Fields planned for rules only never reach a model."""
        o = self.options
        if o.second_pass == "off":
            return results
        pending = [n for n in self.names if self.plan[n] != "rules" and any(self.evidence[n].cands.values())
                   and (o.second_pass == "always" or results[n].status == "ambiguous" or results[n].confidence < o.second_pass_threshold)]
        if not pending:
            return results
        if not self.model_ok:
            if o.second_pass == "always":
                self.warn("A second pass was requested but no model is available")
            return results
        out = await self._ask(VERIFY, {n: _seed(self.specs[n], self.evidence[n]) for n in pending})
        for n in pending:
            if n in out.asked:
                self.evidence[n].asked.add(VERIFY)
                self.evidence[n].cands[VERIFY] = out.candidates.get(n, [])
        return await self._assemble()

    async def _ask(self, kind: str, payload: list[str] | dict[str, list[FieldCandidate]]) -> LlmOutcome:
        """One call of the model-backed extractor. An answer that stays unusable is reported, never raised: the fields then rest on the rules, or are missing. The second
        pass is optional, so any failure of it leaves the first answer standing; in `auto` mode so does an unreachable model."""
        self.ctx.check()
        ext = registry.get("extractor", "llm")
        try:
            if kind == VERIFY:
                out = await ext.verify(self.doc, self.schema, payload, self.options, self.ctx) if hasattr(ext, "verify") else LlmOutcome()
            elif hasattr(ext, "extract_detailed"):
                out = await ext.extract_detailed(self.doc, self.schema, payload, self.options, self.ctx)
            else:
                out = LlmOutcome(candidates=await ext.extract(self.doc, self.schema, payload, self.options, self.ctx), asked=set(payload))
        except DocIntelError as e:
            if not (e.code == "model_output_invalid" or kind == VERIFY or (self.options.engine == "auto" and e.code in ("model_failed", "model_unavailable"))):
                raise
            out = LlmOutcome(failed={f: e.message for f in payload})
        self.models.extend(out.models)
        for w in out.warnings:
            self.warn(w)
        if out.failed:
            names, reason = ", ".join(out.failed), next(iter(out.failed.values()))
            self.warn(f"The model did not give a usable answer for {names} ({reason}). " + ("The first answer stands" if kind == VERIFY
                                                                                           else "Those fields rest on the rules where there are any, and are otherwise missing"))
        for name in sorted(out.redacted):
            self.warn(f"'{name}' is personal data that was hidden from the model, so the model could not extract it")
        if out.dropped_keys:
            self.warn(f"The model returned {out.dropped_keys} value{'s' if out.dropped_keys != 1 else ''} that are not part of the schema; they were dropped")
        return out

    async def _assemble(self) -> dict[str, FieldResult]:
        assembler = _Assembler(self.doc, self.schema, self.specs, self.options, self.stored, self.scan.lines, self.plan, _most_common(self.models))
        return await to_thread(assembler.run, self.evidence)

    # ------------------------------------------------------------------ result

    def _build(self, results: dict[str, FieldResult]) -> ExtractionResult:
        specs, o = self.specs, self.options
        required = [n for n, s in specs.items() if s.required]
        missing = [n for n in required if results[n].status == "missing"]
        found = [r.confidence for r in results.values() if r.status == "found"]
        required_found = [results[n].confidence for n in required if results[n].status == "found"]
        overall = min(required_found) if required_found else (sum(found) / len(found) if found else 0.0)
        review = bool(missing) or any(results[n].status == "ambiguous" for n in required)
        if o.review_below is not None:
            review = review or any(results[n].status == "found" and results[n].confidence < o.review_below for n in required)
        return ExtractionResult(schema_ref=self.ref, fields=results, values={n: (r.normalized_value if r.status == "found" else None) for n, r in results.items()},
                                missing_required=missing, overall_confidence=round(overall, 4), needs_review=review, engine=self.mode, model=_most_common(self.models),
                                warnings=self.warnings, injections=self.scan.findings)


async def run_extraction(doc: Document, schema: ExtractionSchema, schema_ref: ResolvedRef | None, options: ExtractOptions, ctx: RunContext, *, project_id: str | None,
                         document_id: str | None, parse_hash: str) -> ExtractionResult:
    """Extracts the fields of `schema` from `doc`. `project_id` is accepted for callers that scope work by project; a stored schema id is already project scoped, so the
    engine does not need it. The orchestrator sets `result.usage` from `ctx.usage`."""
    result = await _Run(doc, schema_mod.check(schema), schema_ref, options, ctx).execute()
    result.document_id, result.parse_hash = document_id, parse_hash
    return result
