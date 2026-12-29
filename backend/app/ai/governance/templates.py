# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Governance templates: named, versioned policy bundles and where they apply (`model.PolicyBody` is the content).

A template keeps immutable versions. Editing adds a version, rolling back adds a version with an old body, nothing is rewritten or deleted (sqlite
triggers refuse UPDATE and DELETE on `template_versions`). An assignment points a scope (the workspace, a Vyx space, an agent or a gateway endpoint) at a
template, following its latest version or pinned to one. `effective.py` turns assignments into the policy of one call.

Four built-in templates are seeded at first use under fixed ids. They cannot be edited or archived; clone one to make your own. A built-in whose
definition changed in a release gets a new version on the next start.

Every public function is one transaction and idempotent: the same input twice changes nothing the second time and says so (`changed` is False).
Failures raise `TemplateError` subclasses that carry the HTTP status the router answers with.
"""
import hashlib
import json
import re
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Iterator

import yaml
from pydantic import ValidationError

from app.ai.governance import db, dlp, plain
from app.ai.governance.model import PolicyBody, dump

SCOPE_KINDS = ("workspace", "space", "agent", "endpoint")
WORKSPACE_SCOPE_ID = "*"
NAME_MAX = 120
DESCRIPTION_MAX = 1000
NOTE_MAX = 500
SCOPE_ID_MAX = 200
IMPORT_MAX_CHARS = 1_000_000
SYSTEM_ACTOR = "system"

OPEN_ID, INTERNAL_ID, CONFIDENTIAL_ID, REGULATED_ID = "builtin-open", "builtin-internal", "builtin-confidential", "builtin-regulated"
DEFAULT_TEMPLATE_ID = INTERNAL_ID  # the workspace policy while no workspace assignment exists


class TemplateError(Exception):
    """A refused request. `status` is the HTTP status; `detail` is what the client gets (a message, or a list of field errors for `Invalid`)."""
    status = 400

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.detail: Any = message


class NotFound(TemplateError):
    status = 404


class Conflict(TemplateError):
    status = 409


class Invalid(TemplateError):
    """The input is not a valid template or assignment. `detail` is [{loc, path, msg, type}], `path` being the dotted field, for example `dlp.mode`."""
    status = 422

    def __init__(self, message: str, errors: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.detail = errors or [{"loc": ["body"], "path": "", "msg": message, "type": "value_error"}]


# ---------------------------------------------------------------------- built-in definitions

_SECRETS_AND_CARDS: dict[str, Any] = {"secrets": True, "credit_cards": True}
_CONFIDENTIAL_ENTITIES = ["PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD", "IBAN_CODE", "US_SSN", "IP_ADDRESS"]
# Regulated blocks a prompt, so it lists only entities with a fixed shape. Language-model entities (PERSON, LOCATION, DATE_TIME, NRP) guess from context,
# and a guess that blocks a call stops the product's own prompts: Vyx's schema context holds region names and sample numbers.
_REGULATED_ENTITIES = ["EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD", "IBAN_CODE", "US_SSN", "IP_ADDRESS", "US_PASSPORT", "US_DRIVER_LICENSE",
                       "MEDICAL_LICENSE", "UK_NHS", "CRYPTO"]

_BUILTIN_SPECS: tuple[tuple[str, str, str, dict[str, Any]], ...] = (
    (OPEN_ID, "Open (sandbox)", "For experiments with data nobody is protecting: any model, no prompt scanning. Leaked secrets in answers are still flagged.",
     {"classification": "open", "models": {"mode": "any", "external_gate": "allow"}, "dlp": {"mode": "off", "secrets": True, "scan_responses": True},
      "sql_writes": "ask", "audit_level": "metadata"}),
    (INTERNAL_ID, "Internal (default)", "The workspace default: every enabled model may answer, secrets and card numbers are warned about, sensitive columns stay out of prompts.",
     {"classification": "internal", "models": {"mode": "any", "external_gate": "allow"}, "dlp": {"mode": "warn", **_SECRETS_AND_CARDS},
      "data": {"exclude_pii_columns": True, "exclude_masked_columns": True}, "sql_writes": "ask", "audit_level": "metadata",
      "retention": {"chat_days": 0, "run_days": 0, "trace_days": 0}}),
    (CONFIDENTIAL_ID, "Confidential", "Personal data is replaced with placeholders before an approved external model sees a prompt, and only clean prompts leave. Full content is sealed.",
     {"classification": "confidential", "models": {"mode": "approved_providers", "external_gate": "clean_only"},
      "dlp": {"mode": "redact", "presidio_entities": _CONFIDENTIAL_ENTITIES, **_SECRETS_AND_CARDS, "restore_placeholders": True},
      "data": {"exclude_pii_columns": True, "exclude_masked_columns": True, "max_rows": 50, "max_cells": 2000}, "sql_writes": "never",
      "audit_level": "full_sealed", "review": "queue", "retention": {"chat_days": 365, "run_days": 180, "trace_days": 90}, "allow_export": True}),
    (REGULATED_ID, "Regulated (no external AI)", "Nothing leaves this host: local models only, any sensitive prompt is refused, little data goes into a prompt, nothing is exported.",
     {"classification": "regulated", "models": {"mode": "local_only", "external_gate": "deny"},
      "dlp": {"mode": "block", "presidio_entities": _REGULATED_ENTITIES, **_SECRETS_AND_CARDS},
      "data": {"exclude_pii_columns": True, "exclude_masked_columns": True, "max_rows": 20, "max_cells": 500}, "sql_writes": "never",
      "audit_level": "full_sealed", "review": "queue", "allow_export": False, "retention": {"chat_days": 2555, "run_days": 365, "trace_days": 365},
      "residency": "Prompts and data stay on this host"}),
)


BUILTIN_NAMES = {tid: name for tid, name, _description, _body in _BUILTIN_SPECS}


@lru_cache(maxsize=1)
def builtin_bodies() -> dict[str, dict[str, Any]]:
    """Canonical body of each built-in template by id."""
    return {tid: dump(PolicyBody.model_validate(body)) for tid, _name, _desc, body in _BUILTIN_SPECS}


# ---------------------------------------------------------------------- validation helpers

def canonical(raw: Any, prefix: tuple[str, ...] = ()) -> dict[str, Any]:
    """The canonical form of a policy document. Raises Invalid with one entry per bad field; `prefix` is put in front of each path."""
    if not isinstance(raw, dict):
        raise Invalid("A policy must be an object.", [{"loc": ["body", *prefix], "path": ".".join(prefix), "msg": "must be an object", "type": "type_error"}])
    try:
        body = PolicyBody.model_validate(raw)
    except ValidationError as e:
        errors = [{"loc": ["body", *prefix, *err["loc"]], "path": ".".join(str(x) for x in (*prefix, *err["loc"])), "msg": err["msg"], "type": err["type"]}
                  for err in e.errors(include_url=False, include_context=False, include_input=False)]
        raise Invalid("; ".join(f"{x['path'] or 'body'}: {x['msg']}" for x in errors), errors) from e
    errors = []
    for i, custom in enumerate(body.dlp.custom):
        try:
            dlp.compile_custom(custom.pattern)
        except dlp.InvalidPattern as e:
            path = [*prefix, "dlp", "custom", str(i), "pattern"]
            errors.append({"loc": ["body", *path], "path": ".".join(path), "msg": str(e), "type": "value_error"})
    if errors:
        raise Invalid("; ".join(f"{x['path']}: {x['msg']}" for x in errors), errors)
    return dump(body)


def body_hash(body: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


_SINGLE_LINE_BAD = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")  # control characters and the text-direction overrides that make a name read backwards


def _text(value: Any, limit: int, what: str, required: bool = False, single_line: bool = False) -> str:
    """A trimmed text of at most `limit` characters. `single_line` (names, scope ids) also refuses control characters, which have no place in a name that is typed, listed and exported."""
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise Invalid(f"The {what} must be text.")
    value = value.strip()
    if required and not value:
        raise Invalid(f"The {what} is required.")
    if len(value) > limit:
        raise Invalid(f"The {what} is limited to {limit} characters.")
    if single_line and _SINGLE_LINE_BAD.search(value):
        raise Invalid(f"The {what} cannot contain control characters.")
    return value


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------- change counter

_generation = 0
_generation_lock = threading.Lock()


def generation() -> int:
    """Bumped on every committed change of a template or an assignment in this process; `effective.py` drops its cache when it moves."""
    return _generation


def changed() -> None:
    global _generation
    with _generation_lock:
        _generation += 1


# ---------------------------------------------------------------------- connection and seeding

_seeded: set[str] = set()
_seed_lock = threading.Lock()


def _seed() -> None:
    """Create or bring up to date the built-in templates, once per process and database file."""
    path = db.database_path()
    if path in _seeded:
        return
    with _seed_lock:
        if path in _seeded:
            return
        now = _now()
        with db.connect(write=True) as conn:
            for tid, name, description, _ in _BUILTIN_SPECS:
                body = builtin_bodies()[tid]
                row = conn.execute("select * from templates where id = ?", (tid,)).fetchone()
                if row is None:
                    conn.execute("insert into templates (id, name, description, builtin, base_template_id, created_at, created_by, archived_at, current_version) "
                                 "values (?, ?, ?, 1, null, ?, ?, null, 1)", (tid, name, description, now, SYSTEM_ACTOR))
                    _insert_version(conn, tid, 1, body, "Built-in template", SYSTEM_ACTOR, now)
                elif _version_row(conn, tid, row["current_version"])["hash"] != body_hash(body):
                    _insert_version(conn, tid, row["current_version"] + 1, body, "Updated with the product", SYSTEM_ACTOR, now)
        _seeded.add(path)


@contextmanager
def _conn(write: bool = False) -> Iterator[Any]:
    _seed()
    with db.connect(write=write) as conn:
        yield conn


def _insert_version(conn: Any, template_id: str, version: int, body: dict[str, Any], note: str, actor: str, now: str) -> None:
    conn.execute("insert into template_versions (template_id, version, body, hash, note, created_at, created_by) values (?, ?, ?, ?, ?, ?, ?)",
                 (template_id, version, json.dumps(body, ensure_ascii=False), body_hash(body), note, now, actor))
    conn.execute("update templates set current_version = ? where id = ?", (version, template_id))


# ---------------------------------------------------------------------- reading rows

def _template_row(conn: Any, template_id: str) -> Any:
    row = conn.execute("select * from templates where id = ?", (template_id,)).fetchone()
    if row is None:
        raise NotFound("There is no template with this id.")
    return row


def _version_row(conn: Any, template_id: str, version: int) -> Any:
    row = conn.execute("select * from template_versions where template_id = ? and version = ?", (template_id, version)).fetchone()
    if row is None:
        raise NotFound(f"The template has no version {version}.")
    return row


def _version_out(row: Any, current: int, with_body: bool) -> dict[str, Any]:
    out = {"version": row["version"], "hash": row["hash"], "note": row["note"], "created_at": row["created_at"], "created_by": row["created_by"],
           "current": row["version"] == current}
    if with_body:
        body = json.loads(row["body"])
        out["body"] = body
        out["summary"] = plain.summarize(body)
    return out


def _assignments_of(conn: Any, template_id: str) -> list[Any]:
    return conn.execute("select * from assignments where template_id = ? order by scope_kind, scope_id", (template_id,)).fetchall()


def _template_out(conn: Any, row: Any, in_use: int | None = None) -> dict[str, Any]:
    version = _version_row(conn, row["id"], row["current_version"])
    classification = json.loads(version["body"])["classification"]
    if in_use is None:
        in_use = len(_assignments_of(conn, row["id"]))
        if row["id"] == DEFAULT_TEMPLATE_ID and conn.execute("select 1 from assignments where scope_kind = 'workspace'").fetchone() is None:
            in_use += 1
    return {"id": row["id"], "name": row["name"], "description": row["description"], "builtin": bool(row["builtin"]), "base_template_id": row["base_template_id"],
            "created_at": row["created_at"], "created_by": row["created_by"], "archived_at": row["archived_at"], "current_version": row["current_version"],
            "in_use": in_use, "classification": classification, "updated_at": version["created_at"], "updated_by": version["created_by"]}


def _detail(conn: Any, row: Any) -> dict[str, Any]:
    out = _template_out(conn, row)
    out["current"] = _version_out(_version_row(conn, row["id"], row["current_version"]), row["current_version"], True)
    return out


def _current_body(conn: Any, row: Any) -> dict[str, Any]:
    return json.loads(_version_row(conn, row["id"], row["current_version"])["body"])


# ---------------------------------------------------------------------- templates

def list_templates(*, limit: int, offset: int, include_archived: bool = False) -> tuple[list[dict[str, Any]], int]:
    """Templates (built-ins first, then by name) with how many scopes use each: ([template], total)."""
    where = "" if include_archived else "where archived_at is null"
    with _conn() as conn:
        total = conn.execute(f"select count(*) from templates {where}").fetchone()[0]
        rows = conn.execute(f"select * from templates {where} order by builtin desc, case when builtin = 1 then rowid end, lower(name) limit ? offset ?", (limit, offset)).fetchall()
        workspace_assigned = conn.execute("select 1 from assignments where scope_kind = 'workspace'").fetchone() is not None
        counts = {r["template_id"]: r["n"] for r in conn.execute("select template_id, count(*) n from assignments group by template_id")}
        items = []
        for r in rows:
            out = _template_out(conn, r, counts.get(r["id"], 0) + (1 if r["id"] == DEFAULT_TEMPLATE_ID and not workspace_assigned else 0))
            out["summary"] = plain.summarize(_current_body(conn, r))
            items.append(out)
    return items, total


def get_template(template_id: str) -> dict[str, Any]:
    with _conn() as conn:
        return _detail(conn, _template_row(conn, template_id))


def _create(conn: Any, *, name: str, description: str, body: dict[str, Any], base_id: str | None, actor: str, note: str, now: str) -> str:
    tid = uuid.uuid4().hex
    conn.execute("insert into templates (id, name, description, builtin, base_template_id, created_at, created_by, archived_at, current_version) "
                 "values (?, ?, ?, 0, ?, ?, ?, null, 1)", (tid, name, description, base_id, now, actor))
    _insert_version(conn, tid, 1, body, note, actor, now)
    return tid


def _by_name(conn: Any, name: str) -> Any:
    return conn.execute("select * from templates where name = ?", (name,)).fetchone()


def create_template(*, name: str, description: str | None, body: Any, base_id: str | None, actor: str) -> tuple[dict[str, Any], bool]:
    """A new custom template at version 1, from `body` or, when no body is given, from the current body of `base_id`. A template with this name,
    description and body that already exists is returned as it is: (template, created)."""
    name, description = _text(name, NAME_MAX, "name", True, True), _text(description, DESCRIPTION_MAX, "description")
    now = _now()
    with _conn(write=True) as conn:
        base = _template_row(conn, base_id) if base_id else None
        if body is None:
            if base is None:
                raise Invalid("Give the policy body, or the template to start from.")
            canon = _current_body(conn, base)
        else:
            canon = canonical(body)
        existing = _by_name(conn, name)
        if existing is not None:
            if existing["archived_at"] is None and not existing["builtin"] and existing["description"] == description and body_hash(_current_body(conn, existing)) == body_hash(canon):
                return _detail(conn, existing), False
            raise Conflict(f"A template named '{name}' already exists" + (" (archived)." if existing["archived_at"] else "."))
        tid = _create(conn, name=name, description=description, body=canon, base_id=base["id"] if base else None, actor=actor, note="Initial version", now=now)
        out = _detail(conn, _template_row(conn, tid))
    changed()
    return out, True


def _editable(row: Any) -> None:
    if row["builtin"]:
        raise Conflict("Built-in templates cannot be changed. Clone it to make your own.")
    if row["archived_at"]:
        raise Conflict("This template is archived.")


def _check_expected(row: Any, expected_version: int | None) -> None:
    if expected_version is not None and expected_version != row["current_version"]:
        raise Conflict(f"This template is now at version {row['current_version']}, not {expected_version}. Reload it and apply your change again.")


def update_template(template_id: str, *, body: Any, description: str | None, note: str | None, expected_version: int | None, actor: str) -> tuple[dict[str, Any], bool]:
    """Edit a custom template: a body that differs from the current one adds a version, the same body changes nothing. `expected_version` makes the
    edit fail (409) when someone else saved first; it is not checked for a body that is already current, so a retried request still succeeds."""
    canon = None if body is None else canonical(body)
    description = None if description is None else _text(description, DESCRIPTION_MAX, "description")
    note = _text(note, NOTE_MAX, "note")
    now = _now()
    with _conn(write=True) as conn:
        row = _template_row(conn, template_id)
        _editable(row)
        new_version = canon is not None and body_hash(canon) != body_hash(_current_body(conn, row))
        if new_version:
            _check_expected(row, expected_version)
            _insert_version(conn, template_id, row["current_version"] + 1, canon, note, actor, now)
        new_description = description is not None and description != row["description"]
        if new_description:
            conn.execute("update templates set description = ? where id = ?", (description, template_id))
        out = _detail(conn, _template_row(conn, template_id))
    if new_version or new_description:
        changed()
    return out, new_version or new_description


def list_versions(template_id: str, *, limit: int, offset: int, after: tuple[str, list[Any]] | None = None) -> tuple[list[dict[str, Any]], int]:
    """Versions of a template, newest first, without bodies: ([version], current version). `after` is a keyset `where` fragment and its arguments (see pagination.sql_after); empty on a first page."""
    where, args = ("template_id = ? and " + after[0], [template_id, *after[1]]) if after and after[0] else ("template_id = ?", [template_id])
    with _conn() as conn:
        row = _template_row(conn, template_id)
        rows = conn.execute(f"select * from template_versions where {where} order by version desc limit ? offset ?", (*args, limit, offset)).fetchall()
        return [_version_out(r, row["current_version"], False) for r in rows], row["current_version"]


def get_version(template_id: str, version: int) -> dict[str, Any]:
    with _conn() as conn:
        row = _template_row(conn, template_id)
        return _version_out(_version_row(conn, template_id, version), row["current_version"], True)


def diff_versions(template_id: str, from_version: int, to_version: int) -> list[dict[str, Any]]:
    with _conn() as conn:
        _template_row(conn, template_id)
        before, after = (json.loads(_version_row(conn, template_id, v)["body"]) for v in (from_version, to_version))
    return plain.diff_bodies(before, after)


def rollback(template_id: str, to_version: int, *, expected_version: int | None, actor: str) -> tuple[dict[str, Any], bool]:
    """A new version with the body of `to_version`. History is never rewritten. When the current body already is that body nothing changes."""
    now = _now()
    with _conn(write=True) as conn:
        row = _template_row(conn, template_id)
        _editable(row)
        old = _version_row(conn, template_id, to_version)
        done = old["hash"] != _version_row(conn, template_id, row["current_version"])["hash"]
        if done:
            _check_expected(row, expected_version)
            _insert_version(conn, template_id, row["current_version"] + 1, json.loads(old["body"]), f"Rollback to version {to_version}", actor, now)
        out = _detail(conn, _template_row(conn, template_id))
    if done:
        changed()
    return out, done


def clone(template_id: str, *, name: str | None, description: str | None, actor: str) -> tuple[dict[str, Any], bool]:
    """A custom copy of any template (a built-in too) at version 1. Without a name the copy is called `<name> (copy)`, numbered when that is taken."""
    now = _now()
    with _conn(write=True) as conn:
        src = _template_row(conn, template_id)
        canon = _current_body(conn, src)
        chosen = _text(name, NAME_MAX, "name", single_line=True) if name else ""
        if not chosen:
            stem = src["name"][:NAME_MAX - 12]
            chosen, n = f"{stem} (copy)", 1
            while _by_name(conn, chosen) is not None:
                n += 1
                chosen = f"{stem} (copy {n})"
        text = src["description"] if description is None else _text(description, DESCRIPTION_MAX, "description")
        existing = _by_name(conn, chosen)
        if existing is not None:
            if existing["base_template_id"] == src["id"] and existing["description"] == text and body_hash(_current_body(conn, existing)) == body_hash(canon):
                return _detail(conn, existing), False
            raise Conflict(f"A template named '{chosen}' already exists.")
        tid = _create(conn, name=chosen, description=text, body=canon, base_id=src["id"], actor=actor, note=f"Cloned from {src['name']} version {src['current_version']}", now=now)
        out = _detail(conn, _template_row(conn, tid))
    changed()
    return out, True


def _scope_label(row: Any) -> str:
    return "the workspace" if row["scope_kind"] == "workspace" else f"{row['scope_kind']} {row['scope_id']}"


def archive(template_id: str) -> tuple[dict[str, Any], bool]:
    """Retire a custom template that no scope uses. Archiving an archived template changes nothing."""
    now = _now()
    with _conn(write=True) as conn:
        row = _template_row(conn, template_id)
        if row["builtin"]:
            raise Conflict("Built-in templates cannot be archived.")
        done = row["archived_at"] is None
        if done:
            users = _assignments_of(conn, template_id)
            if users:
                raise Conflict("This template is still in use by " + ", ".join(_scope_label(u) for u in users[:5]) + (" and more" if len(users) > 5 else "") + ". Assign another template first.")
            conn.execute("update templates set archived_at = ? where id = ?", (now, template_id))
        out = _template_out(conn, _template_row(conn, template_id))
    if done:
        changed()
    return out, done


# ---------------------------------------------------------------------- export and import

def export_text(template_id: str, fmt: str, version: int | None = None) -> tuple[str, str]:
    """(file name, document) of one version (default: the current one) as YAML or JSON. Importing the document again creates nothing new."""
    if fmt not in ("yaml", "json"):
        raise Invalid("The format is yaml or json.")
    with _conn() as conn:
        row = _template_row(conn, template_id)
        body = json.loads(_version_row(conn, template_id, version or row["current_version"])["body"])
        doc = {"name": row["name"], "description": row["description"], "policy": body}
    if fmt == "json":
        return f"{row['name']}.json", json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    return f"{row['name']}.yaml", yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, default_flow_style=False)


def _parse_document(text: str) -> tuple[str, str, dict[str, Any]]:
    if not isinstance(text, str) or not text.strip():
        raise Invalid("The document is empty.")
    if len(text) > IMPORT_MAX_CHARS:
        raise Invalid(f"The document is limited to {IMPORT_MAX_CHARS:,} characters.")
    try:
        doc = yaml.safe_load(text)  # JSON is YAML
    except yaml.YAMLError as e:
        raise Invalid(f"The document is not valid YAML or JSON: {str(e).splitlines()[0]}") from e
    if not isinstance(doc, dict):
        raise Invalid("The document must hold name, description and policy.")
    extra = sorted(set(doc) - {"name", "description", "policy"})
    if extra:
        raise Invalid(f"Unknown key: {', '.join(map(str, extra))}. A template document holds name, description and policy.")
    return _text(doc.get("name"), NAME_MAX, "name", True, True), _text(doc.get("description"), DESCRIPTION_MAX, "description"), canonical(doc.get("policy"), ("policy",))


def import_text(text: str, *, dry_run: bool, actor: str) -> dict[str, Any]:
    """Create or version a custom template by name from an exported document. `status` is created, updated (new version or new description) or unchanged;
    `diff` is what the import changes (against the defaults for a new template). With `dry_run` nothing is written."""
    name, description, canon = _parse_document(text)
    now = _now()
    with _conn(write=True) as conn:
        row = _by_name(conn, name)
        if row is None:
            status, diff, version = "created", plain.diff_bodies(plain.default_body(), canon), 1
            if not dry_run:
                row = _template_row(conn, _create(conn, name=name, description=description, body=canon, base_id=None, actor=actor, note="Imported", now=now))
        else:
            _editable(row)
            current = _current_body(conn, row)
            new_version, new_description = body_hash(current) != body_hash(canon), description != row["description"]
            status = "updated" if new_version or new_description else "unchanged"
            diff, version = plain.diff_bodies(current, canon), row["current_version"] + (1 if new_version else 0)
            if not dry_run:
                if new_version:
                    _insert_version(conn, row["id"], version, canon, "Imported", actor, now)
                if new_description:
                    conn.execute("update templates set description = ? where id = ?", (description, row["id"]))
        out = None if dry_run and row is None else _detail(conn, _template_row(conn, row["id"]))
    if status != "unchanged" and not dry_run:
        changed()
    return {"status": status, "dry_run": dry_run, "name": name, "version": version, "diff": diff, "template": out}


# ---------------------------------------------------------------------- assignments

def _assignment_out(row: Any) -> dict[str, Any]:
    return {"scope_kind": row["scope_kind"], "scope_id": row["scope_id"], "template_id": row["template_id"], "template_name": row["template_name"],
            "pinned_version": row["pinned_version"], "version": row["pinned_version"] or row["current_version"], "current_version": row["current_version"],
            "set_by": row["set_by"], "set_at": row["set_at"]}


_ASSIGNMENT_SQL = ("select a.*, t.name template_name, t.current_version from assignments a join templates t on t.id = a.template_id")


def _check_scope(scope_kind: str, scope_id: str) -> str:
    if scope_kind not in SCOPE_KINDS:
        raise Invalid(f"scope_kind is one of {', '.join(SCOPE_KINDS)}.")
    scope_id = _text(scope_id, SCOPE_ID_MAX, "scope id", True)
    if scope_kind == "workspace" and scope_id != WORKSPACE_SCOPE_ID:
        raise Invalid(f"The workspace scope id is '{WORKSPACE_SCOPE_ID}'.")
    return scope_id


def list_assignments(*, limit: int, offset: int) -> tuple[list[dict[str, Any]], int]:
    with _conn() as conn:
        total = conn.execute("select count(*) from assignments").fetchone()[0]
        rows = conn.execute(f"{_ASSIGNMENT_SQL} order by case a.scope_kind when 'workspace' then 0 when 'space' then 1 when 'agent' then 2 else 3 end, a.scope_id limit ? offset ?",
                            (limit, offset)).fetchall()
    return [_assignment_out(r) for r in rows], total


def set_assignment(*, scope_kind: str, scope_id: str, template_id: str, pinned_version: int | None, actor: str) -> tuple[dict[str, Any], bool]:
    """Point a scope at a template, following its latest version (`pinned_version` None) or fixed to one. Setting what is already set changes nothing."""
    scope_id = _check_scope(scope_kind, scope_id)
    now = _now()
    with _conn(write=True) as conn:
        template = _template_row(conn, template_id)
        if template["archived_at"]:
            raise Conflict("This template is archived and cannot be assigned.")
        if pinned_version is not None:
            _version_row(conn, template_id, pinned_version)
        cur = conn.execute("select * from assignments where scope_kind = ? and scope_id = ?", (scope_kind, scope_id)).fetchone()
        done = cur is None or cur["template_id"] != template_id or cur["pinned_version"] != pinned_version
        if done:
            conn.execute("insert into assignments (scope_kind, scope_id, template_id, pinned_version, set_by, set_at) values (?, ?, ?, ?, ?, ?) "
                         "on conflict (scope_kind, scope_id) do update set template_id = excluded.template_id, pinned_version = excluded.pinned_version, "
                         "set_by = excluded.set_by, set_at = excluded.set_at", (scope_kind, scope_id, template_id, pinned_version, actor, now))
        out = _assignment_out(conn.execute(f"{_ASSIGNMENT_SQL} where a.scope_kind = ? and a.scope_id = ?", (scope_kind, scope_id)).fetchone())
    if done:
        changed()
    return out, done


def delete_assignment(scope_kind: str, scope_id: str) -> bool:
    """Remove a scope's own assignment so it follows the next scope up. True when there was one."""
    scope_id = _check_scope(scope_kind, scope_id)
    with _conn(write=True) as conn:
        removed = conn.execute("delete from assignments where scope_kind = ? and scope_id = ?", (scope_kind, scope_id)).rowcount > 0
    if removed:
        changed()
    return removed


def resolve_rows(pairs: list[tuple[str, str]]) -> tuple[list[dict[str, Any] | None], dict[str, Any]]:
    """For `effective.py`: the assignment of each (scope kind, scope id) pair, None where there is none, and the default policy, all from one connection.
    An entry is {template_id, template_name, version, pinned_version, body}."""
    with _conn() as conn:
        def entry(template_id: str, name: str, current_version: int, pinned: int | None) -> dict[str, Any]:
            version = pinned or current_version
            return {"template_id": template_id, "template_name": name, "version": version, "pinned_version": pinned,
                    "body": json.loads(_version_row(conn, template_id, version)["body"])}
        found: list[dict[str, Any] | None] = []
        for kind, sid in pairs:
            a = conn.execute(f"{_ASSIGNMENT_SQL} where a.scope_kind = ? and a.scope_id = ?", (kind, sid)).fetchone()
            found.append(entry(a["template_id"], a["template_name"], a["current_version"], a["pinned_version"]) if a else None)
        default = _template_row(conn, DEFAULT_TEMPLATE_ID)
        return found, entry(default["id"], default["name"], default["current_version"], None)


# ---------------------------------------------------------------------- asset promotion (app/env/assets.py)

def promotable() -> list[dict[str, Any]]:
    """Custom templates (not archived) as [{name, updated_at}]; built-ins exist in every environment already."""
    with _conn() as conn:
        rows = conn.execute("select t.name, v.created_at updated_at from templates t join template_versions v on v.template_id = t.id and v.version = t.current_version "
                            "where t.builtin = 0 and t.archived_at is null order by t.name").fetchall()
    return [dict(r) for r in rows]


def export_versions(name: str) -> dict[str, Any] | None:
    """{description, versions: [{version, note, body}]} of a custom template with its whole history, None when there is none."""
    with _conn() as conn:
        row = _by_name(conn, name)
        if row is None or row["builtin"] or row["archived_at"]:
            return None
        versions = conn.execute("select version, note, body from template_versions where template_id = ? order by version", (row["id"],)).fetchall()
        return {"description": row["description"], "versions": [{"version": v["version"], "note": v["note"], "body": json.loads(v["body"])} for v in versions]}


def apply_versions(name: str, description: str, versions: list[dict[str, Any]], *, actor: str, restoring: bool = False) -> None:
    """Make a custom template hold this history (versions 1..n, already validated). Versions the template has must match in content; versions it lacks are
    appended; a template that is ahead is left as it is. With `restoring` (undo of a promotion) a template whose newest body differs from the
    history's newest gets that body as a new version, since versions are never removed. An archived template of the name comes back."""
    now = _now()
    with _conn(write=True) as conn:
        row = _by_name(conn, name)
        if row is not None and row["builtin"]:
            raise Conflict(f"'{name}' is a built-in template and cannot be replaced.")
        if row is None:
            tid = _create(conn, name=name, description=description, body=versions[0]["body"], base_id=None, actor=actor, note=versions[0]["note"], now=now)
            stored = 1
        else:
            tid = row["id"]
            stored = row["current_version"]
            for v in versions[:stored]:
                if _version_row(conn, tid, v["version"])["hash"] != body_hash(v["body"]):
                    raise Conflict(f"'{name}' has diverged: version {v['version']} has other content here, and a version is never rewritten.")
            if row["archived_at"]:
                conn.execute("update templates set archived_at = null where id = ?", (tid,))
            if row["description"] != description:
                conn.execute("update templates set description = ? where id = ?", (description, tid))
        for v in versions[stored:]:
            _insert_version(conn, tid, v["version"], v["body"], v["note"], actor, now)
        newest = max(stored, versions[-1]["version"])
        if restoring and body_hash(json.loads(_version_row(conn, tid, newest)["body"])) != body_hash(versions[-1]["body"]):
            _insert_version(conn, tid, newest + 1, versions[-1]["body"], "Undo of a promotion", actor, now)
    changed()


def retire(name: str) -> None:
    """Archive the custom template of this name if there is one (undo of a promotion that created it)."""
    with _conn() as conn:
        row = _by_name(conn, name)
    if row is not None and not row["builtin"] and row["archived_at"] is None:
        archive(row["id"])


def template_id_by_name(name: str) -> str | None:
    with _conn() as conn:
        row = _by_name(conn, name)
    return row["id"] if row is not None and row["archived_at"] is None else None
