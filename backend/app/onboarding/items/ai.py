# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Preset items of the AI area: the workspace AI governance template, whether Document Intelligence may use external models, encryption of AI content and the
Document Intelligence retention and encryption settings. Settings go through `stores.settings.update_settings`, exactly as `PUT /api/settings/workspace` does;
the template goes through `templates.set_assignment`, exactly as `PUT /api/ai-governance/assignments` does.

Not applied here: the bundle key `ai_retention_days`. Retention of AI content is a field of each governance template (`retention.chat_days`, `run_days`,
`trace_days`) and there is no workspace level setting independent of the template, so it stays a suggestion."""
from __future__ import annotations

from typing import Any, Callable

from app.ai.governance import templates
from app.onboarding.model import Ctx, PresetItem, StepError
from app.stores import settings as settings_store

# Bundle word -> built-in template id, and back. A custom template that is assigned shows under its own name.
_ID_OF = {"Open": templates.OPEN_ID, "Internal": templates.INTERNAL_ID, "Confidential": templates.CONFIDENTIAL_ID, "Regulated": templates.REGULATED_ID}
_WORD_OF = {v: k for k, v in _ID_OF.items()}


def _workspace_row() -> tuple[dict[str, Any] | None, dict[str, Any]]:
    found, default = templates.resolve_rows([("workspace", templates.WORKSPACE_SCOPE_ID)])
    return found[0], default


def _word(row: dict[str, Any]) -> str:
    return _WORD_OF.get(row["template_id"], row["template_name"])


def _template_current() -> str:
    explicit, default = _workspace_row()
    return _word(explicit or default)


def _template_recommend(bundle: dict[str, Any]) -> str | None:
    value = bundle.get("ai_template")
    return value if value in _ID_OF else None


def _template_apply(ctx: Ctx, value: Any) -> dict[str, Any] | None:
    ctx.require("ai.governance.manage")
    if value not in _ID_OF:
        raise StepError(422, "ai_template must be one of Open, Internal, Confidential or Regulated.")
    explicit, default = _workspace_row()
    previous = None if explicit is None else {"template_id": explicit["template_id"], "pinned_version": explicit["pinned_version"]}
    if _word(explicit or default) == value:
        return previous  # already in force: nothing to change, and undo restores the same state
    try:
        templates.set_assignment(scope_kind="workspace", scope_id=templates.WORKSPACE_SCOPE_ID, template_id=_ID_OF[value], pinned_version=None, actor=ctx.username)
    except templates.TemplateError as e:
        raise StepError(e.status, str(e)) from e
    return previous


def _template_undo(ctx: Ctx, token: Any) -> None:
    ctx.require("ai.governance.manage")
    try:
        if token is None:
            templates.delete_assignment("workspace", templates.WORKSPACE_SCOPE_ID)
        else:
            templates.set_assignment(scope_kind="workspace", scope_id=templates.WORKSPACE_SCOPE_ID, template_id=token["template_id"],
                                     pinned_version=token["pinned_version"], actor=ctx.username)
    except templates.TemplateError as e:
        raise StepError(e.status, str(e)) from e


_TEMPLATE_TEXT = {"Open": "Open (sandbox)", "Internal": "Internal (default)", "Confidential": "Confidential", "Regulated": "Regulated (no external AI)"}


def _setting_item(id: str, label: str, why: str, key: str, permission: str, recommend: Callable[[dict[str, Any]], Any], coerce: Callable[[Any], Any],
                  show: Callable[[Any], str], after: Callable[[], None] | None = None) -> PresetItem:
    """An item that is one workspace setting. The token is the value it replaced."""

    def current() -> Any:
        return settings_store.get_settings()[key]

    def apply(ctx: Ctx, value: Any) -> Any:
        ctx.require(permission)
        try:
            new = coerce(value)
            before = current()
            if before != new:
                settings_store.update_settings({key: new})
        except settings_store.StoreError as e:
            raise StepError(e.status, str(e)) from e
        if after:
            after()
        return before

    def undo(ctx: Ctx, token: Any) -> None:
        ctx.require(permission)
        try:
            settings_store.update_settings({key: token})
        except settings_store.StoreError as e:
            raise StepError(e.status, str(e)) from e
        if after:
            after()

    return PresetItem(id, "ai", label, why, (permission,), current, recommend, apply, undo, show)


def _forget_protection() -> None:
    from app import aiprotect
    aiprotect.forget_settings()


def _bool(value: Any) -> bool:
    if not isinstance(value, bool):
        raise StepError(422, "The value must be true or false.")
    return value


def _days(value: Any) -> int:
    # The setting takes 0 (keep until deleted) to 36500 days; the bundle value is clamped into that range.
    if isinstance(value, bool) or not isinstance(value, int):
        raise StepError(422, "The value must be a whole number of days.")
    return max(0, min(36500, value))


def _external_recommend(bundle: dict[str, Any]) -> bool | None:
    if bundle.get("ai_allow_external_models") is not None:
        return bool(bundle["ai_allow_external_models"])
    value = (bundle.get("docintel") or {}).get("allow_external_models")
    return None if value is None else bool(value)


def _sub(group: str, key: str, convert: Callable[[Any], Any]) -> Callable[[dict[str, Any]], Any]:
    def recommend(bundle: dict[str, Any]) -> Any:
        value = (bundle.get(group) or {}).get(key)
        return None if value is None else convert(value)
    return recommend


_on_off = lambda v: "On" if v else "Off"  # noqa: E731

ITEMS: tuple[PresetItem, ...] = (
    PresetItem(
        "ai.template", "ai", "AI governance template",
        "The template decides which models may be used, what is scanned in prompts, how much data goes into a prompt and how long AI content is kept.",
        ("ai.governance.manage",), _template_current, _template_recommend, _template_apply, _template_undo,
        show=lambda v: _TEMPLATE_TEXT.get(v, str(v))),
    _setting_item("ai.external_models", "Document Intelligence may use external models",
                  "When off, document text is only sent to models that run on this machine.", "docintel.allow_external_models", "admin.manage",
                  _external_recommend, _bool, _on_off),
    _setting_item("ai.protection", "Encrypt AI content", "New chats, agent runs and traces are encrypted at rest with this workspace's key.",
                  "ai_protection.enabled", "ai.governance.manage", _sub("ai_protection", "enabled", bool), _bool, _on_off, _forget_protection),
    _setting_item("ai.seal_query_history", "Encrypt AI query history", "Statements written by Vyx and other AI sources are encrypted in the query history.",
                  "ai_protection.seal_query_history", "ai.governance.manage", _sub("ai_protection", "seal_query_history", bool), _bool, _on_off, _forget_protection),
    _setting_item("ai.docintel_retention", "Document Intelligence retention",
                  "Stored documents and their parsed text are purged after this many days. 0 keeps them until deleted.", "docintel.retention_days", "admin.manage",
                  _sub("docintel", "retention_days", _days), _days, lambda v: "Keep until deleted" if not v else f"{v} days"),
    _setting_item("ai.docintel_encrypt", "Encrypt stored documents", "Original files and parsed text of Document Intelligence are encrypted at rest.",
                  "docintel.encrypt_at_rest", "admin.manage", _sub("docintel", "encrypt_at_rest", bool), _bool, _on_off),
)
