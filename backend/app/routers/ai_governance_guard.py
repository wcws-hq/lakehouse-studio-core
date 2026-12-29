# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""AI governance activity, test prompt, review queue and guard status: /api/ai-governance/activity, /test-prompt, /review, /guard/status.

Reading activity needs `ai.activity.read` or `ai.governance.manage`; the test prompt, the review queue and the guard status need `ai.governance.manage`.
The permission checks are dependencies, so they answer before the body of a request is read. Activity endpoints return metadata only: who, when, which
model and policy, counts, tokens and reason codes, never prompt text. A decision's sealed content (policies with audit level `full_sealed`) is returned
only to its owner or under a legal access grant (`content_locked` otherwise). Templates and assignments are in `ai_governance.py`."""
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, ValidationError, model_validator

from app.ai.governance import decisions, dlp, effective, guard, model, review, templates
from app.ai.governance.scope import AiScope
from app.ops import quotas
from app.pagination_routes import bounded, paged
from app.routers.settings import audit, require

router = APIRouter(prefix="/api/ai-governance", tags=["ai-governance"])

manage = require("ai.governance.manage")
read = require("ai.governance.manage", "ai.activity.read")
MAX_TEXTS = 20
MAX_TEXT_CHARS = 200_000
MAX_NAME = 120
DAYS_DEFAULT = 7
SERIES_AI_KINDS = ("ai_tokens_per_day", "ai_spend_per_day")
DRAFT_ID = "draft"


def _quota_block() -> dict[str, Any]:
    """The workspace's AI limits for today next to the activity numbers: {kind: {used, limit, utilisation}} and when they reset."""
    cfg = quotas.config()
    out: dict[str, Any] = {"day": quotas.today(), "resets_at": quotas.resets_at()}
    for kind in SERIES_AI_KINDS:
        used = quotas.usage_of(kind, quotas.WORKSPACE, "") or 0.0
        limit = cfg["workspace"].get(kind)
        out[kind] = {"used": round(used, 4), "limit": limit, "utilisation": None if not limit else round(used / limit, 4)}
    return out


# ---------------------------------------------------------------------- activity

@router.get("/activity/summary", dependencies=[Depends(read)])
def activity_summary(days: int = Query(DAYS_DEFAULT, ge=1, le=decisions.MAX_DAYS)) -> dict[str, Any]:
    out = decisions.summary(days)
    out["quota"] = _quota_block()
    out["guard"] = decisions.status()
    return out


@router.get("/activity/series", dependencies=[Depends(read)], **bounded("one point per hour or day: days is at most 366 and hourly buckets at most 31 days (enforced here), so at most 745 points"))
def activity_series(days: int = Query(DAYS_DEFAULT, ge=1, le=decisions.MAX_DAYS), bucket: Literal["hour", "day"] = "day") -> dict[str, Any]:
    if bucket == "hour" and days > 31:
        raise HTTPException(status_code=422, detail="Hourly buckets cover at most 31 days. Use daily buckets for longer periods.")
    return {"bucket": bucket, "points": decisions.series(days, bucket)}


@router.get("/activity", dependencies=[Depends(read)], **paged("items", mode="cursor", default=decisions.PAGE_DEFAULT, maximum=decisions.PAGE_MAX))
def activity_list(decision: Literal["allowed", "warned", "redacted", "blocked", "refused_model", "leak_flagged"] | None = None,
                  model: Annotated[str | None, Query(max_length=MAX_NAME)] = None, template: Annotated[str | None, Query(max_length=MAX_NAME)] = None,
                  user: Annotated[str | None, Query(max_length=MAX_NAME)] = None, source: Annotated[str | None, Query(max_length=MAX_NAME)] = None,
                  purpose: Annotated[str | None, Query(max_length=MAX_NAME)] = None, since: Annotated[str | None, Query(max_length=40)] = None,
                  until: Annotated[str | None, Query(max_length=40)] = None, limit: int = Query(decisions.PAGE_DEFAULT, ge=1, le=decisions.PAGE_MAX),
                  cursor: Annotated[str | None, Query(max_length=120)] = None) -> dict[str, Any]:
    return decisions.listing(decision=decision, model=model, template=template, user=user, source=source, purpose=purpose, since=since, until=until,
                             limit=limit, cursor=cursor)


@router.get("/activity/{decision_id}", dependencies=[Depends(read)])
def activity_get(decision_id: str) -> dict[str, Any]:
    found = decisions.get(decision_id)
    if found is None:
        raise HTTPException(status_code=404, detail="That AI call is not in the activity log.")
    return found


# ---------------------------------------------------------------------- test a prompt

class Message(BaseModel):
    role: Literal["system", "user", "assistant", "tool"] = "user"
    content: Annotated[str, Field(max_length=MAX_TEXT_CHARS)]


class TestPromptIn(BaseModel):
    """Either `texts` or `messages`. `body` is a policy document (the unsaved draft in the editor) and wins over `template_id`; with neither, the policy
    that applies to the given `space`, `agent` or `endpoint` (the workspace policy when none is given) is used."""
    texts: Annotated[list[Annotated[str, Field(max_length=MAX_TEXT_CHARS)]], Field(max_length=MAX_TEXTS)] | None = None
    messages: Annotated[list[Message], Field(max_length=MAX_TEXTS)] | None = None
    model: Annotated[str | None, Field(max_length=MAX_NAME)] = None
    purpose: Annotated[str | None, Field(max_length=MAX_NAME)] = None
    space: Annotated[str | None, Field(max_length=MAX_NAME)] = None
    agent: Annotated[str | None, Field(max_length=MAX_NAME)] = None
    endpoint: Annotated[str | None, Field(max_length=MAX_NAME)] = None
    template_id: Annotated[str | None, Field(max_length=MAX_NAME)] = None
    body: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _one_prompt(self) -> "TestPromptIn":
        if (self.texts is None) == (self.messages is None):
            raise ValueError("Send either texts or messages.")
        return self


def _policy_for(b: TestPromptIn) -> effective.Effective:
    if b.body is not None:
        try:
            parsed = model.parse(b.body)
        except ValidationError as e:
            raise HTTPException(status_code=422, detail=[{"loc": ["body", *map(str, err["loc"])], "msg": err["msg"], "type": err["type"]} for err in e.errors()]) from e
        problems = dlp.validate_custom(parsed.dlp.custom)
        if problems:
            raise HTTPException(status_code=422, detail=[{"loc": ["body", "dlp", "custom"], "msg": m, "type": "value_error"} for m in problems])
        return effective.Effective(parsed, DRAFT_ID, "Draft", 0, "draft")
    if b.template_id:
        try:
            current = templates.get_template(b.template_id)["current"]
        except templates.TemplateError as e:
            raise HTTPException(status_code=e.status, detail=e.detail) from e
        return effective.Effective(model.parse(current["body"]), b.template_id, templates.get_template(b.template_id)["name"], current["version"], "template")
    return effective.resolve(AiScope(space=b.space, agent=b.agent, endpoint=b.endpoint))


@router.post("/test-prompt")
def test_prompt(b: TestPromptIn, p: dict[str, Any] = Depends(manage)) -> dict[str, Any]:
    """Dry run: what the guard would do with this prompt under the policy. No model is called and nothing is stored."""
    policy = _policy_for(b)
    texts = b.texts if b.texts is not None else [m.content for m in b.messages or []]
    try:
        return guard.preflight_text(texts, policy=policy, model=b.model, purpose=b.purpose)
    except dlp.DlpError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e


# ---------------------------------------------------------------------- review queue

class DecideIn(BaseModel):
    status: Literal["approved", "rejected", "escalated"]
    comment: Annotated[str, Field(max_length=review.COMMENT_MAX)] = ""


@router.get("/review", dependencies=[Depends(manage)], **paged("items", mode="cursor", default=review.PAGE_DEFAULT, maximum=review.PAGE_MAX))
def review_list(status: Literal["open", "approved", "rejected", "escalated"] | None = None, limit: int = Query(review.PAGE_DEFAULT, ge=1, le=review.PAGE_MAX),
                cursor: Annotated[str | None, Query(max_length=120)] = None) -> dict[str, Any]:
    return review.listing(status=status, limit=limit, cursor=cursor)


@router.post("/review/{item_id}/decide")
def review_decide(item_id: str, b: DecideIn, p: dict[str, Any] = Depends(manage)) -> dict[str, Any]:
    """Deciding an item the same way twice changes nothing. Approving a blocked item lets the same person send the same prompt once within 30 minutes."""
    try:
        out = review.decide(item_id, b.status, b.comment, p["username"])
    except review.ReviewError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    if out["changed"]:
        audit(p, "ai.review.decide", "ai_review", item_id, out["template"], {"status": b.status, "decision": out["decision"], "exception_granted": out["exception_granted"]})
    return out


# ---------------------------------------------------------------------- guard status

@router.get("/guard/status", dependencies=[Depends(manage)])
def guard_status() -> dict[str, Any]:
    return {**decisions.status(), "analyzer": dlp.analyzer_status()}
