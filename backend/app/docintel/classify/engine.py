# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Classification: which engine answers, over which units of text, and what the answer becomes.

Engines are the registered `classifier` objects (`llm`, `embedding`, `local`, and any plugin). Each returns probabilities over the leaf labels; this module chooses and combines
them according to the taxonomy's engine policy (or `options.engine`), applies the taxonomy's rules for picking labels and for unknown documents, grounds the quotes a model
cited, and logs the prediction for drift monitoring.

Engine policy (`taxonomy.engine.mode`):
  llm, embedding, local   that engine only
  ensemble                weighted average of the ready engines named in `weights` (weights renormalised over the ones that answered)
  auto                    the trained local model once at least `min_labeled` reviewed examples went into an active model that passes `min_cv_accuracy` and knows every label;
                          its answer is replaced by the language model's when its top probability is below `local_threshold` and `llm_fallback` is on. Before that: the
                          language model, else embeddings, else a trained model that is ready, else `model_unavailable`.
Scopes: `document` (default), `page` (one result per page in `pages`, the document result aggregates them by text length) and `field` (the values of `options.fields` from the
extraction, each classified as a short text, in `fields`).
"""
import asyncio
import hashlib
import json
import threading
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, TypeVar

from app.docintel import injection, registry
from app.docintel.classify import local
from app.docintel.classify.drift import drift_report
from app.docintel.classify.taxonomy import SEP, LeafLabel, flatten, resolve_label
from app.docintel.document import FURNITURE, Document, Location, block_markdown
from app.docintel.errors import DocIntelError
from app.docintel.interfaces import ClassifierOutput, RunContext, to_thread
from app.docintel.models import Citation, ClassificationResult, ClassifierModelRecord, ClassifyOptions, ExtractionResult, LabelScore, ResolvedRef, Taxonomy
from app.stores import docintel as store

__all__ = ["add_labeled_example", "drift_report", "local_model_version", "run_classification", "select_labels", "train", "training_text"]

TRAIN_CHARS = 6000  # characters of a document used to train the local model and to embed it
ACTIVATION_TOLERANCE = 0.02  # a new model is activated unless it is more than this worse (cv accuracy) than the active one
CONCURRENCY = 4  # pages or fields classified at the same time
MAX_CITATIONS = 5
# a failing engine of the fallback chain is skipped; anything else (a quota, a bad input, an internal error) ends the call
_SKIPPABLE = {"model_unavailable", "model_failed", "model_output_invalid", "external_model_blocked", "forbidden"}
_train_locks: dict[str, threading.Lock] = {}
_train_locks_guard = threading.Lock()
T = TypeVar("T")


# ---------------------------------------------------------------- texts

def _title(doc: Document) -> str:
    meta = doc.metadata.get("title")
    if isinstance(meta, str) and meta.strip():
        return meta.strip()[:200]
    return next((b.text.strip()[:200] for b in doc.blocks if b.type == "heading" and b.text.strip()), "")


def training_text(doc: Document, taxonomy: Taxonomy) -> str:
    """The text the local model is trained on and predicts from, and the embedding classifier embeds: the document's title (metadata title, else the first heading) followed by
    the beginning of its text, `TRAIN_CHARS` characters in all. Deterministic. The taxonomy is part of the signature so a taxonomy can steer the text later; today it does not."""
    title, body = _title(doc), doc.text.strip()
    return ((title + "\n\n" if title and not body.startswith(title) else "") + body)[:TRAIN_CHARS]


def _page_markdown(doc: Document, number: int) -> str:
    return "\n\n".join(t for b in doc.page_blocks(number) if b.type not in FURNITURE and (t := block_markdown(b)))


def _value_text(v: Any) -> str:
    if isinstance(v, str):
        return v
    if isinstance(v, (list, tuple)):
        return "; ".join(_value_text(x) for x in v if x is not None)
    if isinstance(v, dict):
        return json.dumps(v, ensure_ascii=False, sort_keys=True, default=str)
    return "" if v is None else str(v)


@dataclass
class _Unit:
    """One piece of text to classify and the form each kind of engine gets it in."""
    key: str  # "document", "page 3" or a field name
    llm: str  # markdown for a language model, as much as `options.max_chars` allows
    embed: str  # training form, possibly redacted (it leaves the machine)
    local: str  # training form of the original
    page: int | None = None

    def text_for(self, clf: Any) -> str:
        if clf.id == "embedding":
            return self.embed
        return self.llm if clf.needs_model else self.local


async def _units(doc: Document, taxonomy: Taxonomy, options: ClassifyOptions, extraction: ExtractionResult | None, scope: str, redact: bool) -> tuple[list[_Unit], list[str]]:
    from app.docintel import pii

    warnings: list[str] = []
    safe = await to_thread(pii.redact_document, doc) if redact and scope != "field" else doc
    if scope == "document":
        if not safe.text.strip():
            return [], warnings
        return [_Unit("document", injection.neutralize(safe.markdown or safe.text)[:options.max_chars], training_text(safe, taxonomy), training_text(doc, taxonomy))], warnings
    if scope == "page":
        units = []
        for page in doc.pages:
            text = doc.page_text(page.number).strip()
            if not text:
                continue
            units.append(_Unit(f"page {page.number}", injection.neutralize(_page_markdown(safe, page.number))[:options.max_chars], safe.page_text(page.number)[:TRAIN_CHARS], text[:TRAIN_CHARS], page.number))
        if len(units) < len(doc.pages):
            warnings.append(f"{len(doc.pages) - len(units)} of {len(doc.pages)} pages have no text and were not classified")
        return units, warnings
    if extraction is None or not options.fields:
        raise DocIntelError("invalid_input", "Classifying extracted fields needs the extraction result and the field names in options.fields")
    units = []
    for name in options.fields:
        text = _value_text(extraction.values.get(name)).strip()
        if not text:
            warnings.append(f"The field '{name}' has no value, so it was not classified")
            continue
        shown = await to_thread(pii.redact_text, text, doc.language) if redact else text
        units.append(_Unit(name, shown[:options.max_chars], shown[:TRAIN_CHARS], text[:TRAIN_CHARS]))
    return units, warnings


# ---------------------------------------------------------------- engines

@dataclass
class _Decision:
    scores: dict[str, float]
    engine: str
    details: dict[str, Any]
    model: str | None = None
    rationale: str | None = None
    quotes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _summary(out: ClassifierOutput, k: int) -> dict[str, Any]:
    top = sorted(out.scores.items(), key=lambda kv: -kv[1])[:k]
    s: dict[str, Any] = {"top": [{"label": label, "confidence": round(p, 4)} for label, p in top if p > 0], "model": out.model}
    if out.details:
        s["details"] = out.details
    return s


def _decision(out: ClassifierOutput, engine: str, details: dict[str, Any]) -> _Decision:
    return _Decision(scores=out.scores, engine=engine, details=details, model=out.model, rationale=out.rationale, quotes=out.quotes)


async def _ask(cid: str, unit: _Unit, taxonomy: Taxonomy, taxonomy_id: str | None, options: ClassifyOptions, ctx: RunContext) -> ClassifierOutput:
    clf = registry.get("classifier", cid)
    return await clf.classify(unit.text_for(clf), taxonomy, taxonomy_id, options, ctx)


def _local_for_policy(taxonomy: Taxonomy, taxonomy_id: str | None, leaves: list[LeafLabel], ctx: RunContext) -> tuple[bool, str]:
    """Whether the `auto` policy hands over to the trained model: it is ready (an active model that passes `min_cv_accuracy`), was trained on at least `min_labeled`
    examples, and knows every label of this taxonomy version."""
    clf = registry.find("classifier", "local")
    if clf is None:
        return False, "the trained local classifier is not installed"
    ok, why = clf.ready(taxonomy_id, taxonomy, ctx)
    if not ok:
        return False, why
    record = store.active_classifier_model(taxonomy_id or "")
    assert record is not None
    if record["n_examples"] < taxonomy.engine.min_labeled:
        return False, f"the active model was trained on {record['n_examples']} reviewed examples and this taxonomy waits for {taxonomy.engine.min_labeled}"
    missing = sorted({leaf.path for leaf in leaves} - set(record["labels"]))
    if missing:
        return False, f"the active model has no examples of {', '.join(missing[:3])}{' and more' if len(missing) > 3 else ''}"
    return True, ""


async def _auto(unit: _Unit, taxonomy: Taxonomy, taxonomy_id: str | None, leaves: list[LeafLabel], options: ClassifyOptions, ctx: RunContext, details: dict[str, Any]) -> _Decision:
    policy = taxonomy.engine
    candidates: dict[str, Any] = {}
    details["candidates"] = candidates
    use_local, why_not = _local_for_policy(taxonomy, taxonomy_id, leaves, ctx)
    if use_local:
        out = await _ask("local", unit, taxonomy, taxonomy_id, options, ctx)
        candidates["local"] = _summary(out, options.top_k)
        if max(out.scores.values(), default=0.0) >= policy.local_threshold or not policy.llm_fallback:
            return _decision(out, "local", details)
        try:
            llm_out = await _ask("llm", unit, taxonomy, taxonomy_id, options, ctx)
        except DocIntelError as e:
            if e.code not in _SKIPPABLE:
                raise
            candidates["llm"] = {"error": e.message}
            decision = _decision(out, "local", details)
            decision.warnings.append(f"The trained model was unsure and the language model could not be asked: {e.message}")
            return decision
        candidates["llm"] = _summary(llm_out, options.top_k)
        details["fallback"] = "local_below_threshold"
        return _decision(llm_out, "llm", details)
    details["local_skipped"] = why_not
    skipped: dict[str, str] = {}
    for cid in ("llm", "embedding", "local"):
        if registry.find("classifier", cid) is None:
            continue
        try:
            out = await _ask(cid, unit, taxonomy, taxonomy_id, options, ctx)
        except DocIntelError as e:
            if e.code not in _SKIPPABLE:
                raise
            skipped[cid] = e.message
            continue
        candidates[cid] = _summary(out, options.top_k)
        if skipped:
            details["skipped"] = skipped
        decision = _decision(out, cid, details)
        if cid != "llm":
            decision.warnings.append(f"The language model was not used ({skipped.get('llm', 'unavailable')}), so the {'embedding' if cid == 'embedding' else 'trained'} classifier answered")
        return decision
    names = {"llm": "language model", "embedding": "embedding model", "local": "trained classifier"}
    raise DocIntelError("model_unavailable", "No engine can classify documents right now. " + " ".join(f"The {names.get(k, k)}: {v.rstrip('.')}." for k, v in skipped.items()) +
                        " Add a local model to the Document Intelligence route in AI Gateway, or train a classifier from reviewed documents.", details={"engines": skipped})


async def _ensemble(unit: _Unit, taxonomy: Taxonomy, taxonomy_id: str | None, options: ClassifyOptions, ctx: RunContext, details: dict[str, Any]) -> _Decision:
    wanted = {cid: w for cid, w in taxonomy.engine.weights.items() if w > 0}
    ready: list[str] = []
    skipped: dict[str, str] = {}
    for cid in wanted:
        clf = registry.find("classifier", cid)
        if clf is None:
            skipped[cid] = "no such engine is installed"
            continue
        ok, why = clf.ready(taxonomy_id, taxonomy, ctx)
        if ok:
            ready.append(cid)
        else:
            skipped[cid] = why
    answers = await asyncio.gather(*(_ask(cid, unit, taxonomy, taxonomy_id, options, ctx) for cid in ready), return_exceptions=True)
    outputs: dict[str, ClassifierOutput] = {}
    for cid, ans in zip(ready, answers):
        if isinstance(ans, DocIntelError) and ans.code in _SKIPPABLE:
            skipped[cid] = ans.message
        elif isinstance(ans, BaseException):
            raise ans
        else:
            outputs[cid] = ans
    if not outputs:
        raise DocIntelError("model_unavailable", "No engine of the ensemble can answer right now. " + " ".join(f"{k}: {v.rstrip('.')}." for k, v in skipped.items()), details={"engines": skipped})
    total = sum(wanted[cid] for cid in outputs)
    weights = {cid: round(wanted[cid] / total, 4) for cid in outputs}
    scores: dict[str, float] = {}
    for cid, out in outputs.items():
        for label, p in out.scores.items():
            scores[label] = scores.get(label, 0.0) + weights[cid] * p
    details["weights"] = weights
    details["candidates"] = {cid: _summary(out, options.top_k) for cid, out in outputs.items()}
    if skipped:
        details["skipped"] = skipped
    lead = outputs.get("llm") or next(iter(outputs.values()))
    return _Decision(scores=scores, engine="ensemble", details=details, model=lead.model, rationale=lead.rationale, quotes=lead.quotes,
                     warnings=[f"The engine '{k}' was left out of the ensemble: {v}" for k, v in skipped.items()])


async def _decide(unit: _Unit, taxonomy: Taxonomy, taxonomy_id: str | None, leaves: list[LeafLabel], options: ClassifyOptions, ctx: RunContext, mode: str, selected_by: str,
                  local_version: int | None) -> _Decision:
    details: dict[str, Any] = {"selected_by": selected_by, "local_model_version": local_version}
    if mode == "auto":
        return await _auto(unit, taxonomy, taxonomy_id, leaves, options, ctx, details)
    if mode == "ensemble":
        return await _ensemble(unit, taxonomy, taxonomy_id, options, ctx, details)
    out = await _ask(mode, unit, taxonomy, taxonomy_id, options, ctx)
    details["candidates"] = {mode: _summary(out, options.top_k)}
    return _decision(out, mode, details)


# ---------------------------------------------------------------- picking labels

def select_labels(scores: dict[str, float], taxonomy: Taxonomy) -> tuple[list[tuple[str, float]], bool, bool]:
    """(labels, unknown, needs_review) from probabilities over the leaves.
    Single-label takes the top label when its probability reaches `unknown.min_confidence`. Multi-label takes every label that reaches it, and when none does but the best is
    above half of it, takes that one and asks for review. Otherwise the result is unknown and `labels` holds the best guess (at most one) for the unknown policy to use."""
    minc = taxonomy.unknown.min_confidence
    ranked = sorted(((label, p) for label, p in scores.items() if p > 0), key=lambda x: -x[1])
    if not ranked:
        return [], True, False
    if taxonomy.multi_label:
        chosen = [x for x in ranked if x[1] >= minc]
        if not chosen and ranked[0][1] > minc / 2:
            return ranked[:1], False, True
    else:
        chosen = ranked[:1] if ranked[0][1] >= minc else []
    return (chosen, False, False) if chosen else (ranked[:1], True, False)


def _marginals(scores: dict[str, float]) -> dict[str, float]:
    out: dict[str, float] = {}
    for path, p in scores.items():
        parts = path.split(SEP)
        for i in range(1, len(parts) + 1):
            key = SEP.join(parts[:i])
            out[key] = out.get(key, 0.0) + p
    return out


def _label_score(path: str, p: float, marginal: dict[str, float]) -> LabelScore:
    """A leaf with its path and the probability of each level given the one above (their product is the leaf's probability)."""
    parts = path.split(SEP)
    levels: list[float] = []
    above = 1.0
    for i in range(1, len(parts) + 1):
        m = marginal.get(SEP.join(parts[:i]), 0.0)
        levels.append(round(m / above, 4) if above > 0 else 0.0)
        above = m
    return LabelScore(label=path, path=parts, confidence=round(p, 4), level_confidences=levels)


def _outcome(scores: dict[str, float], taxonomy: Taxonomy) -> tuple[list[LabelScore], bool, bool]:
    """(labels, unknown, needs_review) with the taxonomy's unknown policy applied."""
    chosen, unknown, review = select_labels(scores, taxonomy)
    marginal = _marginals(scores)
    policy = taxonomy.unknown
    if not unknown:
        return [_label_score(label, p, marginal) for label, p in chosen], unknown, review
    best = chosen[0][1] if chosen else 0.0
    if policy.mode == "label":
        return [LabelScore(label=policy.label, path=policy.label.split(SEP), confidence=round(max(0.0, 1.0 - best), 4))], True, False
    if policy.mode == "review":
        return [_label_score(label, p, marginal) for label, p in chosen], True, True
    return [], True, False


def _locate(doc: Document, quote: str, page: int | None) -> list[Location]:
    return doc.locate(quote, page=page) or (doc.locate(quote) if page is not None else [])


def _ground(doc: Document, quotes: list[str], page: int | None) -> list[Citation]:
    """Citations for the quotes a model gave. A quote that runs across blocks is not found as a whole, so its longest lines are tried, longest first; the citation then holds
    the line that was found."""
    out: list[Citation] = []
    for quote in quotes[:MAX_CITATIONS]:
        lines = sorted((x.strip() for x in quote.splitlines() if len(x.strip()) >= 8), key=len, reverse=True)[:3]
        for attempt in (quote, *(x for x in lines if x != quote.strip())):
            locations = _locate(doc, attempt, page)
            if locations:
                loc = locations[0]
                out.append(Citation(page=loc.page, bbox=loc.bbox, quote=loc.quote, block_id=loc.block_id, grounded=True, match_score=loc.score, source="llm"))
                break
        else:
            out.append(Citation(quote=quote, grounded=False, match_score=0.0, source="llm"))
    return out


# ---------------------------------------------------------------- running

async def _map(fn: Callable[[_Unit], Awaitable[T]], items: list[_Unit], limit: int) -> list[T]:
    """`fn` over `items` with at most `limit` at a time; the first failure cancels the rest and is raised as itself."""
    sem = asyncio.Semaphore(limit)
    results: list[Any] = [None] * len(items)

    async def one(i: int, item: _Unit) -> None:
        async with sem:
            results[i] = await fn(item)

    try:
        async with asyncio.TaskGroup() as group:
            for i, item in enumerate(items):
                group.create_task(one(i, item))
    except BaseExceptionGroup as group_error:
        raise group_error.exceptions[0] from None
    return results


async def _log(taxonomy_id: str | None, ctx: RunContext, scores: dict[str, float], engine: str) -> None:
    if taxonomy_id is None or not ctx.run_id:
        return
    top = max(scores, key=lambda k: scores[k]) if scores and max(scores.values()) > 0 else None
    await to_thread(store.log_prediction, taxonomy_id, ctx.run_id, top, round(scores[top], 4) if top else None, engine)


def local_model_version(taxonomy_id: str | None) -> int | None:
    """The version of the taxonomy's active trained model, or None. Part of a classification's cache key."""
    if not taxonomy_id:
        return None
    record = store.active_classifier_model(taxonomy_id)
    return int(record["version"]) if record else None


async def run_classification(doc: Document, taxonomy: Taxonomy, taxonomy_ref: ResolvedRef | None, taxonomy_id: str | None, options: ClassifyOptions, ctx: RunContext, *,
                             extraction: ExtractionResult | None, parse_hash: str, document_id: str | None, project_id: str | None) -> ClassificationResult:
    """Classifies a document (or its pages, or extracted field values) against a taxonomy. `taxonomy_id` None is an inline taxonomy: it can use the language model and the embedding
    engine but has no trained model and no prediction log. `project_id` is accepted for engines and plugins that scope by project; the built-in ones do not need it."""
    leaves = flatten(taxonomy)
    scope = options.scope or taxonomy.scope
    mode = options.engine or taxonomy.engine.mode
    selected_by = "request" if options.engine else "policy"
    local_version = local_model_version(taxonomy_id)
    units, warnings = await _units(doc, taxonomy, options, extraction, scope, options.redact_before_model and mode != "local")
    scan = await to_thread(injection.scan, doc)
    if scan:
        warnings.append(injection.warning(scan.findings))
    base = ClassificationResult(taxonomy_ref=taxonomy_ref, document_id=document_id, parse_hash=parse_hash, scope=scope, warnings=warnings, injections=scan.findings)

    async def one(unit: _Unit) -> ClassificationResult:
        ctx.check()
        dec = await _decide(unit, taxonomy, taxonomy_id, leaves, options, ctx, mode, selected_by, local_version)
        scores = {leaf.path: round(dec.scores.get(leaf.path, 0.0), 4) for leaf in leaves}
        labels, unknown, review = _outcome(scores, taxonomy)
        citations = await to_thread(_ground, doc, dec.quotes, unit.page) if options.citations and scope != "field" and dec.quotes else []
        return ClassificationResult(taxonomy_ref=taxonomy_ref, scope=scope, labels=labels, scores=scores, unknown=unknown, needs_review=review, engine=dec.engine,
                                    engine_details={**dec.details, **({"page": unit.page} if unit.page else {})}, rationale=dec.rationale if options.rationale else None,
                                    citations=citations, model=dec.model, warnings=dec.warnings)

    if not units:
        base.engine, base.unknown, base.needs_review = "none", True, True
        base.scores = {leaf.path: 0.0 for leaf in leaves}
        base.labels = _outcome(base.scores, taxonomy)[0]
        base.warnings.append("There was no text to classify, so no engine was asked")
        base.engine_details = {"selected_by": selected_by, "local_model_version": local_version}
        return base
    if scope == "document":
        res = await one(units[0])
        res.document_id, res.parse_hash, res.warnings, res.injections = document_id, parse_hash, [*warnings, *res.warnings], scan.findings
        await _log(taxonomy_id, ctx, res.scores, res.engine)
        return res
    results = await _map(one, units, CONCURRENCY)
    engines = Counter(r.engine for r in results)
    base.engine = engines.most_common(1)[0][0]
    base.engine_details = {"selected_by": selected_by, "local_model_version": local_version, "engines": dict(engines)}
    base.model = next((r.model for r in results if r.model), None)
    base.needs_review = any(r.needs_review for r in results)
    base.warnings = list(dict.fromkeys([*warnings, *(w for r in results for w in r.warnings)]))
    if scope == "field":
        base.fields = {u.key: r for u, r in zip(units, results)}
        for r in results:
            await _log(taxonomy_id, ctx, r.scores, r.engine)
        return base
    weights = [max(1, len(u.local)) for u in units]
    base.scores = {leaf.path: round(sum(w * r.scores[leaf.path] for w, r in zip(weights, results)) / sum(weights), 4) for leaf in leaves}
    base.labels, base.unknown, review = _outcome(base.scores, taxonomy)
    base.needs_review = base.needs_review or review
    base.pages = results
    base.citations = [c for r in results for c in r.citations][:MAX_CITATIONS * 2]
    await _log(taxonomy_id, ctx, base.scores, base.engine)
    return base


# ---------------------------------------------------------------- reviewed examples and training

def add_labeled_example(project_id: str, taxonomy_id: str, document_id: str | None, doc: Document, taxonomy: Taxonomy, labels: list[str], user: str, source: str = "review", *,
                        page: int | None = None, text: str | None = None) -> bool:
    """Stores a reviewed (text, labels) pair as training data for the taxonomy; True when a new row was added (the same text again replaces its labels). The text is
    `training_text(doc, taxonomy)`, or that page's text with `page` (page-scope taxonomies), or `text` itself (field-scope taxonomies, where the text is the field value).
    Labels may be written as a path, an alias or loosely (`Finance Invoice`); they must be labels of the taxonomy, or its unknown label."""
    leaves = flatten(taxonomy)
    unknown = taxonomy.unknown.label if taxonomy.unknown.mode == "label" else None
    resolved: list[str] = []
    for raw in labels:
        label = raw if raw == unknown else resolve_label(raw, leaves)
        if label is None:
            raise DocIntelError("invalid_input", f"'{raw}' is not a label of the taxonomy '{taxonomy.name}'")
        if label not in resolved:
            resolved.append(label)
    if not taxonomy.multi_label and len(resolved) != 1:
        raise DocIntelError("invalid_input", f"The taxonomy '{taxonomy.name}' takes exactly one label per example, and {len(resolved)} were given")
    if text is not None:
        body = text
    elif page is not None:
        body = doc.page_text(page)[:TRAIN_CHARS]
    else:
        body = training_text(doc, taxonomy)
    body = body.strip()
    if not body:
        raise DocIntelError("invalid_input", "The document has no text, so it cannot be used as a training example")
    return store.add_training_example(project_id, taxonomy_id, document_id, resolved, body, hashlib.sha256(body.encode()).hexdigest(), source, user)


def _train_sync(taxonomy_id: str, taxonomy: Taxonomy, version: str, algorithm: str, user: str, activate: bool) -> dict[str, Any]:
    with _train_locks_guard:
        lock = _train_locks.setdefault(taxonomy_id, threading.Lock())
    with lock:  # one training per taxonomy at a time, so the activation decision sees the model the previous training saved
        model = local.fit(taxonomy, store.list_training_examples(taxonomy_id), algorithm)
        current = store.active_classifier_model(taxonomy_id)
        better = current is None or model.metrics["cv_accuracy"] >= float(current["metrics"].get("cv_accuracy", 0.0)) - ACTIVATION_TOLERANCE
        return local.save(taxonomy_id, version, model, user, activate and better)


async def train(taxonomy_id: str, user: str, *, algorithm: str = "auto", activate: bool = True) -> ClassifierModelRecord:
    """Trains the local classifier for the latest version of a stored taxonomy on its reviewed examples and saves it as a new model version. The version becomes active only
    when `activate` is true and it is not worse than the active one by more than `ACTIVATION_TOLERANCE` in cross-validated accuracy; otherwise it is stored inactive, and the
    active version keeps serving. Raises `no_training_data` when fewer than two labels have two or more reviewed examples."""
    from app.docintel import configs

    cfg = store.get_config(taxonomy_id)
    if not cfg or cfg["kind"] != "taxonomy":
        raise DocIntelError("not_found", f"There is no taxonomy with the id {taxonomy_id}")
    ref, taxonomy, _ = configs.resolve(taxonomy_id)
    row = await to_thread(_train_sync, taxonomy_id, taxonomy, ref.version, algorithm, user, activate)
    return ClassifierModelRecord.model_validate(row)
