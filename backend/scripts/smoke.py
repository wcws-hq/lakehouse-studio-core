#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression smoke test for a running Lakehouse Studio. Standard library only; exits non-zero when any check fails.

    python scripts/smoke.py                                    # API :8000, web :3000, environment from --env (default: the default one)
    python scripts/smoke.py --api http://localhost:8000 --web http://localhost:3000 --env qa
    python scripts/smoke.py --only contract,get-sweep          # a subset of the checks below
    python scripts/smoke.py --list                             # print the check names

Checks (the NO DEAD CODE, NO BAD ROUTES policy; all of them read the source tree next to this script, so run it from a checkout):

  health        the proxy and the selected environment answer /api/health
  contract      curated endpoints return 200 with the documented JSON shape
  get-sweep     every GET route of the OpenAPI document that needs no path parameter and no required query parameter answers without a 5xx (streams, which never end, are skipped)
  api-wiring    every API call the frontend makes (api(), fetch, EventSource, useFetch, wrapper helpers) hits a route that exists with that
                method, and every backend route is called by the frontend or is listed in ALLOWED_UNCALLED with the reason it stays
  page-wiring   every internal link (href, router.push, redirect, nav.ts) points at an existing page, and every page is linked somewhere
                or is listed in ALLOWED_UNLINKED
  pages         every page the Next.js app serves answers 200 (dynamic routes use ids read from the API; routes with no sample are reported)
  help          the Help center serves every docs/*.md with a title, search finds known words, a slug cannot leave docs/, and every link in a
                document and every <LearnMore doc anchor> in the frontend lands on an existing document, heading or page
  shortcuts     every shortcut of components/help/shortcuts.ts names a source file that contains the cited code
  licensing     GET /api/about serves the fixed license documents, answers 404 for an unknown name and refuses a path traversal name
  env-docs      every LAKEHOUSE_* variable named in backend/app, sdk (outside tests) and scripts is listed in docs/deploy.md
  secrets       (writes, run it by name) a secret referenced from a real job run is resolved at run time and never appears in logs, API or audit rows

The environment is chosen the way the browser does it: the `ls-env` cookie (--env). Nothing is created or changed: every request is a GET, except the `secrets`
check, which writes and deletes its own data and runs only when named (--only secrets).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"
FRONTEND_SRC = REPO / "frontend" / "src"
CONTROL_API = BACKEND / "app" / "env" / "control_api.py"
ACCOUNT_ROUTES = [BACKEND / "app" / "routers" / "account.py", *sorted((BACKEND / "app" / "account").glob("api_*.py"))]  # control plane, prefix /api/account
RESTORE_API = BACKEND / "app" / "env" / "restore_api.py"  # control plane, full paths under /api/environments
IP_ACCESS_API = BACKEND / "app" / "account" / "api_ip_access.py"  # control plane, the Databricks IP Access Lists API under /api/2.0/ip-access-lists

# Backend routes the frontend never calls, kept on purpose: the reason is the contract.
ALLOWED_UNCALLED: dict[tuple[str, str], str] = {
    ("GET", "/api/lakebase/{instance}/security"): "the role user SQL runs as and the secret rotation state, for administrators on the command line and in the operations runbook (docs/operations.md); the Managed PostgreSQL page does not show it",
    ("POST", "/api/lakebase/{instance}/security/sandbox"): "prepares the SQL role again; an operator step in the operations runbook, not a page action",
    ("POST", "/api/lakebase/{instance}/security/rotate"): "replaces the secrets user SQL could have read; run by the application at start and by an operator from the runbook (docs/operations.md), confirmed by typing the instance name",
    ("GET", "/api/secrets/{secret_id}"): "metadata of one secret for scripts, the SDK and the CLI; the settings page lists secrets instead",
    ("POST", "/api/secrets/use"): "called by the notebook and job kernel's secrets.get() helper (app/kernel/worker.py), authenticated by the kernel credential",
    ("POST", "/api/sql/function-callback"): "called by the dbt plugin (app/docintel/sqlfuncs/dbt_plugin.py) inside a dbt run for the document functions of a model, authenticated by the credential minted for the run",
    ("POST", "/api/settings/tokens/{tid}/rotate"): "called by the shared token manager (components/admin/tokens), which gets the collection path as a prop and builds `<path>/<id>/rotate`",
    ("PATCH", "/api/account/service-principals/{pid}/tokens/{tid}"): "called by the shared token manager (components/admin/tokens) from the account console, which gets the collection path as a prop",
    ("POST", "/api/account/service-principals/{pid}/tokens/{tid}/rotate"): "called by the shared token manager (components/admin/tokens) from the account console, which gets the collection path as a prop",
    ("DELETE", "/api/account/service-principals/{pid}/tokens/{tid}"): "called by the shared token manager (components/admin/tokens) from the account console, which gets the collection path as a prop",
    ("GET", "/api/diagnostics/client-config"): "called by lib/diagnostics/config.ts with the API base kept in a variable (the telemetry never goes through api(), so a failing diagnostics call cannot toast or report itself)",
    ("POST", "/api/diagnostics/client-events"): "called by lib/diagnostics/transport.ts (fetch with keepalive and sendBeacon) with the API base kept in a variable",
    ("GET", "/api/diagnostics/overview"): "called by components/ops/diagnostics/OverviewTab.tsx through useDx with a query string built by qs()",
    ("GET", "/api/diagnostics/activity"): "called by components/ops/diagnostics/ActivityTab.tsx through useDx with a query string built by qs()",
    ("GET", "/api/diagnostics/users/{user_id}/timeline"): "called by components/ops/diagnostics/UserDetailPage.tsx through useDx with a query string built by qs()",
    ("GET", "/api/openapi.json"): "FastAPI schema",
    ("GET", "/api/docs"): "FastAPI Swagger UI",
    ("GET", "/api/redoc"): "FastAPI ReDoc",
    ("GET", "/api/docs/oauth2-redirect"): "FastAPI Swagger UI",
    ("GET", "/api/health"): "liveness probe used by the launcher, tests and this script",
    ("GET", "/api/auth/oidc/callback"): "browser redirect target of the identity provider",
    ("POST", "/api/auth/saml/{cid}/acs"): "SAML assertion consumer service, the identity provider's browser posts the signed response here",
    ("GET", "/api/auth/saml/{cid}/slo"): "SAML single logout endpoint, a browser redirect from the identity provider",
    ("POST", "/api/auth/saml/{cid}/slo"): "SAML single logout endpoint, a browser form post from the identity provider",
    ("GET", "/api/auth/saml/{cid}/metadata"): "service provider metadata read by identity providers; the admin page builds the URL from the connection (Copy and Download)",
    ("GET", "/api/auth/branding/logo"): "loaded by the sign-in pages as an image; the address (with its version) comes from the branding object of GET /api/auth/status",
    ("POST", "/api/webhooks/git/{provider}/{repo_id}"): "called by GitHub, GitLab and Bitbucket",
    ("GET", "/api/sharing/delta/files/{signed}"): "Delta Sharing protocol endpoint, called by recipients' delta-sharing clients (the UI only tests it through POST /api/sharing/recipients/{recipient_id}/test)",
    ("GET", "/api/sharing/delta/shares"): "Delta Sharing protocol endpoint, called by recipients' delta-sharing clients (the UI only tests it through POST /api/sharing/recipients/{recipient_id}/test)",
    ("GET", "/api/sharing/delta/shares/{share}"): "Delta Sharing protocol endpoint, called by recipients' delta-sharing clients (the UI only tests it through POST /api/sharing/recipients/{recipient_id}/test)",
    ("GET", "/api/sharing/delta/shares/{share}/all-tables"): "Delta Sharing protocol endpoint, called by recipients' delta-sharing clients (the UI only tests it through POST /api/sharing/recipients/{recipient_id}/test)",
    ("GET", "/api/sharing/delta/shares/{share}/schemas"): "Delta Sharing protocol endpoint, called by recipients' delta-sharing clients (the UI only tests it through POST /api/sharing/recipients/{recipient_id}/test)",
    ("GET", "/api/sharing/delta/shares/{share}/schemas/{schema}/tables"): "Delta Sharing protocol endpoint, called by recipients' delta-sharing clients (the UI only tests it through POST /api/sharing/recipients/{recipient_id}/test)",
    ("GET", "/api/sharing/delta/shares/{share}/schemas/{schema}/tables/{table}/changes"): "Delta Sharing protocol endpoint, called by recipients' delta-sharing clients (the UI only tests it through POST /api/sharing/recipients/{recipient_id}/test)",
    ("GET", "/api/sharing/delta/shares/{share}/schemas/{schema}/tables/{table}/metadata"): "Delta Sharing protocol endpoint, called by recipients' delta-sharing clients (the UI only tests it through POST /api/sharing/recipients/{recipient_id}/test)",
    ("GET", "/api/sharing/delta/shares/{share}/schemas/{schema}/tables/{table}/version"): "Delta Sharing protocol endpoint, called by recipients' delta-sharing clients (the UI only tests it through POST /api/sharing/recipients/{recipient_id}/test)",
    ("POST", "/api/sharing/delta/shares/{share}/schemas/{schema}/tables/{table}/query"): "Delta Sharing protocol endpoint, called by recipients' delta-sharing clients (the UI only tests it through POST /api/sharing/recipients/{recipient_id}/test)",
    ("GET", "/api/sharing/delta/activation/{secret}"): "public one-time activation link, opened by the recipient's browser or client from the link the owner sends (never called by the UI)",
    ("GET", "/api/apps/{app_id}/proxy"): "hosted app proxy, opened in a new tab",
    ("*", "/api/apps/{app_id}/proxy/{path:path}"): "hosted app proxy, opened in a new tab",
    ("*", "/mcp"): "MCP server endpoint for external agents",
    ("PUT", "/api/models/{name}/tags"): "called through the `base` prop of TagsDialog (components/ml/models/dialogs.tsx)",
    ("DELETE", "/api/models/{name}/tags/{key}"): "called through the `base` prop of TagsDialog (components/ml/models/dialogs.tsx)",
    ("PUT", "/api/models/{name}/versions/{version}/tags"): "called through the `base` prop of TagsDialog (components/ml/models/dialogs.tsx)",
    ("DELETE", "/api/models/{name}/versions/{version}/tags/{key}"): "called through the `base` prop of TagsDialog (components/ml/models/dialogs.tsx)",
    ("GET", "/api/remote/targets"): "documented API, exercised by app/cloud/verify/ssh_check.py",
    ("POST", "/api/environment/assets/export"): "called by the control plane (promotion)",
    ("GET", "/api/environment/assets"): "called by the control plane (promotion)",
    ("POST", "/api/environment/assets/import"): "called by the control plane (promotion)",
    ("POST", "/api/environment/assets/restore"): "called by the control plane (promotion rollback)",
    ("POST", "/api/environment/audit"): "called by the control plane (promotion audit)",
    ("GET", "/api/rbac/config"): "exported by `lakehouse rbac roles export` (SDK and CLI): access configuration as code",
    ("POST", "/api/rbac/config/import"): "called by `lakehouse rbac roles import` (SDK and CLI): applies or previews an access configuration",
    ("GET", "/api/lakebase/{instance}/backups/runs/{run_id}"): "polled by `lakehouse lakebase backup run --wait` (SDK and CLI); the Backups tab reads the run list instead",
    ("GET", "/api/lakebase/{instance}/backups/restores"): "listed by `lakehouse lakebase restore list` (SDK and CLI); the Backups tab reads one restore at a time by id",
}

_SCIM_WHY = "SCIM 2.0 for identity providers (Okta, Entra ID, OneLogin) to call with a token, not the browser; the settings pages use the same stores"
ALLOWED_UNCALLED.update({
    (method, f"/api/2.0/preview/scim/v2/{path}"): _SCIM_WHY
    for kind in ("Users", "Groups", "ServicePrincipals")
    for method, path in (("GET", kind), ("POST", kind), *((m, f"{kind}/{{{ 'gid' if kind == 'Groups' else 'pid' }}}") for m in ("GET", "PUT", "PATCH", "DELETE")))
})
ALLOWED_UNCALLED[("GET", "/api/2.0/preview/scim/v2/Me")] = _SCIM_WHY
_WORKSPACE_CONF_WHY = "Databricks workspace-conf API for scripts, the SDK, the CLI and Terraform, called with a token; the Security page sets the same two settings through /api/settings/workspace"
ALLOWED_UNCALLED.update({("GET", "/api/2.0/workspace-conf"): _WORKSPACE_CONF_WHY, ("PATCH", "/api/2.0/workspace-conf"): _WORKSPACE_CONF_WHY})
_MLFLOW_WHY = "The authorizing MLflow gateway: the real `mlflow` client calls it with MLFLOW_TRACKING_URI and MLFLOW_TRACKING_TOKEN, not the browser; the ML pages use /api/experiments and /api/models"
ALLOWED_UNCALLED.update({(method, f"/api/{version}/{kind}/{{rest}}"): _MLFLOW_WHY
                         for version, kind in (("2.0", "mlflow"), ("3.0", "mlflow"), ("2.0", "mlflow-artifacts"))
                         for method in ("GET", "POST", "PUT", "PATCH", "DELETE")})
_SP_SECRETS_WHY = "Databricks Service Principal Secrets API (workspace style) for Terraform, the SDK and scripts, called by a signed-in session or a token that may list or revoke; the Settings page uses /api/settings/service-principals/{pid}/secrets"
ALLOWED_UNCALLED.update({(method, f"/api/2.0/accounts/servicePrincipals/{{pid}}/credentials/secrets{tail}"): _SP_SECRETS_WHY
                         for method, tail in (("GET", ""), ("POST", ""), ("DELETE", "/{sid}"))})
_CLUSTERS_WHY = "Databricks Clusters API for scripts and tools that already drive Databricks clusters, called with a token; the Compute pages use the same functions"
ALLOWED_UNCALLED.update({
    (method, f"/api/2.1/clusters/{path}"): _CLUSTERS_WHY
    for method, path in (("GET", "list"), ("GET", "get"), *(("POST", p) for p in ("create", "edit", "start", "restart", "delete", "permanent-delete", "events")))
})
_JOBS_API_WHY = "Databricks Jobs API for scripts and tools that already drive Databricks jobs (SDK, CLI, Terraform, Airflow), called with a token; the Jobs pages use the same functions"
ALLOWED_UNCALLED.update({
    (method, f"/api/2.1/jobs/{path}"): _JOBS_API_WHY
    for method, path in (("GET", "get"), ("GET", "list"), ("GET", "runs/get"), ("GET", "runs/list"), ("GET", "runs/get-output"),
                         *(("POST", p) for p in ("create", "update", "reset", "delete", "run-now", "runs/submit", "runs/cancel", "runs/cancel-all", "runs/delete", "runs/repair")))
})
ALLOWED_UNCALLED.update({
    ("POST", "/api/workspace/notebooks/run-child"): "called by dbutils.notebook.run inside the notebook kernel on the server, never by the browser",
})
ALLOWED_UNCALLED.update({
    ("POST", f"/api/kernel/{path}"): "called by dbutils.fs, open_volume() and table() inside the notebook kernel on the server (app/kernel/fsapi.py), never by the browser"
    for path in ("volumes/list", "volumes/read", "volumes/stat", "volumes/write", "volumes/delete", "volumes/mkdir", "tables/read")
})
# Routes the OpenAPI document does not list (framework docs, mounted apps, WebSockets, proxies): never reported as uncalled nor as stale.
OUTSIDE_OPENAPI = ("/api/docs", "/api/redoc", "/api/openapi.json", "/mcp", "/api/apps/{app_id}/proxy")
# Pages that no literal link names: redirects and pages reached by a computed href.
ALLOWED_UNLINKED: dict[str, str] = {
    "/embed/dashboards/[id]": "the chromeless page other sites frame to show a published dashboard; the app links to the normal dashboard page, the embed address is copied from the share dialog",
    "/warehouses": "legacy URL, redirects to /compute/sql-warehouses",
    "/settings/user": "redirects to the profile page",
    "/invite/[token]": "opened from the link in an invitation email (or the link an administrator copies); the token is part of the address",
    "/reset-password/[token]": "opened from the link in a password reset email (or the link an administrator creates); the token is part of the address",
    "/confirm-email/[token]": "opened from the link in an email-change confirmation email; the token is part of the address",
    "/ops/diagnostics/issues/[id]": "links are built by issueHref() in components/ops/diagnostics/api.ts (issues table, top issues, live tail, alerts and notifications)",
    "/ops/diagnostics/users/[id]": "links are built by userHref() in components/ops/diagnostics/api.ts (users list, affected people, activity rows)",
    "/vyx/[id]/monitoring": "tab URL built from TAB_PATH in components/ai/vyx/SpacePage.tsx",
    "/vyx/[id]/benchmarks": "tab URL built from TAB_PATH in components/ai/vyx/SpacePage.tsx",
    "/docintel/[project]/schemas/[id]": "built by projectHref(project.id, section, id) in components/docintel/ConfigList.tsx, shared with taxonomies and policies",
    "/docintel/[project]/taxonomies/[id]": "built by projectHref(project.id, section, id) in components/docintel/ConfigList.tsx, shared with schemas and policies",
    "/docintel/[project]/policies/[id]": "built by projectHref(project.id, section, id) in components/docintel/ConfigList.tsx, shared with schemas and taxonomies",
    "/docintel/[project]/evaluation/[set]": "built by projectHref(project.id, \"evaluation\", set.id) in components/docintel/evaluation",
    "/docintel/[project]/evaluation/[set]/runs/[run]": "built by projectHref(project.id, \"evaluation\", set.id, \"runs\", run.id) in components/docintel/evaluation",
    "/docintel/[project]/batches/[batch]": "built by projectHref(project.id, \"batches\", batch.id) in components/docintel/batches",
}
# Required keys of the JSON each curated endpoint returns (a type name means the body itself has that type).
CONTRACT: list[tuple[str, object]] = [
    ("/api/health", {"status": str}),
    ("/api/environment/current", {"managed": bool}),
    ("/api/auth/status", dict),
    ("/api/apps", {"items": list}),
    ("/api/jobs", list),
    ("/api/experiments", {"items": list}),
    ("/api/models", {"items": list}),
    ("/api/serving", {"items": list}),
    ("/api/vyx/spaces", {"items": list}),
    ("/api/learn", {"courses": list}),
    ("/api/settings/users", list),
    ("/api/workspace/nodes", {"folder": dict, "items": list}),
    ("/api/dbt/project", {"name": str}),
    ("/api/environments", {"items": list}),
    ("/api/help/docs", {"items": list}),
    ("/api/about", {"name": str, "license_name": str, "license_id": str, "documents": list}),
    ("/api/lakebase/instances", {"instances": list}),
]
# Dynamic pages: route -> one (GET list endpoint, key) per [param], in order. The value is read from the first row of the list; an empty
# endpoint makes the key a literal, and `path#field` reads the list at that field of an object response (default: its first list). A page
# whose list is empty (nothing created yet) is reported as skipped, not failed. `{0}`, `{1}` ... in an endpoint stand for the values already
# read for the earlier parameters of the route (a page nested under another page's id).
PAGE_PARAMS: dict[str, list[tuple[str, str]]] = {
    "/ai-gateway/[name]": [("/api/gateway/overview#models", "alias")],
    "/settings/ai-governance/templates/[id]": [("/api/ai-governance/templates", "id")],
    "/ops/diagnostics/issues/[id]": [("/api/diagnostics/issues", "id")],
    "/ops/diagnostics/users/[id]": [("/api/diagnostics/users", "user_id")],
    "/account/groups/[id]": [("/api/account/groups", "id")],
    "/account/metastores/[id]": [("/api/account/metastores", "id")],
    "/account/service-principals/[id]": [("/api/account/service-principals", "id")],
    "/account/users/[id]": [("/api/account/users", "id")],
    "/account/workspaces/[slug]": [("/api/account/workspaces", "slug")],
    "/ai-gateway/agents/[name]": [("/api/agents", "name")],
    "/ai-gateway/evals/runs/[id]": [("/api/evals/runs", "id")],
    "/ai-gateway/evals/sets/[id]": [("/api/evals/sets", "id")],
    "/ai-gateway/mcps/[id]": [("/api/mcp/servers", "id")],
    "/ai-gateway/skills/[name]": [("/api/skills", "name")],
    "/apps/[id]": [("/api/apps", "id")],
    "/compute/ai-search/[name]": [("/api/vector/indexes", "name")],
    "/compute/clouds/[id]": [("/api/clouds", "id")],
    "/compute/serverless/[id]": [("/api/serverless/pools", "id")],
    "/dashboards/[id]": [("/api/dashboards", "id")],
    "/dashboards/[id]/published": [("/api/dashboards", "id")],
    "/experiments/[id]": [("/api/experiments", "experiment_id")],
    "/experiments/[id]/runs/[runId]": [("/api/experiments", "experiment_id"), ("/api/experiments/{0}/runs#items", "run_id")],
    "/features/views/[name]": [("/api/features/views", "name")],
    "/get-started/[step]": [("/api/onboarding/state#steps", "id")],
    "/ingestion/new/[kind]": [("", "upload")],
    "/ingestion/pipelines/[id]": [("/api/ingestion/pipelines", "id")],
    "/ingestion/pipelines/[id]/edit": [("/api/ingestion/pipelines", "id")],
    "/jobs/[id]": [("/api/jobs", "id")],
    "/jobs/[id]/runs/[runId]": [("/api/jobs/runs", "job_id"), ("/api/jobs/runs", "id")],
    "/learn/[course]": [("/api/learn", "slug")],
    "/learn/[course]/[lesson]": [("/api/learn", "slug"), ("/api/learn", "start_lesson")],
    "/marketplace/consumer/listings/[id]": [("/api/marketplace/datasets", "id")],
    "/marketplace/consumer/providers/[id]/details": [("/api/marketplace/providers", "id")],
    "/models/[name]": [("/api/models", "name")],
    "/models/[name]/versions/[version]": [("/api/models", "name"), ("/api/models", "latest_version")],
    "/prep/[id]": [("/api/prep/flows", "id")],
    "/serving/[name]": [("/api/serving", "name")],
    "/serving/[name]/edit": [("/api/serving", "name")],
    "/settings/environments/[slug]": [("/api/environments", "slug")],
    "/settings/workspace/identity-and-access/groups/[id]": [("/api/settings/groups", "id")],
    "/settings/workspace/identity-and-access/service-principals/[id]": [("/api/settings/service-principals", "id")],
    "/settings/workspace/identity-and-access/roles/[id]": [("/api/rbac/roles", "id")],
    "/settings/workspace/identity-and-access/users/[id]": [("/api/settings/users", "id")],
    "/vyx/[id]": [("/api/vyx/spaces", "id")],
    "/vyx/[id]/benchmarks": [("/api/vyx/spaces", "id")],
    "/vyx/[id]/monitoring": [("/api/vyx/spaces", "id")],
    "/warehouses/[id]": [("/api/warehouses", "id")],
    "/workspace/notebook/[id]": [("/api/workspace/nodes?kind=notebook&recursive=true", "id")],
    "/workspace/file/[id]": [("/api/workspace/nodes?kind=file&recursive=true", "id")],
    "/help/[slug]": [("/api/help/docs", "slug")],
    "/docintel/[project]": [("/api/docintel/projects", "id")],
    "/docintel/[project]/documents": [("/api/docintel/projects", "id")],
    "/docintel/[project]/documents/[doc]": [("/api/docintel/projects", "id"), ("/api/docintel/projects/{0}/documents", "id")],
    "/docintel/[project]/review": [("/api/docintel/projects", "id")],
    "/docintel/[project]/review/[queue]": [("/api/docintel/projects", "id"), ("/api/docintel/queues?project_id={0}", "id")],
    "/docintel/[project]/schemas": [("/api/docintel/projects", "id")],
    "/docintel/[project]/schemas/[id]": [("/api/docintel/projects", "id"), ("/api/docintel/schemas?project_id={0}", "id")],
    "/docintel/[project]/taxonomies": [("/api/docintel/projects", "id")],
    "/docintel/[project]/taxonomies/[id]": [("/api/docintel/projects", "id"), ("/api/docintel/taxonomies?project_id={0}", "id")],
    "/docintel/[project]/policies": [("/api/docintel/projects", "id")],
    "/docintel/[project]/policies/[id]": [("/api/docintel/projects", "id"), ("/api/docintel/policies?project_id={0}", "id")],
    "/docintel/[project]/evaluation": [("/api/docintel/projects", "id")],
    "/docintel/[project]/evaluation/[set]": [("/api/docintel/projects", "id"), ("/api/docintel/eval/sets?project_id={0}", "id")],
    "/docintel/[project]/evaluation/[set]/runs/[run]": [("/api/docintel/projects", "id"), ("/api/docintel/eval/sets?project_id={0}", "id"), ("/api/docintel/eval/sets/{1}/runs", "id")],
    "/docintel/[project]/batches": [("/api/docintel/projects", "id")],
    "/docintel/[project]/batches/[batch]": [("/api/docintel/projects", "id"), ("/api/docintel/batches?project_id={0}", "id")],
    "/docintel/[project]/settings": [("/api/docintel/projects", "id")],
}
# Dynamic pages checked by hand because no list endpoint yields their parameters.
NO_SAMPLE: dict[str, str] = {
    "/embed/dashboards/[id]": "needs a published dashboard and its embed permission, so no list endpoint yields an id the page would render for an anonymous check",
    "/invite/[token]": "the token exists only in the invitation email (or the link an administrator copies) and is stored hashed, so no endpoint can list it; an unknown token shows the same page as a used one",
    "/reset-password/[token]": "the token exists only in the reset email (or the link an administrator creates) and is stored hashed, so no endpoint can list it; an unknown token shows the same page as a used one",
    "/confirm-email/[token]": "the token exists only in the confirmation email and is stored hashed, so no endpoint can list it; an unknown token shows the same page as a used one",
}


class Api:
    def __init__(self, base: str, env: str | None, timeout: float) -> None:
        self.base = base.rstrip("/")
        self.cookie = f"ls-env={env}" if env else ""
        self.timeout = timeout

    def request(self, path: str, base: str | None = None, attempts: int = 3) -> tuple[int, bytes]:
        """GET `path`; an unreachable server or a 502 to 504 (an environment restarting) is retried before it counts."""
        req = urllib.request.Request((base or self.base) + path, headers={"Cookie": self.cookie} if self.cookie else {})
        status, body = 0, b""
        for attempt in range(attempts):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    return r.status, r.read()
            except urllib.error.HTTPError as e:
                status, body = e.code, e.read()
                if status not in (502, 503, 504):
                    return status, body
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                status, body = 0, str(e).encode()
            time.sleep(2 * (attempt + 1))
        return status, body

    def send(self, method: str, path: str, body: object | None = None, token: str | None = None) -> tuple[int, object]:
        """A request with a JSON body, for the checks that write (only `secrets`); returns (status, parsed JSON or text). With sign-in on, SMOKE_TOKEN
        (an administrator's API token) authenticates the calls that name no token."""
        token = token or os.environ.get("SMOKE_TOKEN")
        headers = {"content-type": "application/json", **({"Cookie": self.cookie} if self.cookie else {}), **({"Authorization": f"Bearer {token}"} if token else {})}
        req = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(), headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                status, raw = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        try:
            return status, json.loads(raw)
        except ValueError:
            return status, raw.decode("utf-8", "replace")

    def json(self, path: str) -> tuple[int, object]:
        status, body = self.request(path)
        try:
            return status, json.loads(body)
        except ValueError:
            return status, None


# ------------------------------------------------------------------------------------------ runtime checks

def check_health(api: Api, _web: str) -> list[str]:
    status, data = api.json("/api/health")
    return [] if status == 200 and isinstance(data, dict) and data.get("status") == "ok" else [f"GET /api/health -> {status} {data}"]


def check_contract(api: Api, _web: str) -> list[str]:
    bad = []
    for path, shape in CONTRACT:
        status, data = api.json(path)
        if status != 200:
            bad.append(f"GET {path} -> {status}")
        elif isinstance(shape, type):
            if not isinstance(data, shape):
                bad.append(f"GET {path}: expected {shape.__name__}, got {type(data).__name__}")
        elif not isinstance(data, dict):
            bad.append(f"GET {path}: expected an object, got {type(data).__name__}")
        else:
            for key, typ in shape.items():  # type: ignore[union-attr]
                if key not in data:
                    bad.append(f"GET {path}: key '{key}' is missing")
                elif not isinstance(data[key], typ):
                    bad.append(f"GET {path}: '{key}' should be {typ.__name__}, is {type(data[key]).__name__}")
    return bad


# Streams never end on their own (a live tail runs for half an hour): a path ending like one, or an operation that declares text/event-stream, is not a request/response GET.
SWEEP_SKIP = re.compile(r"(/stream|/events|/live|/download|/export)$|^/api/(docs|redoc|openapi\.json)|^/mcp|/oidc/")


def check_get_sweep(api: Api, _web: str) -> list[str]:
    status, doc = api.json("/api/openapi.json")
    if status != 200 or not isinstance(doc, dict):
        return [f"GET /api/openapi.json -> {status}"]
    bad = []
    operations = {}
    for path, ops in sorted(doc["paths"].items()):
        for method, operation in ops.items():
            if method not in {"get", "post", "put", "delete", "patch", "head", "options", "trace"}:
                continue
            endpoint = f"{method.upper()} {path}"
            ident = operation.get("operationId")
            if not ident:
                bad.append(f"{endpoint} has no operationId")
            elif ident in operations:
                bad.append(f"duplicate operationId {ident}: {endpoint} and {operations[ident]}")
            else:
                operations[ident] = endpoint
        op = ops.get("get")
        if not op or "{" in path or SWEEP_SKIP.search(path) or any("text/event-stream" in r.get("content", {}) for r in op.get("responses", {}).values()):
            continue
        if any(p.get("required") and p.get("in") == "query" for p in op.get("parameters", [])):
            continue
        code, _ = api.request(path)
        if code == 0 or code >= 500:
            bad.append(f"GET {path} -> {code or 'no response'}")
    print(f"  {len(operations)} distinct OpenAPI operation identifiers")
    return bad


def check_pages(api: Api, web: str, samples: dict[str, list[str]] | None = None) -> list[str]:
    """Read-only by default. The disposable release check passes seeded records and requires every page."""
    bad, skipped = [], []
    routes = page_routes()
    if samples is not None:
        bad.extend(f"seeded route does not exist: {r}" for r in samples.keys() - set(routes))
    for route in routes:
        path = route
        if "[" in route:
            values = samples.get(route) if samples is not None else None
            if values is None:
                values = sample_values(api, route)
            elif route in PAGE_PARAMS and sample_values(api, route, expected=values) is None:
                bad.append(f"seeded parameters for {route} not found through the API")
            if values is None:
                skipped.append(route)
                continue
            if len(values) != route.count("[") or not all(values):
                bad.append(f"invalid page parameters for {route}")
                continue
            it = iter(values)
            path = re.sub(r"\[[^\]]+\]", lambda _m: urllib.parse.quote(next(it), safe=""), route)
        code, body = api.request(path, base=web)
        if code != 200 or b"<html" not in body.lower():
            bad.append(f"GET {route} -> {code or 'no response'}, expected an HTML page")
    bad += [f"dynamic page {r} has no entry in PAGE_PARAMS or NO_SAMPLE" for r in routes if "[" in r and r not in PAGE_PARAMS and r not in NO_SAMPLE]
    print(f"    {len(routes) - len(skipped)}/{len(routes)} pages requested, {len(skipped)} skipped")
    if skipped:
        message = f"no sample row for {len(skipped)} dynamic page(s): {', '.join(skipped)}"
        if samples is None:
            print(f"    {message}")
        else:
            bad.append(message)
    return bad


def sample_values(api: Api, route: str, expected: list[str] | None = None) -> list[str] | None:
    """Read the first available parameters, or require the seeded record in each parent/child collection."""
    params = PAGE_PARAMS.get(route, [])
    if expected is not None and len(expected) != len(params):
        return None
    out = []
    for endpoint, key in params:
        if not endpoint:
            out.append(key)
            continue
        path, _, field = endpoint.partition("#")
        path = re.sub(r"\{(\d+)\}", lambda m: urllib.parse.quote(out[int(m.group(1))], safe=""), path)
        status, data = api.json(path)
        rows = data if isinstance(data, list) else (data.get(field) if field else next((v for v in data.values() if isinstance(v, list)), None)) if isinstance(data, dict) else None
        if status != 200 or not isinstance(rows, list) or not rows:
            return None
        value = next((str(row[key]) for row in rows if isinstance(row, dict) and row.get(key) not in (None, "")
                      and (expected is None or str(row[key]) == expected[len(out)])), None)
        if value is None:
            return None
        out.append(value)
    return out or None


# ------------------------------------------------------------------------------------------ static checks

def page_routes() -> list[str]:
    app = FRONTEND_SRC / "app"
    out = []
    for page in sorted(app.rglob("page.tsx")):
        parts = [p for p in page.parent.relative_to(app).parts if not (p.startswith("(") and p.endswith(")"))]  # a route group such as (public) is not part of the address
        out.append("/" + "/".join(parts))
    return out


def link_matches(route: str, target: str) -> bool:
    """Whether the link `target` (a computed segment is written X) can land on `route` (a dynamic segment is written [name])."""
    rs, ts = ([] if p == "/" else p.strip("/").split("/") for p in (route, target))
    return len(rs) == len(ts) and all(r.startswith("[") or t == "X" or r == t for r, t in zip(rs, ts))


# `const NAME = <literal>`, `const NAME = (args) => <literal>` and `function NAME(args) { return <literal>`: a named path prefix.
_CONST = re.compile(r"(?:const|let)\s+([A-Za-z_]\w*)\s*(?::\s*string)?\s*=\s*(?:\([^)]*\)\s*(?::\s*\w+)?\s*=>\s*)?$|function\s+([A-Za-z_]\w*)\s*\([^)]*\)[^{]*\{\s*return\s*$")
_EXPR = re.compile(r"\$\{(?:[^{}]|\{[^{}]*\})*\}")
_LEAD = re.compile(r"^\$\{([A-Za-z_]\w*)(?:\((?:[^()]|\([^()]*\))*\))?\}")
_HELPERS = {"post": "POST", "put": "PUT", "patch": "PATCH", "del": "DELETE", "remove": "DELETE"}
# Wrapper helpers that prepend a prefix to the path they are given: (helper names, prefix, directories whose callers use them). The path is
# the first string argument, or the second after a `ref` / HTTP method argument.
DELTA = "/api/delta/table/{}/{}/{}"
_CALL = r"\b(?:{})\s*(?:<[^()]*>)?\(\s*(?:[^,()]*,\s*)?$"
WRAPPERS = [
    (("delta",), DELTA, ("components/catalog/",), ""),
    (("post",), DELTA, ("components/catalog/delta/",), ""),
    (("pol", "polSend"), "/api/policies", ("components/catalog/",), ""),
    (("uc",), "/api/uc", ("components/catalog/",), ""),
    (("cat", "send", "upload"), "/api/catalog", ("components/catalog/", "components/ingestion/"), r"|\bpath=\{$"),  # DropDialog's `path` prop
    (("get", "send"), "/api/git", ("components/git/",), ""),
    (("connect",), "/api/marketplace", ("components/marketplace/",), ""),
    (("sharing", "send"), "/api/sharing", ("components/sharing/",), ""),
    (("useDx", "dx"), "/api/diagnostics", ("components/ops/diagnostics/",), ""),
]


def _source_files() -> list[Path]:
    return sorted(p for p in FRONTEND_SRC.rglob("*") if p.suffix in (".ts", ".tsx"))


def _literals(text: str) -> list[tuple[int, int, str, str]]:
    """(start, end, value, 80 characters before) of every string and template literal of a TypeScript source, nested ones included.
    A small scanner rather than a regular expression: it skips comments and regular expression literals and follows `${...}` nesting."""
    found: list[tuple[int, int, str, str]] = []
    n = len(text)

    def skip_regex(i: int) -> int:
        j, in_class = i + 1, False
        while j < n and text[j] != "\n":
            if text[j] == "\\":
                j += 1
            elif text[j] == "[":
                in_class = True
            elif text[j] == "]":
                in_class = False
            elif text[j] == "/" and not in_class:
                return j + 1
            j += 1
        return i + 1  # not a regular expression after all: a division

    def template(i: int) -> int:
        j = i + 1
        while j < n and text[j] != "`":
            if text[j] == "\\":
                j += 2
            elif text.startswith("${", j):
                j = scan(j + 2, True) + 1
            else:
                j += 1
        found.append((i, j + 1, text[i + 1:j], text[max(0, i - 80):i]))
        return j + 1

    def scan(i: int, stop_at_brace: bool) -> int:
        depth, prev = 0, ""
        while i < n:
            c = text[i]
            if text.startswith("//", i):
                j = text.find("\n", i)
                i = n if j < 0 else j
                continue
            if text.startswith("/*", i):
                j = text.find("*/", i + 2)
                i = n if j < 0 else j + 2
                continue
            if c == "/" and prev in ("", "(", ",", "=", ":", "[", "!", "&", "|", "?", "{", ";"):
                i, prev = skip_regex(i), "x"
                continue
            if c in "\"'":
                j = i + 1
                while j < n and text[j] != c and text[j] != "\n":
                    j += 2 if text[j] == "\\" else 1
                found.append((i, j + 1, text[i + 1:j], text[max(0, i - 80):i]))
                i, prev = j + 1, "x"
                continue
            if c == "`":
                i, prev = template(i), "x"
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                if stop_at_brace and depth == 0:
                    return i
                depth -= 1
            if not c.isspace():
                prev = c
            i += 1
        return i

    scan(0, False)
    return sorted(found)


def _call_window(text: str, end: int) -> str:
    """The rest of the call whose argument list holds the literal ending at `end`, up to its closing parenthesis."""
    depth, i = 0, end
    while i < len(text):
        c = text[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif c in "\"'`":
            j = i + 1
            while j < len(text) and text[j] != c:
                j += 2 if text[j] == "\\" else 1
            i = j
        i += 1
    return text[end:i]


def frontend_calls() -> list[dict]:
    """Every API path the frontend source names: {file, line, path (with {} for dynamic parts), method or None, wrapped}."""
    files = {f: f.read_text() for f in _source_files()}
    literals: dict[Path, list[tuple[int, int, str, str]]] = {}
    consts: dict[Path, dict[str, str]] = {}
    shared: dict[str, set[str]] = {}
    for f, text in files.items():
        found = _literals(text)
        for start, _end, value, before in found:
            c = _CONST.search(before)
            if c and (value.startswith("/api/") or value.startswith("${")):
                consts.setdefault(f, {})[c.group(1) or c.group(2)] = value
        literals[f] = found
    for per_file in consts.values():
        for name, value in per_file.items():
            shared.setdefault(name, set()).add(value)

    def expand(value: str, f: Path, depth: int = 0) -> str:
        if value.startswith("${API}"):
            value = value[6:]
        m = _LEAD.match(value)
        if m and depth < 4:
            known = consts.get(f, {}).get(m.group(1))
            if known is None and len(shared.get(m.group(1), ())) == 1:
                known = next(iter(shared[m.group(1)]))
            if known is not None:
                return expand(known + value[m.end():], f, depth + 1)
        return value

    calls = []
    for f, found in literals.items():
        text, rel = files[f], f.relative_to(FRONTEND_SRC).as_posix()
        for start, end, value, before in found:
            definition = _CONST.search(before) is not None
            full = expand(value, f)
            wrapped = False
            if not full.startswith("/api/"):
                prefix = next((p for names, p, dirs, extra in WRAPPERS if rel.startswith(dirs) and full.startswith("/")
                               and re.search("(?:" + _CALL.format("|".join(names)) + ")" + extra, before)), None)
                if prefix is None:
                    continue
                full, wrapped = prefix + (full if full != "/" else ""), True
            window = _call_window(text, end)
            method = None
            m = re.search(r'method:\s*"(\w+)"', window)
            if m:
                method = m.group(1).upper()
            else:
                h = re.search(r"\b(post|put|patch|del|remove)\s*(?:<[^()]*>)?\(", window)
                if h:
                    method = _HELPERS[h.group(1)]
                elif re.search(r"\bstreamSse\s*(?:<[^()]*>)?\($", before):
                    method = "POST"
                else:
                    h = re.search(r'\b(?:send|polSend|call|mutate)\w*\s*(?:<[^>]*>)?\(\s*"(POST|PUT|PATCH|DELETE|GET)"', before + text[start:end])
                    if h:
                        method = h.group(1)
            full = re.sub(r"(?<=[A-Za-z0-9])\$\{(?:[^{}]|\{[^{}]*\})*\}$", "", full)  # an attached suffix such as a query string
            path = _EXPR.sub(lambda e: "{**}" if "join(" in e.group(0) else "{}", full).split("?")[0].rstrip("/") or "/"
            if wrapped:
                path = path.replace("{}{}", "{}")
            if len(_segments(path)) <= 2 and not definition:  # a bare prefix such as `/api/catalog${path}` is a wrapper, not a call
                definition = True
            calls.append({"file": rel, "line": text.count("\n", 0, start) + 1, "path": path, "method": method, "wrapped": wrapped, "definition": definition})
    return calls


def backend_routes(api: Api) -> list[tuple[str, str]]:
    """(method, path) for every route of the instance (OpenAPI) and of the control plane (parsed from control_api.py)."""
    status, doc = api.json("/api/openapi.json")
    routes: list[tuple[str, str]] = []
    if status == 200 and isinstance(doc, dict):
        for path, ops in doc["paths"].items():
            routes += [(m.upper(), path) for m in ops if m in ("get", "post", "put", "patch", "delete")]
    if CONTROL_API.exists():
        routes += [(m.upper(), p) for m, p in re.findall(r'@api\.(get|post|put|patch|delete)\("([^"]+)"', CONTROL_API.read_text())]
    if RESTORE_API.exists():
        routes += [(m.upper(), p) for m, p in re.findall(r'@control_router\.(get|post|put|patch|delete)\("([^"]+)"', RESTORE_API.read_text())]
    if IP_ACCESS_API.exists():
        routes += [(m.upper(), "/api/2.0/ip-access-lists" + p) for m, p in re.findall(r'@rest_router\.(get|post|put|patch|delete)\("([^"]*)"', IP_ACCESS_API.read_text())]
    for file in ACCOUNT_ROUTES:
        if file.exists():
            routes += [(m.upper(), "/api/account" + p) for m, p in re.findall(r'@(?:control_router|router)\.(get|post|put|patch|delete)\("([^"]*)"', file.read_text())]
    return routes


def _segments(path: str) -> list[str]:
    return [s for s in path.strip("/").split("/")]


def _match(route: str, call: str) -> bool:
    return _match_segments(_segments(route), _segments(call))


def _match_segments(rs: list[str], cs: list[str]) -> bool:
    if not rs:
        return not cs
    r = rs[0]
    if r.startswith("{") and ":path" in r:
        return len(cs) >= 1
    if not cs:
        return False
    if cs[0] == "{**}":  # a computed value that holds several path segments
        return any(_match_segments(rs[k:], cs[1:]) for k in range(1, len(rs) + 1))
    return _seg_ok(r, cs[0]) and _match_segments(rs[1:], cs[1:])


def _seg_ok(route_seg: str, call_seg: str) -> bool:
    if route_seg.startswith("{"):
        return True
    if call_seg in ("{}", "{**}"):
        return True
    if "{}" in call_seg:
        return re.fullmatch(re.escape(call_seg).replace(r"\{\}", ".*"), route_seg) is not None
    return route_seg == call_seg


def _allowed(method: str, path: str) -> bool:
    canon = re.sub(r"\{[^}]*\}", "{}", path)
    for (m, p), _reason in ALLOWED_UNCALLED.items():
        if (m in ("*", method)) and re.sub(r"\{[^}]*\}", "{}", p) == canon:
            return True
    return path.startswith(OUTSIDE_OPENAPI)


def check_api_wiring(api: Api, _web: str) -> list[str]:
    routes = backend_routes(api)
    if not routes:
        return ["no routes read from /api/openapi.json"]
    calls = frontend_calls()
    bad: list[str] = []
    used: set[tuple[str, str]] = set()
    for c in calls:
        hits = [(m, p) for m, p in routes if _match(p, c["path"])]
        where = f"{c['file']}:{c['line']}"
        if c["definition"]:  # `const base = "/api/x/${id}"`: a named prefix; it marks its routes as used and is judged where it is extended
            used.update(hits)
            continue
        if not hits:
            bad.append(f"frontend calls {c['method'] or '?'} {c['path']} ({where}) but no backend route matches")
            continue
        if c["method"] and not any(m == c["method"] for m, _ in hits) and not c["wrapped"]:
            bad.append(f"frontend calls {c['method']} {c['path']} ({where}) but the route only allows {sorted({m for m, _ in hits})}")
            continue
        used.update(h for h in hits if c["method"] in (None, h[0]) or c["wrapped"])
    for method, path in routes:
        if (method, path) not in used and not _allowed(method, path):
            bad.append(f"backend route {method} {path} is never called by the frontend; delete it or list it in ALLOWED_UNCALLED with a reason")
    for (method, path) in ALLOWED_UNCALLED:
        if not path.startswith(OUTSIDE_OPENAPI) and not any(m in (method, "*") or method == "*" for m, p in routes if re.sub(r"\{[^}]*\}", "{}", p) == re.sub(r"\{[^}]*\}", "{}", path)):
            bad.append(f"ALLOWED_UNCALLED lists {method} {path}, which no longer exists; remove the entry")
    print(f"    {len(calls)} frontend call sites, {len(routes)} backend routes")
    return sorted(set(bad))


_LINK_BEFORE = re.compile(r"(?:href|to|push|replace|redirect|permanentRedirect|assign)\s*[=:(]\s*\{?\s*$")


def check_page_wiring(_api: Api, _web: str) -> list[str]:
    routes = page_routes()
    bad: list[str] = []
    referenced: set[str] = set()
    for f in _source_files():
        text = f.read_text()
        rel = f.relative_to(FRONTEND_SRC).as_posix()
        for start, _end, value, before in _literals(text):
            if not value.startswith("/") or value.startswith("/api/") or value.startswith("//"):
                continue
            target = (_EXPR.sub("X", value).split("?")[0].split("#")[0].rstrip("/")) or "/"
            referenced.update(r for r in routes if link_matches(r, target))
            if _LINK_BEFORE.search(before) and not any(link_matches(r, target) for r in routes):
                bad.append(f"{rel}:{text.count(chr(10), 0, start) + 1} links to {value}, which is not a page")
    for route in ALLOWED_UNLINKED:
        if route not in routes:
            bad.append(f"ALLOWED_UNLINKED lists {route}, which is no longer a page; remove the entry")
    for route in routes:
        if route == "/" or route in referenced or route in ALLOWED_UNLINKED:
            continue
        bad.append(f"page {route} is not linked from anywhere; link it, delete it or list it in ALLOWED_UNLINKED")
    nav = (FRONTEND_SRC / "components" / "nav.ts").read_text()
    for href in re.findall(r'href: "([^"]+)"', nav):
        if not any(link_matches(r, href) for r in routes):
            bad.append(f"nav.ts item {href} is not a page")
    print(f"    {len(routes)} pages")
    return sorted(set(bad))


# ------------------------------------------------------------------------------------------ help center and shortcuts

_FENCE = re.compile(r"^\s{0,3}(```|~~~)")
_MD_LINK = re.compile(r"\]\((/[^)\s]*|#[^)\s]*)\)")
_LEARN_MORE = re.compile(r"<LearnMore\b(.*?)/?>", re.S)


def _prose(markdown: str) -> str:
    """The markdown without fenced code blocks and inline code, so a link written as an example is not a link."""
    out, fenced = [], False
    for line in markdown.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
        elif not fenced:
            out.append(re.sub(r"`[^`]*`", "", line))
    return "\n".join(out)


def check_help(api: Api, _web: str) -> list[str]:
    """The Help center API serves every document of docs/ with a title, search finds known words, a path cannot leave the directory, and
    every link in a document and every <LearnMore> in the frontend lands on a document, heading or page that exists."""
    bad: list[str] = []
    status, listing = api.json("/api/help/docs")
    if status != 200 or not isinstance(listing, dict) or not isinstance(listing.get("items"), list) or not listing["items"]:
        return [f"GET /api/help/docs -> {status} {listing}"]
    bad += [f"docs/{slug}.md is named in the display order (app/helpdocs.py GROUPS) but is not on disk" for slug in listing.get("missing", [])]
    docs: dict[str, dict] = {}
    for item in listing["items"]:
        slug = item.get("slug", "?")
        code, doc = api.json(f"/api/help/docs/{urllib.parse.quote(slug, safe='')}")
        if code != 200 or not isinstance(doc, dict):
            bad.append(f"GET /api/help/docs/{slug} -> {code}")
            continue
        docs[slug] = doc
        text = _prose(doc["markdown"])
        titles = [ln for ln in text.splitlines() if re.match(r"#\s+\S", ln)]
        if len(titles) != 1 or not text.lstrip().startswith("# ") or not item.get("title"):
            bad.append(f"docs/{slug}.md must start with exactly one '# Title' line (found {len(titles)})")
        anchors = [h["anchor"] for h in doc["headings"]]
        bad += [f"docs/{slug}.md has the heading anchor '{a}' more than once" for a in sorted({a for a in anchors if anchors.count(a) > 1})]
        if "\u2014" in doc["markdown"]:
            bad.append(f"docs/{slug}.md contains an em-dash; use commas, colons or parentheses")
    # search: a word of a known title finds that document, nonsense finds nothing, an empty query is refused
    first = listing["items"][0]
    code, found = api.json("/api/help/search?q=" + urllib.parse.quote(first["title"]))
    hit = isinstance(found, dict) and any(h.get("slug") == first["slug"] for h in found.get("items", []))
    if code != 200 or not hit:
        bad.append(f"GET /api/help/search for the title of {first['slug']} did not return that document ({code})")
    code, none = api.json("/api/help/search?q=zzqxjvkwy")
    if code != 200 or not isinstance(none, dict) or none.get("items"):
        bad.append(f"GET /api/help/search for a nonsense word should return no results ({code})")
    if api.request("/api/help/search?q=")[0] != 422:
        bad.append("GET /api/help/search with an empty q should answer 422")
    for evil in ("..", "..%2F..%2Fbackend%2Fapp%2Fmain", "%2Fetc%2Fpasswd", "README", "x.md"):
        if api.request("/api/help/docs/" + evil, attempts=1)[0] == 200:
            bad.append(f"GET /api/help/docs/{evil} answered 200; a slug must be a file of docs/")
    # links inside the documents
    pages = page_routes()
    for slug, doc in docs.items():
        for target in _MD_LINK.findall(_prose(doc["markdown"])):
            path, _, frag = target.partition("#")
            path = path.split("?")[0].rstrip("/")
            if not path:  # an in-page link
                dest, label = slug, f"#{frag}"
            elif path.startswith("/help/"):
                dest, label = path[len("/help/"):], target
            else:
                if not any(link_matches(r, path or "/") for r in pages):
                    bad.append(f"docs/{slug}.md links to {target}, which is not a page")
                continue
            if dest not in docs:
                bad.append(f"docs/{slug}.md links to {label}, but there is no document '{dest}'")
            elif frag and frag not in [h["anchor"] for h in docs[dest]["headings"]]:
                bad.append(f"docs/{slug}.md links to {label}, but '{dest}' has no heading '{frag}'")
    # <LearnMore doc="..." anchor="..." /> in the frontend
    uses = 0
    for f in _source_files():
        rel = f.relative_to(FRONTEND_SRC).as_posix()
        if rel == "components/help/LearnMore.tsx":
            continue
        for m in _LEARN_MORE.finditer(f.read_text()):
            uses += 1
            doc_m, anchor_m = (re.search(rf'\b{p}="([^"]*)"', m.group(1)) for p in ("doc", "anchor"))
            where = f"{rel}: <LearnMore{m.group(1).rstrip()[:60]}"
            if not doc_m:
                bad.append(f"{where} has no literal doc=\"...\" prop")
            elif doc_m.group(1) not in docs:
                bad.append(f"{where} points at the missing document '{doc_m.group(1)}'")
            elif anchor_m and anchor_m.group(1) not in [h["anchor"] for h in docs[doc_m.group(1)]["headings"]]:
                bad.append(f"{where} points at '{anchor_m.group(1)}', which is not a heading of {doc_m.group(1)}")
    print(f"    {len(docs)} documents, {uses} LearnMore links")
    return sorted(set(bad))


def check_shortcuts(_api: Api, _web: str) -> list[str]:
    """Every shortcut listed in components/help/shortcuts.ts cites a source file, and the cited evidence text is in that file."""
    text = (FRONTEND_SRC / "components" / "help" / "shortcuts.ts").read_text()
    string = r'"(?:[^"\\]|\\.)*"'
    entry = re.compile(rf"\{{ keys: \[((?:{string}(?:, )?)+)\], label: ({string}), source: ({string}), evidence: ({string}) \}}")
    entries = entry.findall(text)
    declared = text.count("evidence:") - 1  # the type declaration also names the field
    bad = [] if len(entries) == declared and entries else [f"shortcuts.ts: read {len(entries)} entries but it declares {declared}; keep one entry per line with double quoted strings"]
    for keys, label, source, evidence in entries:
        label, source, evidence = json.loads(label), json.loads(source), json.loads(evidence)
        path = FRONTEND_SRC / source
        if not path.is_file():
            bad.append(f"'{label}' cites {source}, which does not exist")
        elif evidence not in path.read_text():
            bad.append(f"'{label}' ({json.loads('[' + keys + ']')}) is not handled in {source}: no `{evidence}`")
    print(f"    {len(entries)} shortcuts")
    return sorted(set(bad))


def check_licensing(api: Api, _web: str) -> list[str]:
    bad: list[str] = []
    status, data = api.json("/api/about")
    if status != 200 or not isinstance(data, dict) or not isinstance(data.get("documents"), list):
        return [f"GET /api/about did not return a document list (HTTP {status})"]
    if data.get("license_id") != "Apache-2.0" or not data.get("license_name"):
        bad.append("GET /api/about did not identify the core license")
    if not any(doc.get("id") == "license" and doc.get("available") for doc in data["documents"]):
        bad.append("GET /api/about did not list the core license as available")
    for doc in data["documents"]:
        if doc.get("available") and api.json(f"/api/about/documents/{doc['id']}")[0] != 200:
            bad.append(f"GET /api/about/documents/{doc['id']} is listed as available but does not answer 200")
    if api.json("/api/about/documents/..%2F..%2Fetc%2Fpasswd")[0] not in (400, 404):  # the proxy refuses a decoded dot segment with 400 before the route runs
        bad.append("a path traversal document name must be refused with 400 or 404")
    if api.json("/api/about/documents/nope")[0] != 404:
        bad.append("an unknown document name must answer 404")
    return bad


def check_env_docs(_api: Api, _web: str) -> list[str]:
    doc = (REPO / "docs" / "deploy.md").read_text()
    used: dict[str, str] = {}
    for root in (BACKEND / "app", REPO / "sdk", REPO / "scripts"):
        for f in sorted(p for p in root.rglob("*") if p.suffix in (".py", ".sh") and not {"__pycache__", "_generated", "tests"} & set(p.parts)):
            for name in re.findall(r"LAKEHOUSE_[A-Z0-9_]*[A-Z0-9]", f.read_text(errors="ignore")):
                used.setdefault(name, f.relative_to(REPO).as_posix())
    return [f"{name} (read in {where}) is not documented in docs/deploy.md" for name, where in sorted(used.items()) if name not in doc]


# ------------------------------------------------------------------------------------------ secrets manager (writes, cleans up after itself)

def check_secrets(api: Api, _web: str) -> list[str]:
    """Functional check of the secrets manager on a running stack: create a secret, reference it from a real job run, and verify that the value is resolved
    at run time, never appears in the run, its logs, the API or the audit rows, that rollback and the audited, rate limited reveal work, and (with
    SMOKE_VIEWER_TOKEN, an API token of a Viewer) that a Viewer cannot write. Creates a secret and a job and deletes both. Run with --only secrets."""
    bad: list[str] = []
    key, value = f"smoke_{int(time.time())}", f"Smoke-Value-{int(time.time())}-xyz"
    ref = "{{secrets/env/%s}}" % key
    st, made = api.send("POST", "/api/secrets", {"scope": "env", "key": key, "value": value})
    if st != 201 or not isinstance(made, dict):
        return [f"POST /api/secrets -> {st} {made}"]
    sid, job_id = made["id"], None
    try:
        _, listing = api.send("GET", "/api/secrets")
        if value in json.dumps(listing) or not any(i.get("id") == sid for i in (listing or {}).get("items", [])):
            bad.append("GET /api/secrets must list the new secret and never carry its value")
        task = {"task_key": "len", "type": "sql", "config": {"statement": f"select length('{ref}') as n, '{ref}' as echoed", "engine": None, "run_on": None}}
        st, job = api.send("POST", "/api/jobs", {"name": f"smoke-secret-{key}", "tasks": [task], "parameters": []})
        if st >= 300 or not isinstance(job, dict):
            return bad + [f"POST /api/jobs -> {st} {job}"]
        job_id = job["id"]
        st, run = api.send("POST", f"/api/jobs/{job_id}/run", {"parameters": {}})
        run_id = (run or {}).get("id") if isinstance(run, dict) else None
        final: dict = {}
        for _ in range(90):
            _, final = api.send("GET", f"/api/jobs/runs/{run_id}")
            if isinstance(final, dict) and final.get("status") not in ("pending", "running"):
                break
            time.sleep(1)
        values = ((final.get("tasks") or [{}])[0].get("output") or {}).get("values", {}) if isinstance(final, dict) else {}
        _, log = api.send("GET", f"/api/jobs/runs/{run_id}/tasks/len/log")
        if not isinstance(final, dict) or final.get("status") != "success" or values.get("n") != str(len(value)) or values.get("echoed") != "[REDACTED]":
            bad.append(f"the job run did not resolve the reference at run time and mask it: status={final.get('status') if isinstance(final, dict) else final} values={values}")
        if value in json.dumps(final) + json.dumps(log):
            bad.append("the clear secret value appears in the run or its log")
        _, audit = api.send("GET", "/api/settings/audit?action=secret.use&limit=50")
        rows = [r for r in (audit or {}).get("items", []) if r.get("target_name") == f"env/{key}"]
        if not rows or value in json.dumps(audit):
            bad.append("secret.use audit rows are missing, or carry the value")
        _, after = api.send("PATCH", f"/api/secrets/{sid}", {"value": value + "-v2", "comment": "smoke rotation"})
        _, back = api.send("POST", f"/api/secrets/{sid}/rollback", {"version": 1})
        _, versions = api.send("GET", f"/api/secrets/{sid}/versions")
        if (back or {}).get("current_version") != 3 or [v["version"] for v in (versions or {}).get("items", [])] != [3, 2, 1]:
            bad.append(f"rollback must add version 3 and keep versions 1 and 2: {versions}")
        if api.send("POST", f"/api/secrets/{sid}/reveal", {"note": "smoke check"})[0] == 429:  # this administrator revealed recently: wait the window out
            time.sleep(62)
        statuses = [api.send("POST", f"/api/secrets/{sid}/reveal", {"note": "smoke check"})[0] for _ in range(7)]
        if statuses[0] != 200 or 429 not in statuses:
            bad.append(f"reveal must answer 200 and then be rate limited (429): {statuses}")
        _, revealed = api.send("GET", "/api/settings/audit?action=secret.reveal&limit=20")
        if not (revealed or {}).get("items") or value in json.dumps(revealed):
            bad.append("secret.reveal audit rows are missing, or carry the value")
        viewer = os.environ.get("SMOKE_VIEWER_TOKEN")
        if viewer:
            vs, _ = api.send("POST", "/api/secrets", {"scope": "env", "key": f"{key}_v", "value": "viewer-value-1"}, token=viewer)
            if vs != 403:
                bad.append(f"a Viewer creating a secret must get 403, got {vs}")
        else:
            print("    SMOKE_VIEWER_TOKEN not set: the Viewer write check was skipped")
    finally:
        if job_id is not None:
            api.send("DELETE", f"/api/jobs/{job_id}")
        api.send("DELETE", f"/api/secrets/{sid}")
    return bad


# Checks that create and delete data (everything else only reads): run only when named with --only.
WRITE_CHECKS = {"secrets"}
CHECKS = {
    "health": check_health,
    "contract": check_contract,
    "get-sweep": check_get_sweep,
    "api-wiring": check_api_wiring,
    "page-wiring": check_page_wiring,
    "help": check_help,
    "shortcuts": check_shortcuts,
    "env-docs": check_env_docs,
    "licensing": check_licensing,
    "pages": check_pages,
    "secrets": check_secrets,
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--api", default="http://localhost:8000", help="control-plane proxy or API base URL")
    ap.add_argument("--web", default="http://localhost:3000", help="Next.js base URL")
    ap.add_argument("--env", default=None, help="environment slug sent as the ls-env cookie (default: the proxy's default environment)")
    ap.add_argument("--only", default="", help="comma separated check names")
    ap.add_argument("--timeout", type=float, default=60.0, help="seconds per request")
    ap.add_argument("--list", action="store_true", help="print the check names and exit")
    args = ap.parse_args()
    if args.list:
        print("\n".join(CHECKS))
        return 0
    names = [n for n in args.only.split(",") if n] or [n for n in CHECKS if n not in WRITE_CHECKS]
    unknown = [n for n in names if n not in CHECKS]
    if unknown:
        print(f"unknown check(s): {', '.join(unknown)}; known: {', '.join(CHECKS)}", file=sys.stderr)
        return 2
    api = Api(args.api, args.env, args.timeout)
    failed = 0
    for name in names:
        t0 = time.time()
        print(f"[{name}]")
        problems = CHECKS[name](api, args.web)
        print(f"  {'FAIL' if problems else 'ok'} ({time.time() - t0:.1f}s)")
        for p in problems:
            print(f"    - {p}")
        failed += bool(problems)
    print(f"{len(names) - failed} of {len(names)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
