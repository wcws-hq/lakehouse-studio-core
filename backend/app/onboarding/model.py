# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The types every part of the setup companion shares: steps, checks, actions, preset items and the context an action runs in.

A **step** is one thing a new workspace needs (`Step`). Its `check()` looks at the real state of the system and says whether the step is done; nothing is ever
marked done because somebody clicked. Its **actions** change that state through the existing stores and services (`Action.run`), after the caller's own permission
for the underlying feature was checked through the single RBAC resolver (`Ctx.require`). A **preset item** (`PresetItem`) is one setting an industry bundle
recommends: it can show its current and recommended value, apply the recommendation, and restore what it replaced.

Rules for everything that plugs into these types:

* `Step.check()` is caller independent (it runs once for the workspace and is cached for a few seconds), side effect free, quick, and never returns data contents:
  counts, booleans and short labels only. It must not start engines, make network calls or run user code.
* `Action.run()` is idempotent: running it again changes nothing. It raises `StepError` for a refusal (the router turns it into an HTTP status) and returns an
  `ActionResult`. It must call the existing stores or service functions, never write their database files.
* All copy is plain sentences without em dashes (`scripts/check_no_em_dash.py` fails the build otherwise).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Literal

from app.auth import rbac
from app.stores import settings as settings_store

ActionKind = Literal["apply", "test", "link", "form"]
FieldType = Literal["text", "multiline", "select", "multiselect", "number", "toggle", "email-list"]

# The goals a person can choose in the profile, in display order. A step with `goals=(...)` applies when the workspace chose at least one of them.
GOALS: tuple[tuple[str, str], ...] = (
    ("bi", "BI dashboards"),
    ("etl", "Data engineering and ETL"),
    ("ml", "Machine learning and AI"),
    ("docs", "Document processing"),
    ("governance", "Governance and compliance"),
    ("sharing", "Sharing and marketplace"),
    ("apps", "App hosting"),
)
GOAL_IDS = tuple(g for g, _ in GOALS)


class StepError(Exception):
    """A refusal the router answers with `status` and `{"detail": message}`. The message is for people and never carries data contents or secrets."""

    def __init__(self, status: int, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.status, self.code = status, code


# ------------------------------------------------------------------------------------------------------------------------------------------- context


@dataclass(frozen=True)
class Ctx:
    """Who is asking. `holds` and `require` go through the one RBAC resolver (`app.auth.rbac`), so a token's scopes and an
    environment's rules apply exactly as they do on the feature's own routes."""

    principal: dict[str, Any]

    @property
    def pid(self) -> str:
        return self.principal["id"]

    @property
    def username(self) -> str:
        return self.principal["username"]

    def holds(self, *permissions: str) -> bool:
        """True when the caller holds ANY of `permissions` (no permission listed: any signed-in person)."""
        return not permissions or rbac.has_any(self.pid, *permissions)

    def require(self, *permissions: str) -> None:
        if not self.holds(*permissions):
            raise StepError(403, "You do not have permission to do this. Ask an admin: it needs " + " or ".join(permissions) + ".", "forbidden")

    def audit(self, action: str, target_type: str | None = None, target_id: str | None = None, target_name: str | None = None,
              details: dict[str, Any] | None = None, outcome: str = "success") -> None:
        settings_store.record_audit(self.username, action, target_type, target_id, target_name, details, outcome, actor_id=self.pid)


# ------------------------------------------------------------------------------------------------------------------------------------------- checks


@dataclass(frozen=True)
class CheckItem:
    """One verifiable fact behind a step: `ok` is the real state, `detail` a short sentence with counts, never contents."""

    id: str
    label: str
    ok: bool
    detail: str = ""


@dataclass(frozen=True)
class Check:
    """What a step's `check()` found. A step is done only when it has at least one item and every item is ok.

    `needs_input` marks a step that cannot progress without something only a person can supply from outside (a cloud credential, a provider key, an SMTP server,
    an identity provider, a KMS). `note` is one extra sentence shown under the checks."""

    items: tuple[CheckItem, ...]
    needs_input: bool = False
    note: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.items) and all(i.ok for i in self.items)

    @property
    def any_ok(self) -> bool:
        return any(i.ok for i in self.items)


def item(id: str, label: str, ok: bool, detail: str = "") -> CheckItem:
    return CheckItem(id, label, bool(ok), detail)


def check(*items: CheckItem, needs_input: bool = False, note: str = "") -> Check:
    return Check(tuple(items), needs_input, note)


def plural(n: int, one: str, many: str | None = None) -> str:
    """`3 tables`, `1 table`: a count with its noun."""
    return f"{n} {one if n == 1 else (many or one + 's')}"


# ------------------------------------------------------------------------------------------------------------------------------------------- actions


@dataclass(frozen=True)
class Field:
    """One input of a form action. The browser renders it generically; the server validates the value again in `Action.run`."""

    name: str
    label: str
    type: FieldType = "text"
    options: tuple[tuple[str, str], ...] = ()  # (value, label) for select
    required: bool = False
    default: Any = None
    help: str = ""


@dataclass(frozen=True)
class ActionResult:
    """`ok` False means the action ran and the answer is "no" (a connection test that failed, a probe that did not pass): the router still answers 200. `changed` says
    whether the call changed anything (False the second time). `message` is shown to the person. `data` holds small, safe values (counts, names, ids), never contents."""

    ok: bool = True
    changed: bool = True
    message: str = ""
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Action:
    """Something a person can do from a step.

    kind: `apply` changes the system and has `run`; `form` is `apply` that first asks for `fields`; `test` calls a validator (no change, `ok` is the verdict);
    `link` only opens `href` in the app (no `run`). `permissions` is any-of and is re-checked from the RBAC resolver at run time, whatever the registry says.
    `example` and `undo` exist for the kept check script: `example` is a valid body for `run` on a fresh workspace, `undo` puts the state back so the step can be seen
    going back to not done. They are never exposed by the API."""

    id: str
    label: str
    kind: ActionKind = "apply"
    run: Callable[[Ctx, dict[str, Any]], ActionResult] | None = None
    permissions: tuple[str, ...] = ()
    fields: tuple[Field, ...] = ()
    href: str | None = None
    confirm: str | None = None
    description: str = ""
    example: dict[str, Any] | None = None
    undo: Callable[[Ctx, dict[str, Any]], None] | None = None
    external: bool = False  # the action reaches outside this machine (a provider, a mail server, an identity provider)
    writes: bool = True  # False for test actions: they are allowed in a read-only environment


@dataclass(frozen=True)
class Doc:
    """A help center document (`docs/<slug>.md`, see app/helpdocs.py) and optionally one of its headings."""

    slug: str
    label: str
    anchor: str = ""


@dataclass(frozen=True)
class Where:
    """Where the feature lives in the web app: `route` is an app path, `target` the `data-tour` value of the element to point at."""

    route: str
    target: str | None = None


# ------------------------------------------------------------------------------------------------------------------------------------------- steps


@dataclass(frozen=True)
class Step:
    id: str  # `<phase id>.<name>`, lower case, stable: stored in the setup state
    phase: str  # one of phases.PHASES
    title: str
    why: str  # one or two sentences: why it matters
    how: tuple[str, ...]  # short imperative lines: exactly what to do
    check: Callable[[], Check]
    where: Where
    actions: tuple[Action, ...] = ()
    permissions: tuple[str, ...] = ()  # any-of: who can complete the step (the page shows the rest read-only with Ask an admin); () means any signed-in person
    depends_on: tuple[str, ...] = ()
    goals: tuple[str, ...] = ()  # applies when the workspace chose at least one of these goals; () always applies
    applies: Callable[[dict[str, Any]], bool] | None = None  # extra rule over the profile (industry, sensitivity, compliance), for example HIPAA only
    docs: tuple[Doc, ...] = ()
    learn: tuple[str, ...] = ()  # Learn course slugs (app/learn_content)
    optional: bool = False  # never lowers the readiness score
    external: bool = False  # cannot be completed without credentials from outside (shown as needs your input, never faked)
    minutes: int = 2


# ------------------------------------------------------------------------------------------------------------------------------------------- preset items


@dataclass(frozen=True)
class PresetItem:
    """One setting an industry bundle recommends.

    `current()` and `recommend(bundle)` return JSON values of the same shape; the diff shows an item when they differ (`recommend` returns None when the bundle has nothing to say
    about it). `apply(ctx, value)` makes the system match `value` and returns a JSON token that `undo(ctx, token)` can use to put back exactly what was replaced (for a list it is
    the part that was added). Both go through the existing stores' public functions and are audited by the caller. `permissions` is any-of and is checked per item, so a
    person who can change security settings but not AI governance applies only the first. `show(value)` is the text of a value in the preview."""

    id: str  # `<area>.<name>`
    area: str
    label: str
    why: str
    permissions: tuple[str, ...]
    current: Callable[[], Any]
    recommend: Callable[[dict[str, Any]], Any]
    apply: Callable[[Ctx, Any], Any]
    undo: Callable[[Ctx, Any], None]
    show: Callable[[Any], str] = lambda v: "" if v is None else (", ".join(map(str, v)) if isinstance(v, (list, tuple)) else str(v))
    reversible: bool = True
    external: bool = False
