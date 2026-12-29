# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

from sqlalchemy.exc import NoSuchTableError


class IngestError(Exception):
    """A failure the user can act on. The message is shown as is."""


class NotFound(IngestError):
    pass


class Conflict(IngestError):
    pass


class Cancelled(Exception):
    """The run was canceled while it waited for a retry, between two batches of a database run, or after an attempt that failed."""


PARTIAL_NOTE = "Part of this run's data may already be in the target, so it was not repeated automatically. Check the target before running again."


class PartialLoad(IngestError):
    """The target may hold part of this run's data (a table loaded before another failed, or a statement failed outside a transaction),
    so repeating the run could load rows twice. Never retried automatically."""


def first_line(e: BaseException) -> str:
    """The line of an error that says what went wrong (the last: the ones that wrap another error put the cause at the end), cut to 300 characters."""
    if isinstance(e, NoSuchTableError):  # SQLAlchemy's message is the bare table name
        return f"the table '{e}' does not exist in the source (it was renamed or dropped)"
    return (str(e).strip().splitlines() or [type(e).__name__])[-1][:300]
