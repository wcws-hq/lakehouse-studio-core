# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A policy in plain words: `summarize` (what a policy does) and `diff_bodies` (what changed between two versions). The wording lives in the tables below
so the API, the template editor preview and the version history all read the same. Pure: no storage."""
from typing import Any

from app.ai.governance.model import PolicyBody, dump

CLASSIFICATION = {"open": "Open", "internal": "Internal", "confidential": "Confidential", "regulated": "Regulated"}
ENTITY = {
    "PERSON": "person names", "EMAIL_ADDRESS": "email addresses", "PHONE_NUMBER": "phone numbers", "CREDIT_CARD": "credit card numbers",
    "IBAN_CODE": "IBAN bank numbers", "US_SSN": "US Social Security numbers", "IP_ADDRESS": "IP addresses", "LOCATION": "locations",
    "DATE_TIME": "dates and times", "URL": "web addresses", "US_PASSPORT": "US passport numbers", "US_DRIVER_LICENSE": "US driver license numbers",
    "MEDICAL_LICENSE": "medical license numbers", "NRP": "nationalities and groups", "CRYPTO": "crypto wallet addresses", "UK_NHS": "UK NHS numbers"}

# Field path -> the name people know it by. The order is the order of a diff.
FIELDS: dict[str, str] = {
    "classification": "Classification",
    "models.mode": "Allowed models",
    "models.approved_providers": "Approved providers",
    "models.external_gate": "External model gate",
    "dlp.mode": "Prompt DLP mode",
    "dlp.apply_to": "Prompt DLP applies to",
    "dlp.presidio_entities": "Detected personal data types",
    "dlp.secrets": "Secret and API key detection",
    "dlp.credit_cards": "Credit card detection",
    "dlp.custom": "Custom patterns",
    "dlp.restore_placeholders": "Placeholder restore in answers",
    "dlp.scan_responses": "Answer scanning",
    "data.exclude_pii_columns": "Excluding pii columns from prompts",
    "data.exclude_masked_columns": "Excluding masked columns from prompts",
    "data.max_rows": "Rows of data sent to a model",
    "data.max_cells": "Cells of data sent to a model",
    "data.max_prompt_chars": "Prompt size limit",
    "sql_writes": "SQL that changes data",
    "tools.allowed_tools": "Allowed tools",
    "tools.allowed_mcp_servers": "Allowed MCP servers",
    "retention.chat_days": "Chat retention",
    "retention.run_days": "Run retention",
    "retention.trace_days": "Trace retention",
    "retention.legal_hold": "Legal hold",
    "audit_level": "Audit level",
    "review": "Review",
    "allow_export": "Export of AI content",
    "residency": "Residency note",
}
ENUMS: dict[str, dict[Any, str]] = {
    "classification": CLASSIFICATION,
    "models.mode": {"local_only": "Local only", "approved_providers": "Approved providers", "any": "Any model"},
    "models.external_gate": {"allow": "Allow", "clean_only": "Clean prompts only", "deny": "Deny"},
    "dlp.mode": {"off": "Off", "warn": "Warn", "redact": "Redact", "block": "Block"},
    "dlp.apply_to": {"all": "All models", "external": "External models only"},
    "sql_writes": {"never": "Never", "ask": "Ask first", "auto_read": "Read-only runs automatically"},
    "audit_level": {"metadata": "Metadata only", "full_sealed": "Full content, sealed", "none": "Nothing logged"},
    "review": {"off": "Off", "queue": "Review queue"},
    "allow_export": {True: "Allowed", False: "Not allowed"},
}
ZERO = {"data.max_rows": "no limit", "data.max_cells": "no limit", "data.max_prompt_chars": "no limit",
        "retention.chat_days": "kept for ever", "retention.run_days": "kept for ever", "retention.trace_days": "kept for ever"}
UNIT = {"data.max_rows": "rows", "data.max_cells": "cells", "data.max_prompt_chars": "characters",
        "retention.chat_days": "days", "retention.run_days": "days", "retention.trace_days": "days"}
ALL_WHEN_NONE = {"tools.allowed_tools": "all tools", "tools.allowed_mcp_servers": "all MCP servers"}
_MISSING = object()


def _days(n: int) -> str:
    return f"{n} day" if n == 1 else f"{n} days"


def _join(items: list[str]) -> str:
    return ", ".join(items)


# ---------------------------------------------------------------------- summary

def summarize(body: PolicyBody | dict[str, Any]) -> list[str]:
    """The policy as short plain sentences, one per control. `body` is a PolicyBody or a document that validates as one."""
    b = body if isinstance(body, PolicyBody) else PolicyBody.model_validate(body)
    out = [f"Classification: {CLASSIFICATION[b.classification]}."]

    if b.models.mode == "local_only":
        out.append("Only models that run on this host or network can answer.")
    elif b.models.mode == "approved_providers":
        out.append(f"Models on this host or network and these approved connections can answer: {_join(b.models.approved_providers)}."
                   if b.models.approved_providers else "Only models on this host or network can answer, because no external connection is approved.")
    else:
        out.append("Any enabled model can answer.")
    if b.models.mode != "local_only":
        if b.models.external_gate == "deny":
            out.append("External models are never used.")
        elif b.models.external_gate == "clean_only":
            out.append("External models answer only when the prompt holds no sensitive data.")

    d = b.dlp
    if d.mode == "off":
        out.append("Prompts are not scanned for sensitive data.")
    else:
        action = {"warn": "Prompts are scanned and findings are recorded, but the prompt is sent unchanged.",
                  "redact": "Sensitive values in prompts are replaced with placeholders before a model sees them."
                            + (" The placeholders are put back in the answer." if d.restore_placeholders else ""),
                  "block": "A prompt that holds sensitive data is refused."}[d.mode]
        out.append(action)
        if d.apply_to == "external":
            out.append("Scanning applies to external models only.")
        found = ([ENTITY.get(e, e) for e in d.presidio_entities] + (["secrets and API keys"] if d.secrets else [])
                 + (["card numbers"] if d.credit_cards and "CREDIT_CARD" not in d.presidio_entities else []))
        if d.custom:
            found.append(f"{len(d.custom)} custom pattern" + ("" if len(d.custom) == 1 else "s"))
        if found:
            out.append(f"Looks for: {_join(found)}.")
    if d.scan_responses and (d.secrets or d.credit_cards):
        out.append("Answers are checked for leaked secrets and card numbers.")

    cols = [w for w, on in (("columns tagged pii", b.data.exclude_pii_columns), ("columns masked by a data policy", b.data.exclude_masked_columns)) if on]
    out.append(f"Values of {' and '.join(cols)} never go into a prompt." if cols else "Sensitive columns are not filtered out of prompts.")
    caps = [f"{n:,} {unit}" for n, unit in ((b.data.max_rows, "rows"), (b.data.max_cells, "cells")) if n]
    if caps:
        out.append(f"At most {' and '.join(caps)} of table data go into a prompt.")
    if b.data.max_prompt_chars:
        out.append(f"A prompt is limited to {b.data.max_prompt_chars:,} characters.")

    out.append({"never": "Vyx never runs SQL that changes data.", "ask": "Vyx asks before it runs SQL that changes data.",
                "auto_read": "Vyx runs read-only SQL on its own and asks before SQL that changes data."}[b.sql_writes])
    if b.tools.allowed_tools is None and b.tools.allowed_mcp_servers is None:
        out.append("All tools and MCP servers are allowed.")
    else:
        for label, allowed in (("Tools", b.tools.allowed_tools), ("MCP servers", b.tools.allowed_mcp_servers)):
            out.append(f"{label}: all allowed." if allowed is None else f"{label}: only {_join(allowed)}." if allowed else f"{label}: none allowed.")

    out.append({"metadata": "Each AI call is logged as metadata only: who, when, which model and how large.",
                "full_sealed": "Each AI call is logged in full. Prompts and answers are sealed, so only their owner can read them.",
                "none": "AI calls are not logged."}[b.audit_level])
    if b.review == "queue":
        out.append("Calls that were blocked, redacted or flagged wait in a review queue.")
    out.append("AI content can be exported." if b.allow_export else "AI content cannot be exported.")

    r = b.retention
    if r.legal_hold:
        out.append("Legal hold is on: nothing is purged.")
    elif not (r.chat_days or r.run_days or r.trace_days):
        out.append("AI content is kept until someone deletes it.")
    else:
        kept = [f"{label} {_days(n) if n else 'for ever'}" for label, n in (("chats", r.chat_days), ("runs", r.run_days), ("traces", r.trace_days))]
        out.append(f"Kept: {_join(kept)}.")

    for purpose, rule in sorted(b.routing.items()):
        if rule.local_only:
            out.append(f"For {purpose}: local models only.")
        if rule.allowed_models is not None:
            out.append(f"For {purpose}: only {_join(rule.allowed_models) or 'no models'}.")
    if b.residency:
        out.append(f"Residency: {b.residency}")
    return out


# ---------------------------------------------------------------------- diff

def _show(path: str, value: Any) -> str:
    if path in ENUMS:
        return ENUMS[path].get(value, str(value))
    if path in ALL_WHEN_NONE and value is None:
        return ALL_WHEN_NONE[path]
    if isinstance(value, bool):
        return "On" if value else "Off"
    if path in ZERO and isinstance(value, int):
        return ZERO[path] if value == 0 else _days(value) if UNIT[path] == "days" else f"{value:,} {UNIT[path]}"
    if isinstance(value, list):
        names = [_name(path, v) for v in value]
        return _join(names) if names else "none"
    if value is None or value == "":
        return "empty"
    return str(value)


def _name(path: str, item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("name", item))
    return ENTITY.get(item, str(item)) if path == "dlp.presidio_entities" else str(item)


def _list_change(label: str, path: str, before: list[Any], after: list[Any]) -> str:
    by, aa = {_name(path, x): x for x in before}, {_name(path, x): x for x in after}
    parts = []
    if added := [n for n in aa if n not in by]:
        parts.append(f"added {_join(added)}")
    if removed := [n for n in by if n not in aa]:
        parts.append(f"removed {_join(removed)}")
    if changed := [n for n in aa if n in by and aa[n] != by[n]]:
        parts.append(f"changed {_join(changed)}")
    return f"{label} changed: {'; '.join(parts) if parts else 'order changed'}"


def _plain(path: str, before: Any, after: Any) -> str:
    parts = path.split(".")
    if parts[0] == "routing":
        purpose = parts[1]
        if len(parts) == 2:
            return f"Routing rule for {purpose} {'removed' if after is _MISSING else 'added'}"
        label = f"Routing for {purpose}: {'local models only' if parts[2] == 'local_only' else 'allowed models'}"
    else:
        label = FIELDS.get(path, path)
    if isinstance(before, list) and isinstance(after, list):
        return _list_change(label, path, before, after)
    return f"{label} changed from {_show(path, before)} to {_show(path, after)}"


def _walk(path: str, before: Any, after: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(before, dict) and isinstance(after, dict):
        for key in [*before, *(k for k in after if k not in before)]:
            _walk(f"{path}.{key}" if path else key, before.get(key, _MISSING), after.get(key, _MISSING), out)
        return
    if before == after:
        return
    out.append({"path": path, "label": FIELDS.get(path, path), "before": None if before is _MISSING else before,
                "after": None if after is _MISSING else after, "plain": _plain(path, before, after)})


def diff_bodies(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """Field level differences between two canonical bodies: [{path, label, before, after, plain}] in the order of the template editor, for example
    {"path": "dlp.mode", "plain": "Prompt DLP mode changed from Warn to Redact"}. Equal bodies give an empty list."""
    out: list[dict[str, Any]] = []
    _walk("", before, after, out)
    order = {p: i for i, p in enumerate(FIELDS)}
    out.sort(key=lambda d: (order.get(d["path"], len(order)), d["path"]))
    return out


def default_body() -> dict[str, Any]:
    """What a policy with every control left at its default looks like: the baseline `diff_bodies` shows a new template against."""
    return dump(PolicyBody())
