# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The built-in action handlers. A handler carries out one action type for real; the decision engine calls it with the action, the facts and the parameters after their
`{{placeholders}}` were filled (`rendered`, which also holds `_decision` with the outcome and the reason this action was planned).

Handlers run as the caller, so every permission check is the caller's own: reviews need a project and a queue of that project, `trigger_job` follows the rule of the jobs
API, `write_table` needs `catalog.write` and goes through the governed Delta writer. They return a small JSON-able dict (a `review_item_id` is collected by the engine)
and raise `DocIntelError` when they cannot do their work; the engine records that on the action and carries on with the others.
"""
import re
from typing import Any

from app import notify
from app.auth import rbac
from app.docintel import review
from app.docintel.decide import facts as facts_mod
from app.docintel.decide.policy import ROUTE_TARGETS
from app.docintel.errors import DocIntelError
from app.docintel.interfaces import RunContext, to_thread
from app.docintel.models import Action, Facts, ProjectSettings, ReviewItem
from app.stores import docintel as store
from app.stores import settings as settings_store

DECISION_EVENT = "docintel.decision"
SECRET_FIELD = re.compile(r"(?i)(password|passwd|secret|token|api[_-]?key|private[_-]?key|credential)")
MAX_TAGS = 50
MAX_PUBLIC_TEXT = 500


# ====================================================================== helpers

def _actor(ctx: RunContext) -> str:
    return ctx.principal.get("username") or "unknown"


def _project(ctx: RunContext) -> dict[str, Any]:
    if not ctx.project_id:
        raise DocIntelError("invalid_input", "This action needs a project. Run the decision inside a project, or give project_id")
    row = store.get_project(ctx.project_id)
    if not row:
        raise DocIntelError("not_found", f"Project {ctx.project_id} does not exist")
    return row


def _queue(queue_id: str, project: dict[str, Any]) -> dict[str, Any]:
    q = store.get_queue(queue_id)
    if not q or q["project_id"] != project["id"]:
        raise DocIntelError("not_found", f"The review queue '{queue_id}' does not exist in this project")
    return q


def _default_queue(project: dict[str, Any]) -> str:
    queue = ProjectSettings.model_validate(project["settings"]).default_queue
    if not queue:
        raise DocIntelError("invalid_input", "No review queue was named and the project has no default queue. Name a queue in the action or set the project's default queue")
    return queue


def _whole(value: Any, name: str, low: int, high: int) -> int:
    n: int | None = None
    if isinstance(value, int) and not isinstance(value, bool):
        n = value
    elif isinstance(value, float) and value.is_integer():
        n = int(value)
    elif isinstance(value, str) and re.fullmatch(r"\s*\d{1,12}\s*", value):
        n = int(value)
    if n is None or not low <= n <= high:
        raise DocIntelError("invalid_input", f"'{name}' must be a whole number from {low} to {high}")
    return n


def _priority(value: Any) -> str | None:
    if value in (None, ""):
        return None
    if value not in review.PRIORITIES:
        raise DocIntelError("invalid_input", f"'priority' must be one of: {', '.join(review.PRIORITIES)}")
    return value


def _reason(rendered: dict[str, Any]) -> str:
    text = rendered.get("reason")
    return str(text).strip() if text not in (None, "") else str((rendered.get("_decision") or {}).get("reason") or "")


def _public_fields(facts: Facts) -> dict[str, Any]:
    """Field values that are safe to hand to other systems: no fields named like secrets, no long text (it may be the document's own words), tables as row counts."""
    out: dict[str, Any] = {}
    for name, value in facts.fields.items():
        if SECRET_FIELD.search(name):
            continue
        if isinstance(value, list):
            out[name] = {"rows": len(value)} if value and isinstance(value[0], dict) else [v for v in value if isinstance(v, (str, int, float, bool)) and len(str(v)) <= MAX_PUBLIC_TEXT][:50]
        elif isinstance(value, str):
            if len(value) <= MAX_PUBLIC_TEXT:
                out[name] = value
        elif isinstance(value, dict):
            if all(isinstance(v, (str, int, float, bool, type(None))) and len(str(v)) <= MAX_PUBLIC_TEXT for v in value.values()):
                out[name] = value
        else:
            out[name] = value
    return out


def event_payload(facts: Facts, rendered: dict[str, Any], ctx: RunContext) -> dict[str, Any]:
    """What outbound systems learn about a decision: ids, the outcome and why, the class and the non-secret field values. Never the document's text."""
    decision = rendered.get("_decision") or {}
    return {"project_id": ctx.project_id, "document_id": facts.document_id, "run_id": ctx.run_id, "filename": facts.filename, "outcome": decision.get("outcome"),
            "rule_id": decision.get("rule_id"), "rules_fired": decision.get("fired") or [], "reason": decision.get("reason") or "", "label": facts.label,
            "label_confidence": facts.label_confidence, "confidence": facts.confidence, "needs_review": facts.needs_review, "missing": facts.missing,
            "fields": _public_fields(facts), "actor": _actor(ctx)}


def _emit_event(event: str, payload: dict[str, Any]) -> int:
    from app.ops import webhooks
    return webhooks.enqueue_event(event, payload)


def _open_item(ctx: RunContext, facts: Facts, project: dict[str, Any], queue_id: str, rendered: dict[str, Any], *, assignee: str | None = None, unassigned: bool = False,
               extra: dict[str, Any] | None = None) -> tuple[Any, bool]:
    """One open item per run and queue: asking twice (a retried run, two rules) returns the first."""
    _queue(queue_id, project)
    existing = store.open_item_for_run(ctx.run_id, queue_id) if ctx.run_id else None
    if existing:
        return ReviewItem(**existing), True
    proposed = {**review.proposed_from_facts(facts), **(extra or {})}
    sla = rendered.get("sla_hours")
    item = review.create_item(project["id"], queue_id, document_id=facts.document_id, run_id=ctx.run_id, reason=_reason(rendered), proposed=proposed,
                              priority=_priority(rendered.get("priority")), sla_hours=_whole(sla, "sla_hours", 1, 24 * 90) if sla not in (None, "") else None,
                              user=_actor(ctx), assignee=assignee, unassigned=unassigned)
    return item, False


def _item_result(item: Any, reused: bool) -> dict[str, Any]:
    return {"review_item_id": item.id, "queue_id": item.queue_id, "priority": item.priority, "assignee": item.assignee, "due_at": item.due_at, "reused": reused}


def _active_usernames() -> list[str]:
    return [u["username"] for u in settings_store.list_principals("user") if u["active"]]


def _pick_member(team: str, queue_id: str) -> str:
    """The member of the team with the fewest open items in the queue, so work spreads evenly (ties go alphabetically)."""
    group = next((g for g in settings_store.list_groups() if g["name"].lower() == team.lower()), None)
    if not group:
        raise DocIntelError("not_found", f"There is no team named '{team}'")
    active = set(_active_usernames())
    members = sorted(m["username"] for m in group["members"] if m["kind"] == "user" and m["username"] in active)
    if not members:
        raise DocIntelError("not_found", f"The team '{team}' has no active members")
    return min(members, key=lambda u: (store.list_review_items(queue_id=queue_id, assignee=u, open_only=True, limit=1)[1], u))


# ====================================================================== handlers

class RouteHandler:
    type = "route"

    async def execute(self, action: Action, facts: Facts, rendered: dict[str, Any], ctx: RunContext) -> dict[str, Any]:
        to, target = rendered.get("to"), str(rendered.get("target") or "").strip()
        if to not in ROUTE_TARGETS:
            raise DocIntelError("invalid_input", f"'to' must be one of: {', '.join(ROUTE_TARGETS)}")
        if not target:
            raise DocIntelError("invalid_input", "route needs a target")
        project = _project(ctx)
        if to == "queue":
            item, reused = await to_thread(_open_item, ctx, facts, project, target, rendered)
            return {"to": to, "target": target, **_item_result(item, reused)}
        # A team, a person or an agent is reached through a review item in the project's default queue.
        queue_id = _default_queue(project)
        assignee: str | None = None
        if to == "user":
            assignee = await to_thread(review.resolve_user, target)
        elif to == "team":
            assignee = await to_thread(_pick_member, target, queue_id)
        item, reused = await to_thread(_open_item, ctx, facts, project, queue_id, rendered, assignee=assignee, unassigned=to == "agent", extra={"routed_to": {"kind": to, "target": target}})
        out = {"to": to, "target": target, **_item_result(item, reused)}
        if to == "agent" and not reused:
            out["deliveries"] = await to_thread(_emit_event, DECISION_EVENT, {**event_payload(facts, rendered, ctx), "routed_to": {"kind": "agent", "target": target},
                                                                                "review_item_id": item.id})
        return out


class AutoApproveHandler:
    type = "auto_approve"

    async def execute(self, action: Action, facts: Facts, rendered: dict[str, Any], ctx: RunContext) -> dict[str, Any]:
        return {"approved": True}


class FlagReviewHandler:
    type = "flag_review"

    async def execute(self, action: Action, facts: Facts, rendered: dict[str, Any], ctx: RunContext) -> dict[str, Any]:
        project = _project(ctx)
        queue_id = str(rendered.get("queue") or "").strip() or _default_queue(project)
        item, reused = await to_thread(_open_item, ctx, facts, project, queue_id, rendered)
        return _item_result(item, reused)


class RejectHandler:
    type = "reject"

    async def execute(self, action: Action, facts: Facts, rendered: dict[str, Any], ctx: RunContext) -> dict[str, Any]:
        reason = _reason(rendered) or "No reason given"
        payload = {**event_payload(facts, {**rendered, "_decision": {**(rendered.get("_decision") or {}), "outcome": "rejected", "reason": reason}}, ctx), "rejected": True}
        return {"rejected": True, "reason": reason, "deliveries": await to_thread(_emit_event, DECISION_EVENT, payload)}


def _start_job(principal: dict[str, Any], job_id: int, parameters: dict[str, str]) -> dict[str, Any]:
    from fastapi import HTTPException

    from app.routers import jobs as jobs_router
    from app.stores import jobs as jobs_store

    job = jobs_store.get_job(job_id)
    if not job:
        raise DocIntelError("not_found", f"Job {job_id} does not exist")
    try:
        jobs_router._require_code(principal, jobs_router._stored_types(job["tasks"]))  # the same rule as starting the job by hand
    except HTTPException as e:
        raise DocIntelError("forbidden", str(e.detail)) from e
    if not job["tasks"]:
        raise DocIntelError("invalid_input", f"Job {job_id} has no tasks to run")
    try:
        run_id = jobs_router.launch_run(job, "docintel", parameters or None, started_by=principal["username"], refuse_when_busy=True)
    except jobs_router.RunLimitReached:
        raise DocIntelError("conflict", f"Job {job_id} is already running at its limit of concurrent runs", retryable=True) from None
    except ValueError as e:
        raise DocIntelError("invalid_input", str(e)) from e
    return {"job_id": job_id, "job_run_id": run_id}


class TriggerJobHandler:
    type = "trigger_job"

    async def execute(self, action: Action, facts: Facts, rendered: dict[str, Any], ctx: RunContext) -> dict[str, Any]:
        job_id = _whole(rendered.get("job_id"), "job_id", 1, 2**31)
        params = {str(k): facts_mod._text(v) for k, v in (rendered.get("parameters") or {}).items() if v is not None}
        return await to_thread(_start_job, ctx.principal, job_id, params)


class WebhookHandler:
    type = "webhook"

    async def execute(self, action: Action, facts: Facts, rendered: dict[str, Any], ctx: RunContext) -> dict[str, Any]:
        from app.notify.events import EVENTS

        event = str(rendered.get("event") or DECISION_EVENT)
        if event not in EVENTS:
            raise DocIntelError("invalid_input", f"'{event}' is not a known event")
        return {"event": event, "deliveries": await to_thread(_emit_event, event, event_payload(facts, rendered, ctx))}


def _append_row(principal: dict[str, Any], catalog: str, schema: str, table: str, row: dict[str, Any]) -> dict[str, Any]:
    import pyarrow as pa

    from app.engines import EngineError
    from app.governance import context as governance
    from app.governance import write_access
    from app.governance.rewrite import DataPolicyDenied
    from app.lake import delta

    if not principal.get("id") or not rbac.has_permission(principal["id"], "catalog.write"):
        raise DocIntelError("forbidden", "Your account lacks the 'catalog.write' permission needed to write to a table", details={"permission": "catalog.write"})
    fqn = f"{catalog}.{schema}.{table}"
    try:
        write_access.modify_table(catalog, schema, table, principal=principal)  # MODIFY on the table, held by the person the decision runs as
        with governance.as_principal(principal), delta.acting_as(principal["username"]):
            path = delta.table_row(catalog, schema, table, "write")["path"]  # existence, and the caller's privilege on a shared metastore
            batch = pa.RecordBatch.from_pylist([row])
            out = delta.write_reader(path, pa.RecordBatchReader.from_batches(batch.schema, [batch]), mode="append")
    except LookupError:
        raise DocIntelError("not_found", f"{fqn} is not a Delta table") from None
    except DataPolicyDenied as e:
        raise DocIntelError("forbidden", str(e)) from e
    except EngineError as e:
        raise DocIntelError("forbidden" if type(e).__name__ == "Denied" else "invalid_input", str(e)) from e
    return {"table": fqn, "version": out["version"], "rows": 1}


class WriteTableHandler:
    type = "write_table"

    async def execute(self, action: Action, facts: Facts, rendered: dict[str, Any], ctx: RunContext) -> dict[str, Any]:
        columns = rendered.get("columns")
        if not isinstance(columns, dict) or not columns:
            raise DocIntelError("invalid_input", "write_table needs a 'columns' map of column name to value")
        names = [str(rendered.get(k) or "").strip() for k in ("catalog", "schema", "table")]
        if not all(names):
            raise DocIntelError("invalid_input", "write_table needs 'catalog', 'schema' and 'table'")
        row = {str(c): (v if v is None or isinstance(v, (bool, int, float)) else str(v)) for c, v in columns.items()}
        return await to_thread(_append_row, ctx.principal, *names, row)


class NotifyHandler:
    type = "notify"

    async def execute(self, action: Action, facts: Facts, rendered: dict[str, Any], ctx: RunContext) -> dict[str, Any]:
        title = str(rendered.get("title") or "").strip()
        if not title:
            raise DocIntelError("invalid_input", "notify needs a title")
        kind = rendered.get("kind") or "info"
        users = [str(u).strip() for u in (rendered.get("users") or []) if str(u).strip()] or [_actor(ctx)]
        for user in users:
            notify.emit(DECISION_EVENT, {"title": title, "body": str(rendered.get("body") or ""), "kind": kind, "owner": user, "project_id": ctx.project_id,
                                         "document_id": facts.document_id, "run_id": ctx.run_id,
                                         "url": f"/docintel/{ctx.project_id}/documents/{facts.document_id}?run={ctx.run_id}" if ctx.project_id and ctx.run_id and facts.document_id else None})
        return {"notified": users}


def _add_tags(document_id: str, tags: list[str]) -> dict[str, Any]:
    row = store.get_document(document_id)
    if not row:
        raise DocIntelError("not_found", f"Document {document_id} does not exist")
    have = list(row.get("labels") or [])
    added = [t for t in dict.fromkeys(tags) if t not in have]
    if len(have) + len(added) > MAX_TAGS:
        raise DocIntelError("invalid_input", f"A document can have at most {MAX_TAGS} tags")
    if added:
        store.update_document(document_id, labels=[*have, *added])
    return {"tags": [*have, *added], "added": added}


class TagHandler:
    type = "tag"

    async def execute(self, action: Action, facts: Facts, rendered: dict[str, Any], ctx: RunContext) -> dict[str, Any]:
        if not facts.document_id:
            raise DocIntelError("invalid_input", "tag needs a document: the facts carry no document id")
        tags = [str(t).strip() for t in (rendered.get("tags") or []) if str(t).strip()]
        if not tags or any(len(t) > 64 for t in tags):
            raise DocIntelError("invalid_input", "'tags' must be one or more texts of up to 64 characters")
        return await to_thread(_add_tags, facts.document_id, tags)


HANDLERS = (RouteHandler, AutoApproveHandler, FlagReviewHandler, RejectHandler, TriggerJobHandler, WebhookHandler, WriteTableHandler, NotifyHandler, TagHandler)
