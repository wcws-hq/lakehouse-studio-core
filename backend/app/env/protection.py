# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Protection rules of an environment, enforced by the instance on every API request (after authentication).

* read-only: mutating verbs are refused (403, code `environment_read_only`) except an allow-list of endpoints that only read or that
  touch per-user state (listed in READ_ONLY_ALLOWED, extendable per environment in `readonly_allow`). Statements sent to the SQL
  endpoints are classified instead of matched by path: reads pass, DDL and DML are refused. Code that runs SQL without a request
  (jobs, alerts, kernels) is stopped one layer down, in the governed engine, with the same message.
* deploy freeze: endpoints that deploy or redefine workloads are refused (403, code `deploy_freeze`).
* destructive confirmation (`require_confirm`): deletes, stopping compute and DROP/TRUNCATE/DELETE statements need the header
  `X-Lakehouse-Confirm: <environment name>`; without it the answer is 428 (code `confirmation_required`) and the UI asks the user
  to type the name.
"""
import json
import re
from typing import Any

from starlette.responses import JSONResponse

from app.auth import scopes
from app.env import runtime, sqlguard

READ_ONLY_ALLOWED = tuple(re.compile(p) for p in (
    r"^/api/sql/execute$",
    r"^/api/warehouses/[^/]+/execute$",
    r"^/api/environment/",
    r"^/api/dashboards/query$",
    r"^/api/dashboards/[^/]+/datasets/[^/]+/run$",
    r"^/api/dashboards/[^/]+/insights$",
    r"^/api/prep/(analyze|distinct|preview|sql)$",
    r"^/api/catalog/(describe|recents)$",
    r"^/api/policies/(compute/(build|evaluate|validate)|data/preview|models/check)$",
    r"^/api/jobs/(schedule/preview|file-arrival/check)$",
    r"^/api/vyx/editor/(classify|turn|chats(/[^/]+)?)$",
    r"^/api/vyx/spaces/[^/]+/(chat|run|view)$",
    r"^/api/vyx/messages/[^/]+/(feedback|review)$",
    r"^/api/playground/conversations(/[^/]+/send)?$",
    r"^/api/gateway/models/[^/]+/query$",
    r"^/api/serving/[^/]+/invocations$",
    r"^/api/features/(online|historical)$",
    r"^/api/vector/indexes/[^/]+/query$",
    r"^/api/notifications(/(read-all|settings|test|\d+(/read)?|push/subscriptions(/[^/]+)?))?$",
    r"^/api/learn/",
    r"^/api/ml-feedback$",
    r"^/api/settings/tokens$",
    r"^/api/(dbt/runs|jobs/runs|serverless/runs|evals/runs)/[^/]+/(cancel|stop)$",
    r"^/api/export/(query|rows|jobs/[^/]+/cancel)$",
    r"^/api/sharing/delta/",
    r"^/api/secrets/use$",
    r"^/api/kernel/(volumes/(list|read|stat)|tables/read)$",  # a notebook's reads of volume files and table rows; its writes, deletes and mkdirs stay refused here
    r"^/api/backups(/[^/]+/verify)?$",  # a backup only reads the environment; it writes to the control directory
    r"^/api/diagnostics/(client-events|reports|me/preferences)$",  # error events, problem reports and a person's own opt-out: they write to the diagnostics store, never to the workspace's data
    r"^/api/onboarding/(tour|ask-admin|selftest)$",  # a person's own tour state, a question to the admins and the read-mostly self-test (its job probe skips itself here): none of them changes workspace data
))
READ_ONLY_ALLOWED += (scopes.MLFLOW_READ_POSTS,)  # MLflow searches are POSTs of the tracking API (app.ml.gateway) that only read
_SQL_PATHS = (re.compile(r"^/api/sql/execute$"), re.compile(r"^/api/warehouses/[^/]+/execute$"), re.compile(r"^/api/export/query$"))

DEPLOY_PATTERNS = tuple((m, re.compile(p)) for m, p in (
    ("POST", r"^/api/apps/[^/]+/deploy$"),
    ("POST", r"^/api/git/repos/[^/]+/(pull|merge|checkout)$"),
    ("POST", r"^/api/webhooks/git/"),
    ("POST", r"^/api/dashboards/[^/]+/publish$"),
    ("DELETE", r"^/api/dashboards/[^/]+/publish$"),
    ("POST", r"^/api/dashboards/[^/]+/schedules$"),
    ("PATCH", r"^/api/dashboards/[^/]+/schedules/[^/]+$"),
    ("DELETE", r"^/api/dashboards/[^/]+/schedules/[^/]+$"),
    ("POST", r"^/api/models/[^/]+/versions/[^/]+/stage$"),
    ("POST", r"^/api/(2\.0|3\.0)/mlflow/model-versions/transition-stage$"),
    ("POST", r"^/api/serving$"),
    ("POST", r"^/api/jobs$"),
    ("PUT", r"^/api/jobs/[^/]+$"),
    ("PATCH", r"^/api/jobs/[^/]+$"),
    ("DELETE", r"^/api/jobs/[^/]+$"),
))

_NOUNS = {"jobs": "job", "dashboards": "dashboard", "queries": "query", "alerts": "alert", "warehouses": "warehouse",
          "catalog": "catalog object", "delta": "Delta table", "serving": "serving endpoint", "models": "model", "apps": "app",
          "ingestion": "ingestion pipeline", "vector": "vector index", "vyx": "Vyx space", "experiments": "experiment",
          "serverless": "serverless resource", "clouds": "cloud connection", "workspace": "workspace item", "prep": "prep flow",
          "git": "repository", "skills": "skill", "agents": "agent", "evals": "evaluation", "mcp": "MCP server", "uc": "Unity Catalog object",
          "lakebase": "Managed PostgreSQL item", "2.0": "MLflow object", "3.0": "MLflow object"}  # the last two: the tracking API's /api/2.0/mlflow and /api/3.0/mlflow
_NO_CONFIRM_DELETE = re.compile(r"^/api/(notifications|settings/tokens|auth)(/|$)")
_STOP_PATTERNS = tuple((re.compile(p), label) for p, label in (
    (r"^/api/warehouses/[^/]+/stop$", "Stop warehouse"),
    (r"^/api/engines/[^/]+/stop$", "Stop engine"),
    (r"^/api/serving/[^/]+/stop$", "Stop serving endpoint"),
    (r"^/api/serverless/clusters/[^/]+/(stop|down)$", "Stop serverless cluster"),
    (r"^/api/delta/table/.+/vacuum$", "Vacuum Delta table"),
    (r"^/api/(uc|gateway|features/server)/stop$", "Stop service"),
))


def _json(status: int, detail: str, code: str, **extra: Any) -> JSONResponse:
    return JSONResponse({"detail": detail, "code": code, **extra}, status_code=status)


def destructive_label(method: str, path: str) -> str | None:
    if method == "DELETE" and not _NO_CONFIRM_DELETE.match(path):
        parts = [p for p in path.split("/") if p]
        noun = _NOUNS.get(parts[1], parts[1].rstrip("s")) if len(parts) > 1 else "item"
        return f"Delete {noun}"
    if method == "POST":
        for pattern, label in _STOP_PATTERNS:
            if pattern.match(path):
                return label
    return None


def _confirmed(headers: dict[str, str], env: dict[str, Any]) -> bool:
    given = headers.get("x-lakehouse-confirm", "").strip().lower()
    return bool(given) and given in (env["name"].lower(), env["slug"])


async def _read_body(receive: Any) -> bytes:
    chunks: list[bytes] = []
    while True:
        message = await receive()
        if message["type"] != "http.request":
            continue
        chunks.append(message.get("body", b""))
        if not message.get("more_body"):
            return b"".join(chunks)


class EnvGuardMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        method = scope.get("method", "GET")
        path = scope.get("path", "")
        if scope["type"] != "http" or method in ("GET", "HEAD", "OPTIONS") or not path.startswith("/api/"):
            return await self.app(scope, receive, send)
        env = runtime.current()
        token_ro = not scopes.sql_write_allowed()  # the request was made with an API token that lacks sql.write
        if env is None and not token_ro:
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}

        is_sql = method == "POST" and any(p.match(path) for p in _SQL_PATHS)
        statement = ""
        if is_sql:
            body = await _read_body(receive)
            try:
                statement = str(json.loads(body or b"{}").get("statement") or "")
            except (ValueError, AttributeError):
                statement = ""
            replayed = False
            upstream_receive = receive  # `receive` is rebound below; the replay must keep reading from the original channel

            async def receive_again() -> dict[str, Any]:
                nonlocal replayed
                if not replayed:
                    replayed = True
                    return {"type": "http.request", "body": body, "more_body": False}
                return await upstream_receive()

            receive = receive_again

        if is_sql and token_ro and not (env and env["read_only"]):
            reason = runtime.sql_block_reason(statement)
            if reason:
                return await _json(403, reason, "token_scope", needs=["sql.write"])(scope, receive, send)
        if env is None:
            return await self.app(scope, receive, send)

        if env["read_only"]:
            allowed = any(p.match(path) for p in READ_ONLY_ALLOWED) or any(path.startswith(p) for p in env["readonly_allow"])
            if not allowed:
                reason = runtime.write_block_reason("this change")
                return await _json(403, reason or "read-only", "environment_read_only")(scope, receive, send)
            if is_sql:
                reason = runtime.sql_block_reason(statement)
                if reason:
                    return await _json(403, reason, "environment_read_only")(scope, receive, send)
        if env["deploy_freeze"] and any(m == method and p.match(path) for m, p in DEPLOY_PATTERNS):
            reason = runtime.deploy_block_reason("this change")
            return await _json(403, reason or "frozen", "deploy_freeze")(scope, receive, send)
        if env["require_confirm"]:
            label = sqlguard.destructive_label(statement) if is_sql else destructive_label(method, path)
            if label and not _confirmed(headers, env):
                return await _json(428, f"{label} in {env['name']} needs confirmation: type the environment name to continue.",
                                   "confirmation_required", environment=env["name"], action=label)(scope, receive, send)
        await self.app(scope, receive, send)
