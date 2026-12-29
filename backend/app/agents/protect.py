# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Sealing helpers of the agents area: who owns a record, seal on write, open on read without ever raising for a reader who may not see the content.

A person's runs, conversations and traces are sealed for `user_subject(owner_id)`; evaluation sets, rows and results belong to the workspace
(`WORKSPACE_SUBJECT`). Metadata (ids, agent, version, source, status, timings, tokens, cost, step kind and tool name) is never sealed.
"""
import json
import logging
from typing import Any

from app import aiprotect
from app.stores import settings as settings_store

log = logging.getLogger(__name__)
UNREADABLE = (aiprotect.Locked, aiprotect.Erased, aiprotect.Corrupt)
LENIENT = (aiprotect.AiProtectError,)
WORKSPACE = aiprotect.WORKSPACE_SUBJECT


def owner_id_of(username: str | None, cache: dict[str, str] | None = None) -> str:
    """The principal id behind a stored username. A username nobody holds any more (renamed, deleted) belongs to the workspace owner, like every legacy row."""
    key = username or ""
    if cache is not None and key in cache:
        return cache[key]
    person = settings_store.principal_by_username(key) if key else None
    oid = person["id"] if person else settings_store.owner()["id"]
    if cache is not None:
        cache[key] = oid
    return oid


def principal_owner_id(principal: dict[str, Any]) -> str:
    """Whose subject the content of a run started by `principal` is sealed for: a service principal or API token acts as the principal it resolved to."""
    return principal.get("id") or owner_id_of(principal.get("username"))


def subject_of(owner_id: str) -> str:
    return aiprotect.user_subject(owner_id)


def seal_text(value: str | None, *, subject: str, label: str) -> str | None:
    """The token for `value`, or `value` itself when the workspace turned sealing off. Raises when it cannot be sealed: the caller must not write the value then."""
    if value is None or value == "" or not aiprotect.sealing_enabled():
        return value
    return aiprotect.seal(value, subject=subject, label=label)


def seal_json(value: Any, *, subject: str, label: str) -> str | None:
    """`value` as JSON text, sealed (None stays None)."""
    if value is None:
        return None
    return seal_text(json.dumps(value, default=str), subject=subject, label=label)


class Reader:
    """Opens the sealed fields of the records of one subject for the current caller. The first refusal is remembered: a caller who may not open one value of a
    subject may not open any of it (the decision depends on the subject and the request only), so the rest are not even tried."""

    def __init__(self, subject: str, *, locked: bool = False, lenient: bool = False) -> None:
        """`locked=True` for a caller known not to own the subject (list endpoints): sealed values are not even tried and come back as None. `lenient=True` (lists)
        also withholds what cannot be opened for any other protection reason (a key missing after a restore without the recovery bundle, a damaged token), so one
        unreadable record never fails a page; opening one record (not lenient) lets those errors through as their structured answer."""
        self.subject = subject
        self.locked = locked
        self.lenient = lenient
        self.refused = False  # a sealed value was withheld: the record shows `content_locked: true`

    def text(self, value: str | None, label: str) -> str | None:
        if value is None or value == "":
            return value
        if not aiprotect.is_sealed(value):
            return value  # legacy plaintext, or written while sealing was off
        if not self.locked:
            try:
                return aiprotect.open(value, subject=self.subject, label=label)
            except LENIENT if self.lenient else UNREADABLE:
                self.locked = True
        self.refused = True
        return None

    def json(self, value: str | None, label: str, default: Any = None) -> Any:
        if value is None or value == "":
            return default
        if not aiprotect.is_sealed(value):
            return json.loads(value)
        text = self.text(value, label)
        return json.loads(text) if text else default
