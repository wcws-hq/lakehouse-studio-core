# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Semantic validation of decision policies and the catalogue the policy editor offers.

`models.Policy` already guarantees the shape. `check` adds what a data model cannot: unique rule ids, expressions that compile, action parameters that are right for
their type (`ACTIONS` is the one table that drives both this check and `describe_variables`), queues, jobs and webhook events that exist, and an LLM step that can only
choose harmless actions. Every problem names its place, for example `rules.big-invoice.then[0]`.
"""
import re
from dataclasses import dataclass
from typing import Any

from app.docintel.decide import expr
from app.docintel.decide import facts as facts_mod
from app.docintel.errors import DocIntelError
from app.docintel.models import Action, Policy
from app.docintel.review import PRIORITIES

MAX_RULES = 200
MAX_PROBLEMS = 20
ROUTE_TARGETS = ("queue", "team", "user", "agent")
NOTIFY_KINDS = ("info", "warning", "failure", "success")
LLM_ACTIONS = ("flag_review", "route", "auto_approve", "reject")  # the model may only choose among these: none of them reaches outside the review workflow
IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
MAX_TEXT = 2000
MAX_COLUMNS = 100
MAX_SLA_HOURS = 24 * 90


@dataclass(frozen=True)
class Param:
    name: str
    type: str  # text | choice | integer | text list | map
    description: str
    required: bool = False
    choices: tuple[str, ...] = ()
    literal: bool = False  # may not contain {{placeholders}}: names of things the facts must never pick


@dataclass(frozen=True)
class ActionSpec:
    description: str
    params: tuple[Param, ...] = ()


ACTIONS: dict[str, ActionSpec] = {
    "route": ActionSpec("Send the document to a queue, a team, a person or an agent.", (
        Param("to", "choice", "Where to send it: a review queue, a team (group of people), one person, or an agent.", True, ROUTE_TARGETS, True),
        Param("target", "text", "The queue id, the team name, the username or the agent name, depending on 'to'.", True),
        Param("priority", "choice", "How urgent the item is. The queue's default when left out.", False, PRIORITIES),
        Param("reason", "text", "Why, shown to the reviewer.")
    )),
    "auto_approve": ActionSpec("Approve the document without a human looking at it. Recorded in the decision only."),
    "flag_review": ActionSpec("Create a review item so a person checks the document.", (
        Param("queue", "text", "The queue id. The project's default queue when left out."),
        Param("priority", "choice", "How urgent the item is. The queue's default when left out.", False, PRIORITIES),
        Param("sla_hours", "integer", f"Hours until the item is due, 1 to {MAX_SLA_HOURS}. The queue's SLA when left out."),
        Param("reason", "text", "Why, shown to the reviewer.")
    )),
    "reject": ActionSpec("Reject the document and record why.", (Param("reason", "text", "Why the document is rejected.", True),)),
    "trigger_job": ActionSpec("Start a job, for example one that files the document or updates a system. The job runs with your permissions.", (
        Param("job_id", "integer", "The id of the job.", True, literal=True),
        Param("parameters", "map", "Job parameter values by name. Text values can use {{placeholders}}.")
    )),
    "webhook": ActionSpec("Send the decision to the outbound webhooks that subscribe to an event.", (
        Param("event", "text", "The event name. docintel.decision when left out.", False, literal=True),
    )),
    "write_table": ActionSpec("Append one row to a Delta table you may write to.", (
        Param("catalog", "text", "The catalog of the table.", True, literal=True),
        Param("schema", "text", "The schema of the table.", True, literal=True),
        Param("table", "text", "The table name.", True, literal=True),
        Param("columns", "map", "Column name to value. A value is a constant or text with {{placeholders}}, for example {{fields.total}}.", True)
    )),
    "notify": ActionSpec("Send a notification to people.", (
        Param("title", "text", "The title.", True),
        Param("body", "text", "The message."),
        Param("users", "text list", "Usernames to notify. You when left out."),
        Param("kind", "choice", "The look of the notification.", False, NOTIFY_KINDS)
    )),
    "tag": ActionSpec("Add tags to the document.", (Param("tags", "text list", "The tags to add.", True),)),
}

_OPERATORS = (
    ("and", "Both sides must be true."), ("or", "At least one side must be true."), ("not", "Reverses true and false."),
    ("==", "Equal."), ("!=", "Not equal."), ("<", "Less than. False when a side is null."), ("<=", "Less than or equal."), (">", "Greater than. False when a side is null."),
    (">=", "Greater than or equal."), ("in", "The left value is in the list, map or text on the right."), ("not in", "The left value is not in it."),
    ("+", "Add numbers, or join text or lists."), ("-", "Subtract."), ("*", "Multiply numbers."), ("/", "Divide."), ("//", "Divide and round down."), ("%", "Remainder."),
    ("a if cond else b", "a when cond is true, otherwise b."),
)
_PLACEHOLDERS = ("Action parameters can use {{name}} placeholders that are filled from the document's facts when the action runs: {{label}}, {{filename}}, {{confidence}}, "
                 "{{fields.total}}, {{field_confidence.total}}, {{labels[0]}}, {{extra.metadata.customer}}. Any fact variable can be used, followed by .key or [position]. "
                 "A value that is missing becomes empty text, and a placeholder that is the whole value keeps its number or true/false type.")


def describe_variables() -> dict[str, Any]:
    """What the policy editor needs to help someone write a policy: variables, functions, operators, constants, actions with their parameters and the placeholder syntax."""
    return {
        "variables": [{"name": n, "type": t, "description": d} for n, (t, d) in expr.VARIABLES.items()],
        "functions": [{"name": f.name, "signature": f.signature, "description": f.doc} for f in expr.FUNCTIONS.values()],
        "constants": list(expr.CONSTANTS),
        "operators": [{"symbol": s, "description": d} for s, d in _OPERATORS],
        "actions": [{"type": t, "description": a.description,
                     "params": [{"name": p.name, "type": p.type, "required": p.required, "description": p.description, **({"choices": list(p.choices)} if p.choices else {})}
                                for p in a.params]} for t, a in ACTIONS.items()],
        "placeholders": _PLACEHOLDERS,
    }


# ====================================================================== checks

class _Problems:
    def __init__(self) -> None:
        self.items: list[dict[str, str]] = []
        self.count = 0

    def add(self, path: str, message: str) -> None:
        self.count += 1
        if len(self.items) < MAX_PROBLEMS:
            self.items.append({"path": path, "message": message})

    def raise_if_any(self) -> None:
        if not self.items:
            return
        first = self.items[0]
        more = f" ({self.count - 1} more problem{'s' if self.count > 2 else ''} found)" if self.count > 1 else ""
        raise DocIntelError("policy_invalid", f"{first['path']}: {first['message']}{more}", details={"problems": self.items})


def _has_placeholder(v: Any) -> bool:
    return isinstance(v, str) and "{{" in v


def _check_placeholders(value: Any, path: str, problems: _Problems) -> None:
    if isinstance(value, str):
        if len(value) > MAX_TEXT:
            problems.add(path, f"text is longer than {MAX_TEXT} characters")
        for p in facts_mod.placeholders(value):
            bad = facts_mod.check_placeholder(p)
            if bad:
                problems.add(path, f"the placeholder {{{{{p}}}}} cannot be used: {bad}")
        if value.count("{{") != len(facts_mod.placeholders(value)):
            problems.add(path, "a {{ was not closed or does not hold a valid name, for example {{fields.total}}")
    elif isinstance(value, dict):
        for k, v in value.items():
            _check_placeholders(v, f"{path}.{k}", problems)
    elif isinstance(value, list):
        for i, v in enumerate(value):
            _check_placeholders(v, f"{path}[{i}]", problems)


def _check_param(p: Param, value: Any, path: str, problems: _Problems) -> None:
    if p.literal and _has_placeholder(value):
        problems.add(path, f"'{p.name}' must be written out; it cannot use {{{{placeholders}}}}")
        return
    if p.type == "text":
        if not isinstance(value, str) or not value.strip():
            problems.add(path, f"'{p.name}' must be text")
    elif p.type == "choice":
        if not isinstance(value, str):
            problems.add(path, f"'{p.name}' must be one of: {', '.join(p.choices)}")
        elif not _has_placeholder(value) and value not in p.choices:
            problems.add(path, f"'{p.name}' must be one of: {', '.join(p.choices)} (got '{value}')")
    elif p.type == "integer":
        if isinstance(value, str) and _has_placeholder(value):
            pass
        elif isinstance(value, bool) or not isinstance(value, int):
            problems.add(path, f"'{p.name}' must be a whole number")
        elif p.name == "sla_hours" and not 1 <= value <= MAX_SLA_HOURS:
            problems.add(path, f"'sla_hours' must be between 1 and {MAX_SLA_HOURS}")
    elif p.type == "text list":
        if not isinstance(value, list) or not value or not all(isinstance(v, str) and v.strip() for v in value):
            problems.add(path, f"'{p.name}' must be a list of one or more texts")
        elif p.name == "tags" and any(len(v) > 64 for v in value):
            problems.add(path, "a tag can have up to 64 characters")
    elif p.type == "map":
        if not isinstance(value, dict) or (p.required and not value):
            problems.add(path, f"'{p.name}' must be a map with at least one entry" if p.required else f"'{p.name}' must be a map")
        elif any(not isinstance(v, (str, int, float, bool, type(None))) for v in value.values()):
            problems.add(path, f"the values in '{p.name}' must be text, numbers, true/false or null")
        elif len(value) > MAX_COLUMNS:
            problems.add(path, f"'{p.name}' can have up to {MAX_COLUMNS} entries")
    _check_placeholders(value, path, problems)


def _check_semantics(a: Action, path: str, problems: _Problems) -> None:
    prm = a.params
    if a.type in ("flag_review", "route"):
        queue = prm.get("queue") if a.type == "flag_review" else (prm.get("target") if prm.get("to") == "queue" else None)
        if isinstance(queue, str) and queue.strip() and not _has_placeholder(queue):
            from app.stores import docintel as store
            if not store.get_queue(queue):
                problems.add(path, f"the queue '{queue}' does not exist. Use the id of a review queue")
    elif a.type == "trigger_job":
        job = prm.get("job_id")
        if isinstance(job, int) and not isinstance(job, bool):
            from app.stores import jobs as jobs_store
            if not jobs_store.get_job(job):
                problems.add(path, f"job {job} does not exist")
    elif a.type == "webhook":
        from app.notify.events import EVENTS
        event = prm.get("event", "docintel.decision")
        if isinstance(event, str) and event not in EVENTS:
            problems.add(path, f"'{event}' is not a known event. Known events: {', '.join(e for e in EVENTS if e.startswith('docintel.'))} and the other platform events")
    elif a.type == "write_table":
        for key in ("catalog", "schema", "table"):
            v = prm.get(key)
            if isinstance(v, str) and not IDENTIFIER.match(v):
                problems.add(path, f"'{key}' must use letters, digits and underscores and not start with a digit (got '{v}')")
        cols = prm.get("columns")
        if isinstance(cols, dict):
            for c in cols:
                if not IDENTIFIER.match(str(c)):
                    problems.add(path, f"the column name '{c}' must use letters, digits and underscores and not start with a digit")


def check_action(a: Action, path: str, problems: _Problems) -> None:
    spec = ACTIONS[a.type]
    before = problems.count
    known = {p.name: p for p in spec.params}
    for key in a.params:
        if key not in known:
            allowed = ", ".join(known) or "none"
            problems.add(path, f"{a.type} has no parameter '{key}'. Parameters: {allowed}")
    for p in spec.params:
        if p.name in a.params and a.params[p.name] is not None:
            _check_param(p, a.params[p.name], f"{path}.{p.name}", problems)
        elif p.required:
            problems.add(path, f"{a.type} needs the parameter '{p.name}'")
    if problems.count == before:
        _check_semantics(a, path, problems)


def check(p: Policy) -> Policy:
    """Raises `policy_invalid` (naming the place, with every problem found in `details.problems`) or returns the policy unchanged."""
    problems = _Problems()
    if len(p.rules) > MAX_RULES:
        problems.add("rules", f"a policy can have at most {MAX_RULES} rules, this one has {len(p.rules)}")
    seen: set[str] = set()
    for rule in p.rules:
        where = f"rules.{rule.id}"
        if rule.id in seen:
            problems.add(where, "this rule id is used more than once. Rule ids must be unique")
        seen.add(rule.id)
        try:
            expr.compile_expr(rule.when)
        except DocIntelError as e:
            problems.add(f"{where}.when", e.message)
        for i, a in enumerate(rule.then):
            check_action(a, f"{where}.then[{i}]", problems)
    for i, a in enumerate(p.default):
        check_action(a, f"default[{i}]", problems)
    if p.llm.enabled:
        if not p.llm.allowed_actions:
            problems.add("llm.allowed_actions", "choose at least one action the model may pick")
        for t in p.llm.allowed_actions:
            if t not in LLM_ACTIONS:
                problems.add("llm.allowed_actions", f"the model cannot choose '{t}'. It may only choose: {', '.join(LLM_ACTIONS)}")
    problems.raise_if_any()
    return p

