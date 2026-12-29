# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Audit entries for statements the SQL endpoints run on behalf of the Vyx assistant (Query History source `Vyx`)."""
import logging
from typing import Any

from app.ai import sqlkit
from app.brand import AI_NAME, AI_SLUG
from app.routers.settings import audit

log = logging.getLogger(__name__)


def audit_assistant_run(p: dict[str, Any], source: str, statement: str, engine: str | None, outcome: str, statement_id: str | None = None) -> None:
    """Records the statement kinds and the history id of a run, never the text or any rows. Runs from other sources are ignored."""
    if source != AI_NAME:
        return
    try:
        c = sqlkit.classify(statement, engine)
        details = {"engine": engine, "kinds": sorted({s.kind for s in c.statements}), "statements": len(c.statements), "write": c.write, "statement_id": statement_id}
        audit(p, f"{AI_SLUG}.editor.run", "vyx_editor", statement_id, None, details, outcome)
    except Exception:  # noqa: BLE001 - auditing must never fail a run
        log.exception("could not audit a Vyx editor run")
