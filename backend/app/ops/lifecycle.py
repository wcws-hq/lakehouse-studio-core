# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Starts the operations background workers; called once from the app's lifespan."""
from app import diagnostics
from app.ops import accesslog, auditchain, backups, health, lineage_retention, trash_retention, tracing, webhooks


def start() -> None:
    accesslog.install()  # words typed into the AI history searches never reach the access log
    tracing.configure_logging()
    health.start()
    diagnostics.start()  # the writer, the alert and retention worker and the exception hooks (app/diagnostics/hooks.py)
    auditchain.start()
    webhooks.start()
    backups.on_start()  # a restore leaves a marker the restored environment records in its own audit log
    backups.start_scheduler()
    from app.ai.governance import purge  # local: the governance package reads the AI stores
    purge.start_scheduler()  # the daily retention purge of AI content (app/ai/governance/purge.py)
    trash_retention.start()  # the workspace Trash is emptied of items older than 30 days
    lineage_retention.start()  # lineage events older than a year are removed (`system.access.table_lineage`)
