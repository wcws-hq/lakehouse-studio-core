# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The events users can subscribe to and the channels they can receive them on.

`kind` is the severity: success, info, warning or failure. A payload may override it (an ingestion run that failed raises
`ingestion.finished` with kind "failure"). The browser shows it as the toast's color and icon.
"""
from typing import Any

CHANNELS: dict[str, str] = {
    "in_app": "In-app notification center",
    "email": "Email",
    "webhook": "My Apprise destinations",
    "push": "Browser push",
}

EVENTS: dict[str, dict[str, Any]] = {
    "job.failed": {"label": "Job failed", "description": "A run of one of your jobs failed.", "kind": "failure", "default": ["in_app"]},
    "job.succeeded": {"label": "Job succeeded", "description": "A run of one of your jobs finished successfully.", "kind": "success", "default": []},
    "alert.triggered": {"label": "Alert triggered", "description": "One of your SQL alerts changed to Triggered or Error, or went back to OK when it is set to tell you.", "kind": "warning", "default": ["in_app"]},
    "dashboard.published": {"label": "Dashboard published", "description": "A dashboard you were chosen as a viewer of was published.", "kind": "info", "default": ["in_app"]},
    "dashboard.refreshed": {"label": "Dashboard refreshed", "description": "A dashboard you were chosen as a viewer of was refreshed.", "kind": "info", "default": ["in_app"]},
    "model_endpoint.error": {"label": "Model endpoint error", "description": "A serving endpoint you created failed to start or returned errors.", "kind": "failure", "default": ["in_app"]},
    "ingestion.finished": {"label": "Ingestion run finished", "description": "A run of one of your ingestion pipelines finished or failed.", "kind": "success", "default": ["in_app"]},
    "ingestion.retrying": {"label": "Ingestion run will retry", "description": "A failed attempt of a pipeline that is set to notify on each retry is about to be retried.", "kind": "warning", "default": ["in_app"]},
    "dbt.finished": {"label": "dbt run finished", "description": "A dbt run you started from the dbt page finished or failed.", "kind": "success", "default": ["in_app"]},
    "index.finished": {"label": "Search index build finished", "description": "A vector search index finished building or failed to build.", "kind": "success", "default": ["in_app"]},
    "graph.refreshed": {"label": "Knowledge graph refreshed", "description": "A knowledge graph refresh you started finished or failed.", "kind": "success", "default": ["in_app"]},
    "serverless.started": {"label": "Serverless worker started", "description": "A serverless cluster you started is up and ready for runs.", "kind": "success", "default": ["in_app"]},
    "platform.health": {"label": "Platform health alert", "description": "A platform health rule on the Operations page started or stopped firing (errors, latency, disk, services, backups).", "kind": "warning", "default": ["in_app"]},
    "git.push": {"label": "Git push received", "description": "A push webhook arrived for one of your Git folders.", "kind": "info", "default": []},
    "quality.failed": {"label": "Data quality check failed", "description": "An expectation suite on a table you own failed.", "kind": "failure", "default": ["in_app"]},
    "contract.broken": {"label": "Data contract broken", "description": "A table you own no longer matches its data contract.", "kind": "failure", "default": ["in_app"]},
    "anomaly.detected": {"label": "Data anomaly detected", "description": "A monitored metric of a table you own moved outside its usual range.", "kind": "warning", "default": ["in_app"]},
    "pii.found": {"label": "Sensitive data found", "description": "A scan found personal data in a table you own.", "kind": "warning", "default": ["in_app"]},
    "maintenance.finished": {"label": "Delta maintenance finished", "description": "A scheduled OPTIMIZE or VACUUM of a table you own finished or failed.", "kind": "success", "default": ["in_app"]},
    "quota.exceeded": {"label": "Quota reached", "description": "One of your usage limits (queries, SQL time, exports, AI) stopped a request of yours.", "kind": "warning", "default": ["in_app"]},
    "backup.finished": {"label": "Backup finished", "description": "A backup of this environment finished successfully.", "kind": "success", "default": []},
    "backup.failed": {"label": "Backup failed", "description": "A backup of this environment failed.", "kind": "failure", "default": ["in_app"]},
    "docintel.completed": {"label": "Document processed", "description": "A document you submitted to Document Intelligence was processed.", "kind": "success", "default": []},
    "docintel.review_needed": {"label": "Document needs review", "description": "A document you submitted to Document Intelligence was sent to a review queue.", "kind": "warning", "default": ["in_app"]},
    "docintel.failed": {"label": "Document processing failed", "description": "Document Intelligence could not process a document you submitted.", "kind": "failure", "default": ["in_app"]},
    "docintel.decision": {"label": "Document decision", "description": "A Document Intelligence policy decided what happens to a document. Sent to outbound webhooks that subscribe to it, and to people a policy notifies.", "kind": "info", "default": ["in_app"]},
    "lakebase.backup.finished": {"label": "Managed PostgreSQL backup finished", "description": "A backup of a managed PostgreSQL instance finished successfully.", "kind": "success", "default": []},
    "lakebase.backup.failed": {"label": "Managed PostgreSQL backup failed", "description": "A backup of a managed PostgreSQL instance failed after its retries, or its WAL archiving stopped working.", "kind": "failure", "default": ["in_app"]},
    "ai.retention.purge": {"label": "AI retention purge", "description": "The scheduled or manual purge of AI content older than the retention days of the governance policy finished. Counts only, never content.", "kind": "success", "default": ["in_app"]},
    "ai.guard.blocked": {"label": "AI calls blocked by policy", "description": "The AI governance policy blocked or refused model calls. Sent as one summary at most every 10 minutes for each policy, with the count.", "kind": "warning", "default": ["in_app"]},
    "ai.guard.leak_flagged": {"label": "Secret or card number in an AI answer", "description": "An AI answer held a secret or a card number. Sent as one summary at most every 10 minutes for each policy, with the count.", "kind": "warning", "default": ["in_app"]},
    "lakebase.restore.finished": {"label": "Managed PostgreSQL restore finished", "description": "A restore that creates a new Managed PostgreSQL instance finished or failed.", "kind": "success", "default": ["in_app"]},
    "diagnostics.issue.new": {"label": "New error in Diagnostics", "description": "An error that has never been seen before was recorded. Sent to people who manage diagnostics.", "kind": "failure", "default": ["in_app"]},
    "diagnostics.issue.regressed": {"label": "Resolved error came back", "description": "An error marked resolved happened again. Sent to people who manage diagnostics.", "kind": "failure", "default": ["in_app"]},
    "diagnostics.error_spike": {"label": "Error rate spike", "description": "The number of errors per minute passed the limit set in Diagnostics settings.", "kind": "failure", "default": ["in_app"]},
    "diagnostics.background_streak": {"label": "Background work keeps failing", "description": "A job, pipeline or other background task failed several times in a row.", "kind": "failure", "default": ["in_app"]},
    "diagnostics.sidecar_crash": {"label": "Managed service failed", "description": "A managed service such as MLflow, LiteLLM, Feast, serving or PostgreSQL crashed or restarted.", "kind": "failure", "default": ["in_app"]},
    "diagnostics.digest": {"label": "Diagnostics digest", "description": "Several Diagnostics alerts collected into one message, when the digest option is on.", "kind": "warning", "default": ["in_app"]},
    "access_request.created": {"label": "Access request received", "description": "Someone asked for access through the public request form. Sent to account admins and anyone who holds the access_requests.read permission; carries the name and company, never the email address.", "kind": "info", "default": ["in_app"]},
    "onboarding.help": {"label": "Setup help requested", "description": "Someone asked an admin to finish a setup step that needs more access than they have. Sent to people who manage the setup companion; carries the step name and the person's note.", "kind": "info", "default": ["in_app"]},
}


def default_prefs() -> dict[str, list[str]]:
    return {k: list(v["default"]) for k, v in EVENTS.items()}
