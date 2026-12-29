# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The `error` field of a row.

A document that cannot be processed does not fail the query: its result is `{"error": {"code", "message", "retryable", "details"}}`. The codes are the stable codes of
Document Intelligence (`app.docintel.errors.CODES`: `not_found`, `unsupported_type`, `corrupt_file`, `parse_failed`, `model_failed`, `quota_exceeded`, ...) plus these, which only
exist inside SQL:

* `timeout`          the document took longer than `timeout_seconds` (retryable)
* `statement_limit`  the statement already made the most calls the workspace allows (Settings, Document Intelligence: most calls per SQL statement)
* `cancelled`        the statement was cancelled before this row ran
* `skipped`          an earlier row of this statement showed that every row would fail the same way (`quota_exceeded`, `external_model_blocked`): no call was made
"""
from typing import Any

SQL_CODES = ("timeout", "statement_limit", "cancelled", "skipped")
TRANSIENT = frozenset({"fetch_failed", "model_unavailable", "model_failed", "model_output_invalid", "interrupted"})  # retried within a call; a timeout is not (the next attempt would wait as long)
STOPS_STATEMENT = frozenset({"quota_exceeded", "external_model_blocked"})  # every later row would fail the same way


def make(code: str, message: str, *, retryable: bool = False, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"code": code, "message": message, "retryable": retryable, "details": details or {}}


def from_exception(e: BaseException) -> dict[str, Any]:
    """Any exception raised while processing one row as an error record."""
    import asyncio

    from app.docintel.errors import wrap
    from app.docintel.interfaces import Cancelled

    if isinstance(e, (Cancelled, asyncio.CancelledError)):
        return make("cancelled", "The statement was cancelled")
    if isinstance(e, TimeoutError):
        return make("timeout", "The document took longer than the time limit of this call", retryable=True)
    return wrap(e).record()
