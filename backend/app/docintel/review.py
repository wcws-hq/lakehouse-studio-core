# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Human review: items in queues, the actions a reviewer takes on them, and what every decision teaches the system.

An item holds a snapshot (`proposed`) of what a run produced and, once resolved, the final values and labels (`resolved`). The run's stored results are never changed by a
queue action: the item holds the correction. Shapes:

    proposed = {"fields": {name: {"value", "confidence", "status"}}, "labels": [{"label", "confidence"}], "label_confidence", "confidence", "missing": [...]}
    resolved = {"status": "accepted|corrected|rejected", "fields": {name: value}, "labels": [label paths], "corrected_fields": [names], "corrected_labels": bool}

Every action writes a `review_actions` row, so the history of an item is complete. Concurrent edits are caught by the item's `version` (`expected_version`); the first
writer wins and the other gets `version_conflict`. A resolved item only accepts `comment` and `reopen`.

What a decision teaches (accept, correct_value, correct_label; reject teaches nothing)
* field feedback (`store.add_field_feedback`): one row per field the run had, correct when the reviewer left it as it was (this is what calibration is fitted from);
* training examples for the taxonomy (`classify.engine.add_labeled_example`);
* the project's automatic evaluation set `reviewed` (`store.upsert_eval_example`, merged), so the next evaluation run sees the corrected documents.
Those writes happen after the item itself is saved, so a problem in them never loses the reviewer's decision: it is logged and listed in the action's `warnings`.

`record_corrections` applies the same corrections for a document without a review item (the document viewer), and also writes them onto the stored run so a reload
shows them, keeping the original in the field's `provenance`.
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from app.agents.db import now_iso
from app.docintel import observability
from app.docintel.errors import DocIntelError
from app.docintel.interfaces import to_thread
from app.docintel.models import IDENT, Citation, ExtractionSchema, Facts, LabelScore, ReviewActionIn, ReviewItem, Taxonomy
from app.stores import docintel as store
from app.stores import settings as settings_store

log = logging.getLogger("uvicorn.error")

PRIORITIES = ("low", "normal", "high", "urgent")
OPEN_STATUSES = ("open", "in_review", "escalated")
RESOLVED_STATUSES = ("accepted", "corrected", "rejected", "closed")
EVAL_SET = "reviewed"
MAX_CORRECTIONS = 200
MAX_VALUE_CHARS = 50_000


# ====================================================================== items

def proposed_from_facts(facts: Facts) -> dict[str, Any]:
    """The snapshot of a run's results that a reviewer sees and corrects."""
    names = list(dict.fromkeys([*facts.fields, *facts.field_status, *facts.field_confidence]))
    fields = {n: {"value": facts.fields.get(n), "confidence": float(facts.field_confidence.get(n, 0.0)),
                  "status": facts.field_status.get(n) or ("found" if facts.fields.get(n) is not None else "missing")} for n in names}
    labels = [{"label": label, "confidence": float(facts.scores.get(label, facts.label_confidence if i == 0 else 0.0))} for i, label in enumerate(facts.labels)]
    return {"fields": fields, "labels": labels, "label_confidence": float(facts.label_confidence), "confidence": float(facts.confidence), "missing": list(facts.missing)}


def create_item(project_id: str, queue_id: str, *, document_id: str | None, run_id: str | None, reason: str, proposed: dict[str, Any], priority: str | None = None,
                sla_hours: int | None = None, user: str, assignee: str | None = None, unassigned: bool = False) -> ReviewItem:
    """A new open item. The priority defaults to the queue's, the due time comes from `sla_hours` or the queue's SLA, and the assignee is the next person in the queue's
    rotation unless `assignee` names one or `unassigned` leaves the item for nobody."""
    q = store.get_queue(queue_id)
    if not q or q["project_id"] != project_id:
        raise DocIntelError("not_found", f"The review queue '{queue_id}' does not exist in this project")
    prio = priority or q["default_priority"]
    if prio not in PRIORITIES:
        raise DocIntelError("invalid_input", f"The priority must be one of: {', '.join(PRIORITIES)}")
    sla = sla_hours if sla_hours is not None else q["sla_hours"]
    due = (datetime.now(timezone.utc) + timedelta(hours=sla)).isoformat(timespec="milliseconds") if sla else None
    who = None if unassigned else (assignee or store.next_assignee(queue_id))
    row = store.create_review_item(queue_id=queue_id, project_id=project_id, document_id=document_id, run_id=run_id, status="open", priority=prio, assignee=who, due_at=due,
                                   reason=reason, proposed=proposed)
    store.add_review_action(row["id"], user, "created", {"reason": reason, "queue_id": queue_id, "assignee": who, "priority": prio, "due_at": due})
    observability.review_event("created")
    return ReviewItem(**row)


def resolve_user(name: str) -> str:
    """The username of the active user `name` refers to (case does not matter), or `not_found`."""
    for u in settings_store.list_principals("user"):
        if u["active"] and u["username"].lower() == name.strip().lower():
            return u["username"]
    raise DocIntelError("not_found", f"There is no active user named '{name}'")


# ====================================================================== what a run knew

@dataclass
class _Scope:
    project_id: str
    document_id: str | None
    run: dict[str, Any] | None
    language: str | None = None
    schema_ref: dict[str, Any] | None = None  # the run's resolved schema reference
    schema: ExtractionSchema | None = None
    taxonomy_ref: dict[str, Any] | None = None
    taxonomy: Taxonomy | None = None

    @property
    def run_id(self) -> str | None:
        return self.run["id"] if self.run else None

    @property
    def schema_id(self) -> str | None:
        """The stored schema's id; an inline schema (used once, not stored) has none, so nothing can be learned for it."""
        sid = (self.schema_ref or {}).get("id")
        return sid if sid and not str(sid).startswith("inline:") else None

    @property
    def taxonomy_id(self) -> str | None:
        tid = (self.taxonomy_ref or {}).get("id")
        return tid if tid and not str(tid).startswith("inline:") else None


def _resolve_config(ref: dict[str, Any] | None) -> Any:
    if not ref or not ref.get("id") or str(ref["id"]).startswith("inline:"):
        return None
    from app.docintel import configs

    try:
        return configs.resolve(ref["id"], ref.get("version"))[1]
    except DocIntelError:
        return None  # deleted since: the correction is still recorded, just not checked against it


def _scope(project_id: str, document_id: str | None, run: dict[str, Any] | None, taxonomy_id: str | None = None) -> _Scope:
    versions = (run or {}).get("versions") or {}
    doc = store.get_document(document_id) if document_id else None
    s = _Scope(project_id, document_id, run, language=(doc or {}).get("language"), schema_ref=versions.get("schema_ref"), taxonomy_ref=versions.get("taxonomy_ref"))
    if taxonomy_id:
        s.taxonomy_ref = {"id": taxonomy_id, "version": None}
    elif not s.taxonomy_ref:  # a run made without classification (or before a taxonomy was set): corrections go to the project's default taxonomy
        default = (((store.get_project(project_id) or {}).get("settings") or {}).get("default_taxonomy"))
        if default:
            s.taxonomy_ref = {"id": default["id"], "version": default.get("version")}
    s.schema = _resolve_config(s.schema_ref)
    s.taxonomy = _resolve_config(s.taxonomy_ref)
    return s


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        return abs(a - b) <= 1e-9 * max(1.0, abs(a), abs(b))
    return a == b


# ====================================================================== corrections

@dataclass
class _Applied:
    """What one decision means, checked and ready to write."""
    values: dict[str, Any] = field(default_factory=dict)  # corrected fields, normalized (None: the reviewer says there is no value)
    raw: dict[str, Any] = field(default_factory=dict)  # as the reviewer entered them
    labels: list[str] | None = None  # corrected labels (canonical paths)
    accepted: bool = False
    resolved_fields: dict[str, Any] = field(default_factory=dict)
    resolved_labels: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)  # corrected fields whose value differs from what the run proposed

    @property
    def labels_confirmed(self) -> bool:
        """The reviewer vouched for the labels: accepted them, or gave the right ones."""
        return self.accepted or self.labels is not None


def _normalize(scope: _Scope, proposed: dict[str, Any], corrections: dict[str, Any]) -> dict[str, Any]:
    if len(corrections) > MAX_CORRECTIONS:
        raise DocIntelError("invalid_input", f"At most {MAX_CORRECTIONS} fields can be corrected at once")
    from app.docintel.extract import schema as schema_mod

    specs = schema_mod.field_specs(scope.schema) if scope.schema else None
    known = set(proposed.get("fields") or {})
    out: dict[str, Any] = {}
    for name, raw in corrections.items():
        if len(str(raw)) > MAX_VALUE_CHARS:
            raise DocIntelError("invalid_input", f"The value of '{name}' is too long")
        if specs is not None and name not in specs:
            raise DocIntelError("invalid_input", f"The schema has no field '{name}'. Fields: {', '.join(specs)}")
        if specs is None and not (name in known or IDENT.match(name)):
            raise DocIntelError("invalid_input", f"'{name}' is not a valid field name")
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            out[name] = None
        elif specs is not None:
            value, msgs = schema_mod.normalize(specs[name], raw, lang=scope.language)
            if value is None:
                raise DocIntelError("invalid_input", f"'{name}': {msgs[0] if msgs else 'the value could not be read'}")
            problems = schema_mod.validate_value(specs[name], value)
            if problems:
                raise DocIntelError("invalid_input", f"'{name}': {problems[0]}")
            out[name] = value
        else:
            out[name] = raw.strip() if isinstance(raw, str) else raw
    return out


def _canonical_labels(scope: _Scope, labels: list[str]) -> list[str]:
    wanted = [x.strip() for x in labels if isinstance(x, str) and x.strip()]
    if not wanted:
        raise DocIntelError("invalid_input", "Give the right label")
    t = scope.taxonomy
    if t is None:
        return list(dict.fromkeys(wanted))
    from app.docintel.classify import taxonomy as taxonomy_mod

    leaves = taxonomy_mod.flatten(t)
    unknown = t.unknown.label if t.unknown.mode == "label" else None
    out: list[str] = []
    for raw in wanted:
        label = raw if raw == unknown else taxonomy_mod.resolve_label(raw, leaves)
        if label is None:
            raise DocIntelError("invalid_input", f"'{raw}' is not a label of the taxonomy '{t.name}'")
        if label not in out:
            out.append(label)
    if not t.multi_label and len(out) != 1:
        raise DocIntelError("invalid_input", f"The taxonomy '{t.name}' takes exactly one label per document")
    return out


def _proposed_values(proposed: dict[str, Any]) -> dict[str, Any]:
    return {n: f["value"] for n, f in (proposed.get("fields") or {}).items() if f.get("value") is not None}


def _apply(scope: _Scope, proposed: dict[str, Any], *, corrections: dict[str, Any] | None, labels: list[str] | None, accepted: bool) -> _Applied:
    a = _Applied(accepted=accepted)
    if corrections:
        a.raw = dict(corrections)
        a.values = _normalize(scope, proposed, corrections)
    if labels is not None:
        a.labels = _canonical_labels(scope, labels)
    merged = _proposed_values(proposed)
    for name, value in a.values.items():
        if value is None:
            merged.pop(name, None)
        else:
            merged[name] = value
    a.resolved_fields = merged
    a.resolved_labels = a.labels if a.labels is not None else [x["label"] for x in proposed.get("labels") or []]
    original = _proposed_values(proposed)
    a.changed = [n for n, v in a.values.items() if not _same(v, original.get(n))]
    return a


def _write_feedback(scope: _Scope, proposed: dict[str, Any], a: _Applied) -> int:
    """One row per field the run had (and per corrected field): correct when the reviewer left the value as it was or confirmed the same one. A run's field has one verdict
    (`store.add_field_feedback` replaces it), and the model's own output stays its baseline: a value corrected earlier is not a prediction that was right, so a repeated or
    second submission neither doubles a row nor turns a correction into a hit."""
    if not scope.schema_id:
        return 0
    version = (scope.schema_ref or {}).get("version")
    n = 0
    for name, f in (proposed.get("fields") or {}).items():
        predicted, conf = f.get("value"), f.get("confidence")
        prior = store.get_field_feedback(scope.schema_id, scope.run_id, name) if scope.run_id else None
        if prior:
            predicted, conf = prior["predicted"], prior["confidence"]
        if name in a.values:
            corrected = a.values[name]
            ok = _same(predicted, corrected)
        elif prior:
            corrected, ok = prior["corrected"], prior["correct"]
        elif predicted is not None:
            corrected, ok = predicted, True
        else:
            continue
        store.add_field_feedback(scope.project_id, scope.schema_id, version, name, scope.document_id, scope.run_id, predicted, corrected, conf, ok)
        n += 1
    for name, corrected in a.values.items():
        if name not in (proposed.get("fields") or {}):
            store.add_field_feedback(scope.project_id, scope.schema_id, version, name, scope.document_id, scope.run_id, None, corrected, None, False)
            n += 1
    return n


async def _add_example(scope: _Scope, actor: str, labels: list[str]) -> int:
    if not (scope.taxonomy_id and scope.taxonomy and scope.document_id and labels):
        return 0
    from app.docintel import service
    from app.docintel.classify import engine as classify_engine

    doc = await service.load_parsed(scope.document_id)
    added = await to_thread(classify_engine.add_labeled_example, scope.project_id, scope.taxonomy_id, scope.document_id, doc, scope.taxonomy, labels, actor, "review")
    return int(added)


def _write_eval(scope: _Scope, actor: str, a: _Applied, notes: str) -> str | None:
    """Merges the reviewed values into the project's automatic evaluation set (created on first use, tied to the run's schema and taxonomy)."""
    if not scope.document_id or not (a.resolved_fields or (a.labels_confirmed and a.resolved_labels)):
        return None
    schema = {"id": scope.schema_id, "version": None} if scope.schema_id else None
    taxonomy = {"id": scope.taxonomy_id, "version": None} if scope.taxonomy_id else None
    s = store.find_eval_set(scope.project_id, EVAL_SET)
    if s is None:
        try:
            s = store.create_eval_set(scope.project_id, EVAL_SET, "Documents whose results a person reviewed. Filled in automatically from review decisions.", schema, taxonomy, {}, True, actor)
        except store.Conflict:
            s = store.find_eval_set(scope.project_id, EVAL_SET)
    if s is None:
        return None
    updates: dict[str, Any] = {}
    for key, ref in (("schema_ref", schema), ("taxonomy_ref", taxonomy)):
        have = s.get(key)
        if ref and not have:
            updates[key] = ref
        elif ref and have and have.get("id") != ref["id"]:
            raise DocIntelError("conflict", f"The evaluation set '{EVAL_SET}' belongs to another {key.split('_')[0]} ({have.get('id')}), so this document was not added to it")
    if updates:
        store.update_eval_set(s["id"], **updates)
    store.upsert_eval_example(s["id"], scope.document_id, a.resolved_fields, a.resolved_labels if a.labels_confirmed else [], notes=notes, merge=True)
    return s["id"]


async def _learn(scope: _Scope, actor: str, proposed: dict[str, Any], a: _Applied, notes: str) -> tuple[dict[str, Any], list[str]]:
    """Feedback, training examples and the evaluation example. Each part is attempted on its own; a part that fails is reported in the warnings, never raised."""
    out: dict[str, Any] = {"feedback_rows": 0, "training_added": 0, "eval_set_id": None}
    warnings: list[str] = []
    steps: list[tuple[str, Any]] = [("feedback_rows", lambda: to_thread(_write_feedback, scope, proposed, a))]
    if scope.taxonomy and a.labels_confirmed and a.resolved_labels:
        labels = a.labels if a.labels is not None else (a.resolved_labels if scope.taxonomy.multi_label else a.resolved_labels[:1])
        steps.append(("training_added", lambda: _add_example(scope, actor, labels)))
    steps.append(("eval_set_id", lambda: to_thread(_write_eval, scope, actor, a, notes)))
    for key, step in steps:
        try:
            out[key] = await step()
        except DocIntelError as e:
            warnings.append(e.message)
        except Exception as e:  # noqa: BLE001 - the decision itself is already saved; learning from it must not undo it
            log.warning("docintel review: %s could not be written", key, exc_info=True)
            warnings.append(f"{key.replace('_', ' ')} could not be saved ({type(e).__name__})")
    return out, warnings


def _resolved(status: str, a: _Applied) -> dict[str, Any]:
    return {"status": status, "fields": a.resolved_fields, "labels": a.resolved_labels, "corrected_fields": a.changed, "corrected_labels": a.labels is not None}


# ====================================================================== the lifecycle of an item

def _stale(current: int) -> DocIntelError:
    return DocIntelError("version_conflict", "This item was changed by someone else. Reload it and try again.", details={"current_version": current})


def _check_state(item: dict[str, Any], body: ReviewActionIn) -> None:
    if item["version"] != body.expected_version:
        raise _stale(item["version"])
    status = item["status"]
    if body.action == "reopen":
        if status == "open":
            raise DocIntelError("conflict", "This item is already open")
    elif body.action != "comment" and status in RESOLVED_STATUSES:
        raise DocIntelError("conflict", f"This item is already {status}. Reopen it to change it")


def _commit(item: dict[str, Any], expected_version: int, cols: dict[str, Any]) -> ReviewItem:
    try:
        return ReviewItem(**store.update_review_item(item["id"], expected_version, **cols))
    except store.NotFound as e:
        raise DocIntelError("not_found", f"Review item {item['id']} does not exist") from e
    except store.Conflict as e:
        if getattr(e, "stale", False):
            row = store.get_review_item(item["id"])
            raise _stale(row["version"] if row else expected_version) from None
        raise DocIntelError("conflict", str(e)) from e


def _escalation(item: dict[str, Any], body: ReviewActionIn) -> dict[str, Any]:
    queue = store.get_queue(item["queue_id"])
    target = body.queue_id or (None if body.assignee else (queue or {}).get("escalation_queue"))
    if not target and not body.assignee:
        raise DocIntelError("invalid_input", "This queue has no escalation queue. Name a queue or a person to escalate to")
    cols: dict[str, Any] = {"status": "escalated"}
    if target and target != item["queue_id"]:
        dest = store.get_queue(target)
        if not dest or dest["project_id"] != item["project_id"]:
            raise DocIntelError("not_found", f"The queue '{target}' does not exist in this project")
        cols["queue_id"] = target
        cols["assignee"] = resolve_user(body.assignee) if body.assignee else store.next_assignee(target)
        if dest["sla_hours"]:
            cols["due_at"] = (datetime.now(timezone.utc) + timedelta(hours=dest["sla_hours"])).isoformat(timespec="milliseconds")
    else:
        cols["assignee"] = resolve_user(body.assignee) if body.assignee else None
    return cols


def _prepare(item: dict[str, Any], body: ReviewActionIn, actor: str) -> tuple[dict[str, Any], _Scope | None, _Applied | None, dict[str, Any]]:
    """Validates the action against the item and the run, and returns the columns to save, what to learn from it, and the payload of the action record."""
    action, now = body.action, now_iso()
    payload: dict[str, Any] = {"from_status": item["status"]}
    if body.comment:
        payload["comment"] = body.comment
    proposed = item["proposed"] or {}
    if action in ("accept", "correct_value", "correct_label"):
        run = store.get_run(item["run_id"]) if item["run_id"] else None
        scope = _scope(item["project_id"], item["document_id"], run)
        if action == "accept":
            a = _apply(scope, proposed, corrections=None, labels=None, accepted=True)
            status = "accepted"
        else:
            corrections = dict(body.corrections or {})
            if body.field is not None:
                corrections[body.field] = body.value
            if action == "correct_value" and not corrections and body.labels is None:
                raise DocIntelError("invalid_input", "Give the field and its corrected value, or a map of corrections")
            if action == "correct_label" and not body.labels:
                raise DocIntelError("invalid_input", "Give the right label")
            a = _apply(scope, proposed, corrections=corrections or None, labels=body.labels, accepted=False)
            status = "corrected"
        resolved = _resolved(status, a)
        payload.update(corrections=a.values, labels=a.labels)
        return {"status": status, "resolved": resolved, "resolved_at": now, "resolved_by": actor}, scope, a, payload
    if action == "reject":
        return {"status": "rejected", "resolved": {"status": "rejected", "fields": {}, "labels": [], "corrected_fields": [], "corrected_labels": False},
                "resolved_at": now, "resolved_by": actor}, None, None, payload
    if action == "escalate":
        cols = _escalation(item, body)
        payload.update(from_queue=item["queue_id"], to_queue=cols.get("queue_id", item["queue_id"]), assignee=cols.get("assignee"))
        return cols, None, None, payload
    if action == "assign":
        if not body.assignee:
            raise DocIntelError("invalid_input", "Name the person to assign the item to")
        who = resolve_user(body.assignee)
        payload["assignee"] = who
        return {"status": "in_review", "assignee": who}, None, None, payload
    if action == "reopen":
        return {"status": "open", "resolved": None, "resolved_at": None, "resolved_by": None}, None, None, payload
    if not body.comment.strip():
        raise DocIntelError("invalid_input", "Write the comment")
    return {}, None, None, payload


async def act(item_id: str, body: ReviewActionIn, actor: str) -> ReviewItem:
    """Applies one reviewer action (see the module docstring). Returns the item as saved. Raises `not_found`, `version_conflict`, `conflict` (the item's state does not allow
    the action) or `invalid_input` (a value the schema or the taxonomy does not accept)."""
    item = await to_thread(store.get_review_item, item_id)
    if not item:
        raise DocIntelError("not_found", f"Review item {item_id} does not exist")
    _check_state(item, body)
    cols, scope, applied, payload = await to_thread(_prepare, item, body, actor)
    saved = await to_thread(_commit, item, body.expected_version, cols)
    warnings: list[str] = []
    if scope is not None and applied is not None:
        learned, warnings = await _learn(scope, actor, item["proposed"] or {}, applied, body.comment)
        payload.update(learned)
    payload.update(to_status=saved.status, version=saved.version, **({"warnings": warnings} if warnings else {}))
    await to_thread(store.add_review_action, item_id, actor, body.action, payload)
    observability.review_event(body.action)
    return saved


# ====================================================================== corrections without an item

_RUN_KINDS = ("process", "extract", "classify")


def _find_run(project_id: str, document_id: str, run_id: str | None) -> dict[str, Any] | None:
    """The run to correct: `run_id` when given (it must exist), else the document's latest run with results, or None when it never had one."""
    if run_id:
        run = store.get_run(run_id)
        if not run or run["document_id"] != document_id or run["project_id"] != project_id:
            raise DocIntelError("not_found", f"Run {run_id} does not exist for this document")
        return run
    rows, _ = store.list_runs(project_id, document_id=document_id, limit=30, light=False)
    for r in rows:
        if r["kind"] in _RUN_KINDS and r["status"] in ("succeeded", "needs_review") and (r.get("extraction") or r.get("classification")):
            return r
    return None


def _patch_run(run: dict[str, Any], scope: _Scope, a: _Applied, actor: str) -> None:
    """Writes the corrections onto the stored run, so a reload shows them. The original of every corrected field stays in its `provenance`."""
    now = now_iso()
    cols: dict[str, Any] = {}
    ext = run.get("extraction")
    if ext and a.values:
        required = {f.name for f in scope.schema.fields if f.required} if scope.schema else set()
        missing = [m for m in ext.get("missing_required") or [] if m not in a.values or a.values[m] is None]
        for name, value in a.values.items():
            fr = ext.setdefault("fields", {}).setdefault(name, {"name": name, "type": "string"})
            prov = dict(fr.get("provenance") or {})
            prov.setdefault("original", {k: fr.get(k) for k in ("value", "normalized_value", "confidence", "status")})
            prov.update(corrected_by=actor, corrected_at=now)
            fr["provenance"] = prov
            if value is None:
                fr.update(value=None, normalized_value=None, status="missing", confidence=0.0)
                ext.setdefault("values", {}).pop(name, None)
                if name in required and name not in missing:
                    missing.append(name)
            else:
                raw = a.raw.get(name)
                fr.update(value=raw if isinstance(raw, str) else value, normalized_value=value, status="found", confidence=1.0)
                fr["citations"] = [*(fr.get("citations") or []), Citation(source="review").model_dump(mode="json")]
                ext.setdefault("values", {})[name] = value
        ext["missing_required"] = missing
        cols["extraction"] = ext
    cls = run.get("classification")
    if cls and a.labels is not None:
        cls["labels"] = [LabelScore(label=x, path=x.split("/"), confidence=1.0, level_confidences=[1.0] * len(x.split("/"))).model_dump(mode="json") for x in a.labels]
        cls["unknown"] = False
        cls["engine_details"] = {**(cls.get("engine_details") or {}), "corrected_by": actor, "corrected_at": now}
        cols["classification"] = cls
    if cols:
        store.update_run(run["id"], **cols)


async def record_corrections(project_id: str, document_id: str, actor: str, *, run_id: str | None, corrections: dict[str, Any] | None, labels: list[str] | None,
                             taxonomy_id: str | None, comment: str = "") -> dict[str, Any]:
    """Applies a person's corrections to a document without a review item: the same feedback, training examples and evaluation example as a queue decision, and the corrected
    values written onto the run (the latest `process`, `extract` or `classify` run with results unless `run_id` is given). A document that never had a run can still be labelled
    (`labels` with `taxonomy_id`): the training example and the evaluation example are written and `run_id` is None; field corrections need a run. Returns
    `{"run_id", "fields": [corrected names], "labels": [...], "feedback_rows", "training_added", "eval_set_id", "warnings"}`."""
    if not corrections and not labels:
        raise DocIntelError("invalid_input", "Give at least one corrected field or label")
    from app.docintel.decide import facts as facts_mod

    run = await to_thread(_find_run, project_id, document_id, run_id)
    if run is None and (corrections or not taxonomy_id):
        raise DocIntelError("not_found", "This document has no extraction or classification result to correct yet. Process it in a project first"
                            + ("" if corrections else ", or name the taxonomy to label it for training"))
    scope = await to_thread(_scope, project_id, document_id, run, taxonomy_id)
    if run is None and scope.taxonomy is None:
        raise DocIntelError("not_found", f"The taxonomy '{taxonomy_id}' does not exist")
    proposed = proposed_from_facts(await to_thread(facts_mod.from_run, run)) if run else {}
    applied = await to_thread(_apply, scope, proposed, corrections=corrections or None, labels=labels, accepted=False)
    learned, warnings = await _learn(scope, actor, proposed, applied, comment)
    if run is not None:
        await to_thread(_patch_run, run, scope, applied, actor)
    observability.review_event("correct_value" if corrections else "correct_label")
    return {"run_id": run["id"] if run else None, "fields": list(applied.values), "labels": applied.labels or [], **learned, "warnings": warnings}
