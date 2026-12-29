# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""API token scopes: the one registry, and the checks that apply it.

A scope only ever narrows. A request made with a token is allowed when the token's owner may do it AND a scope of the token covers it,
so a token never exceeds its owner and never gains administrator rights. Three layers use this module:

* Route gate (`authorize_route`, called by the auth middleware where a bearer credential resolves to a principal): every route is mapped
  to the scopes it needs by `RULES`, by method class (reads are GET and HEAD, everything else, WebSockets included, is a change). A route with
  no rule is denied (fail closed), apart from `ALWAYS_ALLOWED`.
* Permission cap (`restrict`, called by `rbac.has_permission` and `rbac.effective_permissions`): while a token's request runs, the
  owner's permissions are intersected with what the token's scopes grant (`Scope.grants`). Every `require(...)` dependency, router check and
  agent or MCP tool therefore sees the intersection without knowing about tokens.
* Object levels (`acl_allows`, called by the ACL helpers) and SQL (`sql_write_allowed`, called by the engine hook): a token cannot hold a
  stronger level on a model, dashboard or Vyx space than its scopes allow, and SQL is read-only unless the token holds `sql.write`.

The grant of the running request lives in a ContextVar (`bind`), set by the principal-context middleware. Tokens created before scopes existed
are "legacy full access": they carry no scope list and pass every check, as they always did, until an administrator disables them.

This module imports nothing from the stores, so the settings store can import it.
"""
import ipaddress
import re
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field, replace
from typing import Any, Iterator

ALL = "*"  # the scope list of a token that holds every permission of its owner (explicit, warned in the UI)
NEVER = "never"  # a need no scope satisfies: only an all-permissions or legacy token passes a route that needs it
LEVELS = ("read", "write", "admin")
MAX_IP_ENTRIES = 20


class ScopeError(ValueError):
    """Unknown scope, or a scope list that is not valid."""


@dataclass(frozen=True)
class Area:
    id: str
    label: str
    description: str


@dataclass(frozen=True)
class Scope:
    id: str
    area: str
    level: str  # read, write or admin: the risk badge
    label: str
    description: str
    grants: tuple[str, ...] = ()  # workspace permissions the scope lets the owner use (see PERMISSIONS in auth/permissions.py)
    requires: tuple[str, ...] = ()  # permissions the creator must hold to put this scope on a token
    implies: tuple[str, ...] = ()
    restricted: bool = False  # administrator scopes: need an admin owner, the policy switch and an explicit tick
    executes_code: bool = False


AREAS: tuple[Area, ...] = (
    Area("sql", "SQL", "Run statements on the engines and warehouses."),
    Area("catalog", "Catalog and data", "Catalogs, schemas, tables, volumes, Delta tables and lineage."),
    Area("workspace", "Workspace", "Notebooks, queries, dashboards, alerts and folders."),
    Area("jobs", "Jobs", "Scheduled and on-demand workflows."),
    Area("dbt", "dbt", "dbt models and runs."),
    Area("ai", "AI, Vyx and agents", "Vyx spaces, agents, the Playground, skills, MCP servers and evaluations."),
    Area("gateway", "AI gateway", "Calling models through the gateway."),
    Area("ml", "Machine learning", "Models, experiments, features and serving endpoints."),
    Area("vector", "AI search", "Vector, full-text and hybrid indexes."),
    Area("docintel", "Document Intelligence", "Parse, extract from, classify and route documents; review queues, evaluations and batches."),
    Area("graph", "Knowledge graph", "Assets, relationships and glossary."),
    Area("quality", "Data quality", "Suites, contracts, anomaly monitors and data profiles."),
    Area("export", "Export", "Download query results and tables."),
    Area("secrets", "Secrets", "Using secrets in runs. Values can never be read with a scoped token."),
    Area("notifications", "Notifications", "Notification inbox and destinations."),
    Area("git", "Git", "Git folders, branches and commits."),
    Area("compute", "Compute", "Engines, warehouses, serverless pools, cloud connections and hosts."),
    Area("lakebase", "Managed PostgreSQL", "The managed PostgreSQL instances: extensions, backups, connections and the Data API."),
    Area("apps", "Hosted apps", "Apps that run on the server."),
    Area("ingest", "Ingestion", "Pipelines that load data into tables."),
    Area("governance", "Governance", "Data policies, PII, sharing and access lists."),
    Area("admin", "Administration", "Users, roles, settings, audit, secrets management and environments of the workspace. Never the account console. Grantable only to administrators who tick it."),
    Area("access_requests", "Access requests", "The account's public request-access queue: who asked for access, and approving or declining. Grantable only to administrators who tick it."),
)

_S = Scope
SCOPES: tuple[Scope, ...] = (
    _S("sql.read", "sql", "read", "Run read-only SQL", "Run SELECT, DESCRIBE, SHOW and EXPLAIN. Anything that would change data is refused, even inside a job or notebook started with this token.",
       grants=("sql.execute", "warehouses.use", "catalog.read"), requires=("sql.execute",)),
    _S("sql.write", "sql", "write", "Run SQL that changes data", "Run INSERT, UPDATE, DELETE, MERGE and DDL such as CREATE and DROP.",
       grants=("sql.execute", "warehouses.use", "catalog.read", "catalog.write"), requires=("sql.execute", "catalog.write"), implies=("sql.read",)),
    _S("catalog.read", "catalog", "read", "Browse the catalog", "List and describe catalogs, schemas, tables, volumes and Delta history.",
       grants=("catalog.read",), requires=("catalog.read",)),
    _S("catalog.write", "catalog", "write", "Change catalog objects", "Create, rename, comment, tag and delete catalogs, schemas, tables and volumes, and run Delta maintenance.",
       grants=("catalog.read", "catalog.write"), requires=("catalog.write",), implies=("catalog.read",)),
    _S("workspace.read", "workspace", "read", "Read workspace items", "Open notebooks, queries, dashboards, alerts and folders.",
       grants=("catalog.read",), requires=("catalog.read",)),
    _S("workspace.write", "workspace", "write", "Edit workspace items", "Create, edit, publish, move and delete notebooks, queries, dashboards and alerts.",
       grants=("catalog.read",), requires=("catalog.write",), implies=("workspace.read",)),
    _S("workspace.run", "workspace", "write", "Run notebooks", "Run notebook cells. Python and SQL need code.execute on the owner's role, %sh needs shell.execute as well.",
       grants=("catalog.read", "code.execute", "shell.execute"), requires=("code.execute",), implies=("workspace.read",), executes_code=True),
    _S("jobs.read", "jobs", "read", "See jobs and runs", "List jobs, read their definitions, runs and logs.",
       grants=("catalog.read",), requires=("catalog.read",)),
    _S("jobs.run", "jobs", "write", "Start jobs", "Start, cancel and retry runs of existing jobs. A run keeps the limits of the token: its SQL is read-only unless the token also holds sql.write.",
       grants=("catalog.read", "code.execute", "shell.execute", "sql.execute", "warehouses.use"), requires=("sql.execute",), implies=("jobs.read",), executes_code=True),
    _S("jobs.manage", "jobs", "write", "Create and edit jobs", "Create, change and delete jobs, including tasks that run code on the server.",
       grants=("catalog.read", "code.execute", "shell.execute", "sql.execute", "warehouses.use"), requires=("code.execute",), implies=("jobs.run",), executes_code=True),
    _S("dbt.read", "dbt", "read", "See dbt runs", "Read dbt models, docs and run results.", grants=("catalog.read",), requires=("catalog.read",)),
    _S("dbt.run", "dbt", "write", "Run dbt", "Start and cancel dbt runs, which build tables. The code runs on the server as the platform user.",
       grants=("catalog.read", "code.execute"), requires=("code.execute",), implies=("dbt.read",), executes_code=True),
    _S("ai.read", "ai", "read", "See AI assets", "List Vyx spaces, agents, skills, MCP servers, Playground conversations and evaluations.",
       grants=("catalog.read",), requires=("catalog.read",)),
    _S("ai.query", "ai", "write", "Ask Vyx and agents", "Chat with Vyx spaces, run agents and use the Playground. The answers run SQL as you, read-only unless the token holds sql.write.",
       grants=("catalog.read", "sql.execute", "warehouses.use"), requires=("sql.execute",), implies=("ai.read",)),
    _S("ai.manage", "ai", "write", "Build AI assets", "Create and edit Vyx spaces, agents, skills, MCP servers and evaluations, deploy agents and call MCP tools.",
       grants=("catalog.read", "catalog.write", "sql.execute", "warehouses.use", "code.execute"), requires=("code.execute",), implies=("ai.query",), executes_code=True),
    _S("gateway.query", "gateway", "write", "Call gateway models", "Send prompts to models through the AI gateway.", requires=("catalog.read",)),
    _S("ml.read", "ml", "read", "Read ML assets", "List models, experiments, runs, features and serving endpoints.", grants=("catalog.read",), requires=("catalog.read",)),
    _S("ml.write", "ml", "write", "Change ML assets", "Register models, log runs, edit experiments and models, and stop the feature server. Training and the feature store's definitions need the ml.run scope, serving endpoints the serving.manage scope.",
       grants=("catalog.read", "catalog.write"), requires=("catalog.write",), implies=("ml.read",)),
    _S("ml.run", "ml", "write", "Train models and run the feature store",
       "Start training runs, and create, apply, materialize and delete feature entities, views and services and start the feature server. Needs code.execute and catalog.write on the owner's role: these start processes on the server. Reading the source table of a run or a view also needs the catalog.read scope.",
       grants=("catalog.read", "catalog.write", "code.execute"), requires=("code.execute", "catalog.write"), implies=("ml.read",), executes_code=True),
    _S("serving.manage", "ml", "write", "Manage serving endpoints",
       "Create, edit, start and restart serving endpoints, and stop and delete them. Needs code.execute on the owner's role: the endpoint runs the model's code on the server.",
       grants=("catalog.read", "catalog.write", "code.execute"), requires=("code.execute",), implies=("ml.read",), executes_code=True),
    _S("ml.serve", "ml", "write", "Query served models", "Invoke serving endpoints and online features.", grants=("catalog.read",), requires=("catalog.read",), implies=("ml.read",)),
    _S("vector.query", "vector", "read", "Search AI search indexes", "List indexes and run vector, full-text and hybrid searches.", grants=("catalog.read",), requires=("catalog.read",)),
    _S("vector.manage", "vector", "write", "Manage AI search indexes", "Create and delete indexes, add and remove documents and sync them.",
       grants=("catalog.read", "catalog.write"), requires=("catalog.write",), implies=("vector.query",)),
    _S("docintel.read", "docintel", "read", "See Document Intelligence", "List projects, documents, parsed text, results, review queues, evaluations and statistics.",
       grants=("docintel.read", "catalog.read"), requires=("docintel.read",)),
    _S("docintel.run", "docintel", "write", "Run Document Intelligence", "Upload documents and parse, extract, classify, decide, process batches, work review items and run evaluations. Document text goes only to the models the workspace allows.",
       grants=("docintel.read", "docintel.run", "catalog.read"), requires=("docintel.run",), implies=("docintel.read",)),
    _S("docintel.manage", "docintel", "write", "Manage Document Intelligence", "Create and change projects, schemas, taxonomies, policies, review queues, retention and evaluation sets, and delete stored documents.",
       grants=("docintel.read", "docintel.run", "docintel.manage", "catalog.read"), requires=("docintel.manage",), implies=("docintel.run",)),
    _S("graph.read", "graph", "read", "Read the knowledge graph", "Search assets, follow relationships and read glossary terms.", grants=("catalog.read",), requires=("catalog.read",)),
    _S("quality.read", "quality", "read", "See data quality results", "Read suites, contracts, anomaly monitors, data profiles and their results.", grants=("catalog.read",), requires=("catalog.read",)),
    _S("quality.run", "quality", "write", "Run quality checks", "Run suites, profile tables, check contracts and collect monitor data.",
       grants=("catalog.read", "sql.execute", "warehouses.use"), requires=("sql.execute",), implies=("quality.read",)),
    _S("quality.manage", "quality", "write", "Manage quality rules", "Create, edit and delete suites, contracts, monitors and data profiles.",
       grants=("catalog.read", "catalog.write", "sql.execute", "warehouses.use"), requires=("catalog.write",), implies=("quality.run",)),
    _S("export.download", "export", "read", "Download results", "Export query results and grid rows to files. Data policies still apply.",
       grants=("catalog.read", "sql.execute", "warehouses.use"), requires=("sql.execute",)),
    _S("secrets.use", "secrets", "write", "Use secrets in runs", "Let a notebook, a job or a SQL statement use a secret by reference, including the SQL function secret(). The value is never shown to the token, and listing or revealing secrets is not covered.",
       requires=("catalog.read",)),
    _S("notifications.read", "notifications", "read", "Read notifications", "Read the inbox and notification destinations.", requires=("catalog.read",)),
    _S("notifications.manage", "notifications", "write", "Manage notifications", "Mark notifications read, and create, test and delete destinations.", requires=("catalog.write",), implies=("notifications.read",)),
    _S("git.read", "git", "read", "Read Git folders", "List repositories, branches, files and status.", requires=("catalog.read",)),
    _S("git.write", "git", "write", "Change Git folders", "Commit, push, pull, branch and edit files, and attach credentials the owner may use.", requires=("catalog.write",), implies=("git.read",)),
    _S("compute.read", "compute", "read", "See compute", "List engines, warehouses, serverless pools, cloud connections and remote hosts.", requires=("catalog.read",)),
    _S("compute.manage", "compute", "admin", "Manage compute", "Start, stop, create and configure engines, warehouses, serverless pools, cloud connections and hosts.",
       grants=("engines.manage", "warehouses.manage", "warehouses.use"), requires=("engines.manage",), implies=("compute.read",)),
    _S("lakebase.read", "lakebase", "read", "See Managed PostgreSQL", "List Managed PostgreSQL instances, databases, extensions, backups, Data API settings and connection details. Credentials and secrets are never shown.",
       requires=("catalog.read",)),
    _S("lakebase.manage", "lakebase", "admin", "Manage Managed PostgreSQL", "Install extensions, run and restore backups, issue and revoke database credentials, configure the Data API, pooler and TLS, and stop sessions.",
       grants=("engines.manage",), requires=("engines.manage",), implies=("lakebase.read", "lakebase.credentials")),
    _S("lakebase.credentials", "lakebase", "write", "Manage your database logins", "Create, rotate and revoke the Managed PostgreSQL database logins you own (read-only or read-write, limited to schemas you choose). A password is shown once, in the answer. The logins connect with native PostgreSQL clients, so data policies of the SQL editor do not apply to them.",
       grants=("sql.execute",), requires=("sql.execute",), implies=("lakebase.read",)),
    _S("lakebase.data.read", "lakebase", "read", "Read through the Data API", "Read rows through the Managed PostgreSQL Data API (GET /api/lakebase/{instance}/rest). PostgreSQL still applies the roles and row-level security of the token's owner.",
       grants=("catalog.read",), requires=("catalog.read",)),
    _S("lakebase.data.write", "lakebase", "write", "Write through the Data API", "Insert, update and delete rows and call functions through the Managed PostgreSQL Data API. PostgreSQL still applies the roles and row-level security of the token's owner.",
       grants=("catalog.read", "catalog.write"), requires=("catalog.write",), implies=("lakebase.data.read",)),
    _S("apps.read", "apps", "read", "See hosted apps", "List hosted apps and their status.", requires=("catalog.read",)),
    _S("apps.use", "apps", "write", "Use hosted apps", "Open and call hosted apps through their proxy.", requires=("catalog.read",), implies=("apps.read",)),
    _S("apps.manage", "apps", "write", "Manage hosted apps", "Create, deploy, start, restart and edit hosted apps and their source, and stop and delete them. Needs apps.create on the owner's role; the app runs on the server.",
       grants=("apps.create",), requires=("apps.create",), implies=("apps.use",), executes_code=True),
    _S("ingest.read", "ingest", "read", "See ingestion pipelines", "List pipelines and their runs.", requires=("catalog.read",)),
    _S("ingest.write", "ingest", "write", "Run and edit ingestion", "Create, edit, run and delete ingestion pipelines and uploads.", requires=("catalog.write",), implies=("ingest.read",)),
    _S("governance.read", "governance", "read", "See governance rules", "Read data policies, PII findings, shares and access lists.", grants=("catalog.read",), requires=("catalog.read",)),
    _S("governance.manage", "governance", "admin", "Change governance rules", "Change data policies, grants, access lists, shares and PII settings, and erase personal data.",
       grants=("catalog.read", "catalog.write", "pii.erase"), requires=("catalog.write",), implies=("governance.read",)),
    _S("admin.read", "admin", "admin", "Read administration", "Read users, groups, roles, workspace settings, audit log, AI activity, metrics, environments, backups and the secrets list.",
       grants=("audit.read", "metrics.read", "secrets.read", "catalog.read", "ai.activity.read", "identity.read", "diagnostics.read", "diagnostics.users.read"), requires=("admin.manage",), restricted=True),
    _S("admin.manage", "admin", "admin", "Administer the workspace",
       "Everything an administrator can do in the workspace except what scoped tokens can never do: create tokens, reveal secret values, open legal access to AI content, rotate encryption keys or use the account console.",
       grants=("admin.manage", "identity.manage", "identity.read", "audit.read", "metrics.read", "secrets.read", "secrets.manage", "pii.erase", "engines.manage", "warehouses.manage", "warehouses.use",
               "sql.execute", "code.execute", "catalog.read", "catalog.write", "catalog.admin", "ai.governance.manage", "ai.activity.read", "diagnostics.read", "diagnostics.users.read", "diagnostics.manage"),
       requires=("admin.manage",), restricted=True),
    _S("access_requests.read", "access_requests", "read", "Read access requests", "List and open the requests people made through the public request form (names, work emails, companies and what they wrote).",
       grants=("access_requests.read",), requires=("access_requests.read",), restricted=True),
    _S("access_requests.manage", "access_requests", "admin", "Decide access requests",
       "Approve (which creates an invitation with the account's default role and may send the email), decline and delete access requests. Nothing else in the account console.",
       grants=("access_requests.read", "access_requests.manage"), requires=("access_requests.manage",), implies=("access_requests.read",), restricted=True),
)
# Administering includes everything else a token can be given (the administrator tick is what guards it), except the account's access requests, which are account administration.
SCOPES = tuple(replace(s, implies=tuple(o.id for o in SCOPES if o.id != s.id and o.area != "access_requests")) if s.id == "admin.manage" else s for s in SCOPES)
BY_ID: dict[str, Scope] = {s.id: s for s in SCOPES}
AREA_IDS = {a.id for a in AREAS}

_READ_SCOPES = ("catalog.read", "workspace.read", "jobs.read", "dbt.read", "ai.read", "ml.read", "graph.read", "quality.read", "git.read", "apps.read", "compute.read",
                "ingest.read", "notifications.read", "docintel.read", "lakebase.read")


@dataclass(frozen=True)
class Preset:
    id: str
    label: str
    description: str
    scopes: tuple[str, ...] = ()
    all_permissions: bool = False
    warning: str | None = None


PRESETS: tuple[Preset, ...] = (
    Preset("readonly", "Read-only", "Look at everything, change nothing. Every POST, PUT, PATCH and DELETE is refused.", _READ_SCOPES),
    Preset("analyst", "Analyst", "Read-only plus read-only SQL and downloads.", _READ_SCOPES + ("sql.read", "export.download")),
    Preset("developer", "Developer", "Build in the workspace: edit and run notebooks, jobs and dbt, change tables and use Git.",
           _READ_SCOPES + ("workspace.write", "workspace.run", "jobs.manage", "dbt.run", "sql.write", "catalog.write", "git.write")),
    Preset("automation", "Automation and CI", "Start jobs and dbt runs and run read-only SQL. Nothing else.",
           ("jobs.read", "jobs.run", "dbt.read", "dbt.run", "catalog.read", "sql.read")),
    Preset("custom", "Custom", "Pick the scopes yourself."),
    Preset("all", "All permissions of my account", "The token can do whatever you can, including everything you are allowed to administer.", (), True,
           "Anyone who has this token can act as you. Use a narrower preset unless you really need this, and set a short expiry."),
)
PRESET_BY_ID = {p.id: p for p in PRESETS}


@dataclass(frozen=True)
class RateClass:
    id: str
    label: str
    description: str
    multiplier: float


RATE_CLASSES: tuple[RateClass, ...] = (
    RateClass("standard", "Standard", "Same limits as a signed-in person.", 1.0),
    RateClass("restricted", "Restricted", "A quarter of the workspace limits, counted for this token alone.", 0.25),
    RateClass("minimal", "Minimal", "One twentieth of the workspace limits, counted for this token alone.", 0.05),
)
RATE_BY_ID = {r.id: r for r in RATE_CLASSES}
EXPIRY_PRESET_DAYS = (7, 30, 90, 365)

# Routes any scoped token may call: who am I, health, and the registry itself.
ALWAYS_ALLOWED: tuple[tuple[str, str], ...] = (
    ("GET", "/api/settings/whoami"), ("GET", "/api/health"), ("GET", "/api/auth/me"), ("GET", "/api/auth/status"), ("GET", "/api/auth/scopes"),
    ("GET", "/api/2.0/preview/scim/v2/Me"),  # SCIM "who am I": the caller's own record (Databricks: any token)
    ("GET", "/api/sandbox/status"),  # whether code runs in a sandbox: the notebook and app pages show it to everyone; administrator details are gated by the route
)


@dataclass(frozen=True)
class Rule:
    methods: str  # R reads (GET, HEAD), W changes (everything else, WebSockets included), * both
    human: str  # /api/x/** is a prefix, {x} one path segment
    needs: tuple[str, ...]  # every one of these scopes must be held
    regex: re.Pattern[str] = field(compare=False, default=re.compile(""))


def _compile(human: str) -> re.Pattern[str]:
    prefix = human.endswith("/**")
    base = human[:-3] if prefix else human
    body = "".join("[^/]+" if part in ("{id}", "{name}") else re.escape(part) for part in re.split(r"(\{id\}|\{name\})", base))
    return re.compile("^" + body + ("(/.*)?$" if prefix else "$"))


def _rule(methods: str, human: str, *needs: str, pattern: str | None = None) -> Rule:
    return Rule(methods, human, needs, re.compile(pattern) if pattern else _compile(human))


# MLflow searches and batch reads are POSTs that change nothing: they need the read scope (and the coarse role gate lets read-only roles send them, see app.auth.rbac).
MLFLOW_READ_POSTS = re.compile(r"^/api/(2\.0|3\.0)/mlflow/(runs/search|experiments/search|logged-models/search|traces/(search|metrics|calculate-filter-correlation|batchGetInfos)"
                               r"|registered-models/get-latest-versions)$")


# First match wins, so the specific rules come before the prefix rules. A request no rule matches is denied.
RULES: tuple[Rule, ...] = (
    # secrets: use by reference only
    _rule("W", "/api/secrets/use", "secrets.use"),
    _rule("W", "/api/secrets/{id}/reveal", NEVER),
    _rule("R", "/api/secrets/**", "admin.read"),
    _rule("W", "/api/secrets/**", "admin.manage"),
    # the code sandbox: its state is open to any signed-in token (ALWAYS_ALLOWED); its settings are administration
    _rule("R", "/api/sandbox/**", "admin.read"),
    _rule("W", "/api/sandbox/**", "admin.manage"),
    # sql, history, export
    _rule("W", "/api/sql/execute", "sql.read"),
    _rule("W", "/api/sql/cancel", "sql.read"),
    _rule("R", "/api/sql/ai-functions", "sql.read"),
    _rule("W", "/api/warehouses/{id}/execute", "sql.read"),
    _rule("W", "/api/explain", "sql.read"),
    _rule("R", "/api/history/**", "sql.read"),
    _rule("W", "/api/export/query", "export.download", "sql.read"),
    _rule("*", "/api/export/**", "export.download"),
    # catalog and data
    _rule("R", "/api/catalog/grants/**", "governance.read"),
    _rule("W", "/api/catalog/grants/**", "governance.manage"),
    _rule("W", "/api/catalog/describe", "sql.read"),
    _rule("W", "/api/catalog/recents", "workspace.write"),
    _rule("W", "/api/catalog/favorites", "workspace.write"),
    _rule("R", "/api/catalog/**", "catalog.read"),
    _rule("W", "/api/catalog/**", "catalog.write"),
    # what a notebook or job's code reaches through the kernel credential (dbutils.fs, open_volume(), table()): volume files, and table rows as sql() reads them.
    # These reads are POSTs, so they also need sql.read (like sql() itself): the Read-only preset, which holds only GET scopes, never reaches them.
    _rule("W", "/api/kernel/volumes/{list|read|stat}", "catalog.read", "sql.read", pattern=r"^/api/kernel/volumes/(list|read|stat)$"),
    _rule("W", "/api/kernel/volumes/{write|delete|mkdir}", "catalog.write", pattern=r"^/api/kernel/volumes/(write|delete|mkdir)$"),
    _rule("W", "/api/kernel/tables/read", "sql.read"),
    _rule("R", "/api/delta/**", "catalog.read"),
    _rule("W", "/api/delta/**", "catalog.write"),
    _rule("R", "/api/maintenance/**", "catalog.read"),
    _rule("W", "/api/maintenance/**", "catalog.write"),
    _rule("R", "/api/lineage/**", "catalog.read"),
    _rule("R", "/api/discover/**", "catalog.read"),
    _rule("W", "/api/discover/**", "catalog.write"),
    _rule("R", "/api/marketplace/**", "catalog.read"),
    _rule("W", "/api/marketplace/**", "catalog.write"),
    _rule("W", "/api/uc/install", "compute.manage"),
    _rule("W", "/api/uc/start", "compute.manage"),
    _rule("W", "/api/uc/stop", "compute.manage"),
    _rule("R", "/api/uc/**", "catalog.read"),
    _rule("W", "/api/uc/**", "catalog.write"),
    # governance
    _rule("R", "/api/policies/**", "governance.read"),
    _rule("W", "/api/policies/**", "governance.manage"),
    _rule("R", "/api/pii/**", "governance.read"),
    _rule("W", "/api/pii/**", "governance.manage"),
    _rule("R", "/api/sharing/**", "governance.read"),
    _rule("W", "/api/sharing/**", "governance.manage"),
    _rule("R", "/api/ml-permissions/**", "governance.read"),
    _rule("W", "/api/ml-permissions/**", "governance.manage"),
    _rule("R", "/api/warehouses/{id}/permissions", "governance.read"),
    _rule("W", "/api/warehouses/{id}/permissions", "governance.manage"),
    # workspace
    _rule("W", "/api/dashboards/query", "workspace.read", "sql.read"),
    _rule("W", "/api/dashboards/{id}/datasets/{id}/run", "workspace.read", "sql.read"),
    _rule("W", "/api/dashboards/{id}/insights", "workspace.read", "sql.read", "ai.query"),
    _rule("R", "/api/dashboards/**", "workspace.read"),
    _rule("W", "/api/dashboards/**", "workspace.write"),
    _rule("W", "/api/workspace/notebooks/{id}/run", "workspace.run"),
    _rule("W", "/api/workspace/notebooks/run-child", "workspace.run"),
    _rule("W", "/api/workspace/notebooks/{id}/comments/**", "workspace.write"),  # a signed-in person with CAN READ may comment (the role gate); a token that can only read never writes
    _rule("*", "/api/workspace/notebooks/{id}/kernel/**", "workspace.run"),
    _rule("R", "/api/workspace/**", "workspace.read"),
    _rule("W", "/api/workspace/**", "workspace.write"),
    _rule("W", "/api/queries/{id}/summarize", "ai.query"),
    _rule("R", "/api/queries/**", "workspace.read"),
    _rule("W", "/api/queries/**", "workspace.write"),
    _rule("R", "/api/query-assets/**", "workspace.read"),
    _rule("W", "/api/query-assets/**", "workspace.write"),
    _rule("R", "/api/alerts/**", "workspace.read"),
    _rule("W", "/api/alerts/**", "workspace.write"),
    _rule("R", "/api/home/**", "workspace.read"),
    _rule("R", "/api/learn/**", "workspace.read"),
    _rule("W", "/api/learn/**", "workspace.write"),
    _rule("R", "/api/help/**", "workspace.read"),
    _rule("R", "/api/about/**", "workspace.read"),
    _rule("W", "/api/prep/{analyze|distinct|preview|sql}", "sql.read", pattern=r"^/api/prep/(analyze|distinct|preview|sql)$"),
    _rule("W", "/api/prep/{run|save}", "workspace.write", "sql.write", pattern=r"^/api/prep/(run|save)$"),
    _rule("R", "/api/prep/**", "workspace.read"),
    _rule("W", "/api/prep/**", "workspace.write"),
    # jobs, dbt
    _rule("R", "/api/run-detail/**", "ml.read"),
    _rule("W", "/api/jobs/{schedule/preview|file-arrival/check|runs/{id}/{cancel|retry}|{id}/{run|favorite}}", "jobs.run",
          pattern=r"^/api/jobs/(schedule/preview|file-arrival/check|runs/[^/]+/(cancel|retry)|[^/]+/(run|favorite))$"),
    _rule("R", "/api/jobs/**", "jobs.read"),
    _rule("W", "/api/jobs/**", "jobs.manage"),
    # the Databricks-compatible Jobs API (routers/jobs_api.py): run-now, cancel, cancel-all and repair start or stop runs of existing jobs; submit, create, update, reset, delete and run delete change what exists
    _rule("W", "/api/2.1/jobs/{run-now|runs/cancel|runs/cancel-all|runs/repair}", "jobs.run", pattern=r"^/api/2\.1/jobs/(run-now|runs/(cancel|cancel-all|repair))$"),
    _rule("R", "/api/2.1/jobs/**", "jobs.read"),
    _rule("W", "/api/2.1/jobs/**", "jobs.manage"),
    _rule("R", "/api/dbt/**", "dbt.read"),
    _rule("W", "/api/dbt/**", "dbt.run"),
    # AI
    _rule("W", "/api/gateway/models/{id}/query", "gateway.query"),
    _rule("R", "/api/gateway/models", "gateway.query"),
    _rule("R", "/api/gateway/**", "admin.read"),
    _rule("W", "/api/gateway/**", "admin.manage"),
    # AI governance and AI data protection: policy and activity need an administrator scope; key custody and legal access are for sessions only
    _rule("*", "/api/ai-protection/legal-access/**", NEVER),
    _rule("*", "/api/ai-protection/rotate/**", NEVER),
    _rule("*", "/api/ai-protection/erase-user", NEVER),
    _rule("*", "/api/ai-protection/export-recovery-bundle", NEVER),
    _rule("*", "/api/ai-protection/import-recovery-bundle", NEVER),
    _rule("*", "/api/ai-protection/provider/**", NEVER),
    _rule("R", "/api/ai-protection/**", "admin.read"),
    _rule("W", "/api/ai-protection/**", "admin.manage"),
    _rule("R", "/api/ai-governance/**", "admin.read"),  # includes activity and effective: admin.read holds ai.activity.read
    _rule("W", "/api/ai-governance/**", "admin.manage"),
    _rule("W", "/api/agents/{id}/{run|invoke}", "ai.query", pattern=r"^/api/agents/[^/]+/(run|invoke)$"),
    _rule("R", "/api/agents/**", "ai.read"),
    _rule("W", "/api/agents/**", "ai.manage"),
    _rule("W", "/api/ai/generate-sql", "ai.query"),
    _rule("R", "/api/ai/**", "ai.read"),
    _rule("R", "/api/playground/**", "ai.read"),
    _rule("W", "/api/playground/**", "ai.query"),
    _rule("W", "/api/vyx/{editor, messages, conversations and space chat calls}", "ai.query",
          pattern=r"^/api/vyx/(editor/(classify|turn|chats(/[^/]+)?)|messages/[^/]+/(feedback|review)|conversations/[^/]+(/stop)?|spaces/[^/]+/(chat|run|view))$"),
    _rule("R", "/api/vyx/**", "ai.read"),
    _rule("W", "/api/vyx/**", "ai.manage"),
    _rule("R", "/api/evals/**", "ai.read"),
    _rule("W", "/api/evals/**", "ai.manage"),
    _rule("R", "/api/skills/**", "ai.read"),
    _rule("W", "/api/skills/**", "ai.manage"),
    _rule("R", "/api/mcp/**", "ai.read"),
    _rule("W", "/api/mcp/**", "ai.manage"),
    # ML
    _rule("W", "/api/serving/{name}/invocations", "ml.serve"),
    _rule("W", "/api/features/{online|historical}", "ml.serve", pattern=r"^/api/features/(online|historical)$"),
    _rule("W", "/api/ml-feedback", "ml.serve"),
    _rule("R", "/api/serving/**", "ml.read"),
    _rule("W", "/api/serving/**", "serving.manage"),
    _rule("R", "/api/models/**", "ml.read"),
    _rule("W", "/api/models/**", "ml.write"),
    _rule("W", "/api/experiments/train", "ml.run"),
    _rule("R", "/api/experiments/**", "ml.read"),
    _rule("W", "/api/experiments/**", "ml.write"),
    _rule("R", "/api/features/**", "ml.read"),
    _rule("W", "/api/features/{entities|views|services|apply|materialize|server/start}", "ml.run", pattern=r"^/api/features/(entities|views|services|apply|materialize|server/start)$"),
    _rule("W", "/api/features/{entities|views|services}/{name}", "ml.run", pattern=r"^/api/features/(entities|views|services)/[^/]+$"),
    _rule("W", "/api/features/**", "ml.write"),
    # the MLflow tracking API of this workspace (app.ml.gateway): the same scopes as the /api/experiments and /api/models routes it stands next to
    _rule("W", "/api/{2.0|3.0}/mlflow searches and batch reads", "ml.read", pattern=MLFLOW_READ_POSTS.pattern),
    _rule("R", "/api/{2.0|3.0}/mlflow/**", "ml.read", pattern=r"^/api/(2\.0|3\.0)/mlflow(/.*)?$"),
    _rule("W", "/api/{2.0|3.0}/mlflow/**", "ml.write", pattern=r"^/api/(2\.0|3\.0)/mlflow(/.*)?$"),
    _rule("R", "/api/2.0/mlflow-artifacts/**", "ml.read"),
    _rule("W", "/api/2.0/mlflow-artifacts/**", "ml.write"),
    _rule("R", "/api/vector/**", "vector.query"),
    _rule("W", "/api/vector/indexes/{name}/query", "vector.query"),
    _rule("W", "/api/vector/**", "vector.manage"),
    # document intelligence
    _rule("W", "/api/docintel/{parse, extract, classify, decide, process, ingest, uploads, validation, runs, reviews, batches, training and evaluation runs}", "docintel.run",
          pattern=r"^/api/docintel/(parse|extract|classify|decide|process|ingest|documents|documents/register|policies/simulate|(schemas|taxonomies|policies)/validate|expressions/check|runs/[^/]+/cancel|review/items/[^/]+/(actions|claim)|"
                  r"batches|batches/[^/]+/(cancel|pause|resume|retry)|eval/sets/[^/]+/runs|eval/runs/[^/]+/cancel|taxonomies/[^/]+/train)$"),
    _rule("R", "/api/docintel/**", "docintel.read"),
    _rule("W", "/api/docintel/**", "docintel.manage"),
    _rule("R", "/api/graph/**", "graph.read"),
    _rule("W", "/api/graph/**", "catalog.write"),
    # quality
    _rule("W", "/api/quality/{profile and suite runs}", "quality.run", pattern=r"^/api/quality/(profile|suites/[^/]+/run)$"),
    _rule("W", "/api/contracts/{checks}", "quality.run", pattern=r"^/api/contracts/(check|[^/]+/(check|consumers/refresh))$"),
    _rule("W", "/api/anomalies/{collect and acknowledge}", "quality.run", pattern=r"^/api/anomalies/(monitors/[^/]+/collect|[^/]+/acknowledge)$"),
    _rule("W", "/api/profiling/{run}", "quality.run", pattern=r"^/api/profiling/[^/]+/[^/]+/[^/]+/run$"),
    _rule("R", "/api/quality/**", "quality.read"),
    _rule("R", "/api/contracts/**", "quality.read"),
    _rule("R", "/api/anomalies/**", "quality.read"),
    _rule("R", "/api/profiling/**", "quality.read"),
    _rule("W", "/api/quality/**", "quality.manage"),
    _rule("W", "/api/contracts/**", "quality.manage"),
    _rule("W", "/api/anomalies/**", "quality.manage"),
    _rule("W", "/api/profiling/**", "quality.manage"),
    # notifications and webhooks
    _rule("*", "/api/notifications/mail-server", "admin.manage", pattern=r"^/api/notifications/mail-server$"),
    _rule("R", "/api/notifications/**", "notifications.read"),
    _rule("W", "/api/notifications/**", "notifications.manage"),
    _rule("R", "/api/settings/notification-destinations/**", "notifications.read"),
    _rule("W", "/api/settings/notification-destinations/**", "notifications.manage"),
    _rule("R", "/api/outbound-webhooks/**", "admin.read"),
    _rule("W", "/api/outbound-webhooks/**", "admin.manage"),
    # git, ingestion
    _rule("R", "/api/git/**", "git.read"),
    _rule("W", "/api/git/**", "git.write"),
    _rule("R", "/api/ingestion/**", "ingest.read"),
    _rule("W", "/api/ingestion/**", "ingest.write"),
    # compute
    _rule("R", "/api/engines/**", "compute.read"),
    _rule("W", "/api/engines/**", "compute.manage"),
    _rule("R", "/api/warehouses/**", "compute.read"),
    _rule("W", "/api/warehouses/**", "compute.manage"),
    _rule("R", "/api/lakebase/{id}/rest/**", "lakebase.data.read"),
    _rule("W", "/api/lakebase/{id}/rest/**", "lakebase.data.write"),
    _rule("W", "/api/lakebase/{id}/connect/credentials/**", "lakebase.credentials"),
    _rule("R", "/api/lakebase/**", "lakebase.read"),
    _rule("W", "/api/lakebase/**", "lakebase.manage"),
    _rule("R", "/api/compute/**", "compute.read"),
    _rule("R", "/api/serverless/**", "compute.read"),
    _rule("W", "/api/serverless/pools/{id}/run", "compute.manage", "workspace.run"),  # runs a person's own Python, dbt or shell on the pool: the token also needs a scope that carries code.execute (the route asks again)
    _rule("W", "/api/serverless/**", "compute.manage"),
    _rule("R", "/api/instances/**", "compute.read"),
    _rule("W", "/api/instances/**", "compute.manage"),
    _rule("R", "/api/clouds/**", "compute.read"),
    _rule("W", "/api/clouds/**", "compute.manage"),
    _rule("R", "/api/remote/**", "compute.read"),
    _rule("W", "/api/remote/**", "compute.manage"),
    # the Databricks-compatible Clusters API (routers/clusters_api.py)
    _rule("R", "/api/2.1/clusters/**", "compute.read"),
    _rule("W", "/api/2.1/clusters/**", "compute.manage"),
    # hosted apps
    _rule("*", "/api/apps/{id}/proxy/**", "apps.use", pattern=r"^/api/apps/[^/]+/proxy(/.*)?$"),
    _rule("R", "/api/apps/{id}/{env|files}", "apps.manage", pattern=r"^/api/apps/[^/]+/(env|files(/.*)?)$"),
    _rule("R", "/api/apps/**", "apps.read"),
    _rule("W", "/api/apps/**", "apps.manage"),
    # the people and group picker (names only, searched, capped): the same scope as reading workspace items, since sharing them is why it exists
    _rule("R", "/api/directory/**", "workspace.read"),
    # administration, environments and the account
    _rule("R", "/api/environment/current", "workspace.read"),
    _rule("R", "/api/environments", "workspace.read"),
    _rule("R", "/api/environment/**", "admin.read"),
    _rule("W", "/api/environment/**", "admin.manage"),
    _rule("R", "/api/environments/**", "admin.read"),
    _rule("W", "/api/environments/**", "admin.manage"),
    _rule("R", "/api/account/access-requests/**", "access_requests.read"),  # the one part of the console a scope may open: its handlers check the owner's own account permission of the same name
    _rule("W", "/api/account/access-requests/**", "access_requests.manage"),
    _rule("*", "/api/account/**", NEVER),  # account permissions never come through a scoped token (rbac.account_permissions); the console is for sessions
    _rule("R", "/api/rbac/registry", "workspace.read"),
    _rule("R", "/api/rbac/roles", "workspace.read"),
    _rule("R", "/api/rbac/**", "admin.read"),
    _rule("W", "/api/rbac/**", "admin.manage"),
    _rule("R", "/api/auth/users", "admin.read"),
    _rule("*", "/api/auth/**", NEVER),
    _rule("W", "/api/settings/service-principals/{id}/secrets/**", NEVER),  # OAuth secrets are credentials: only a session creates or revokes them (routers/sp_secrets.py); listing follows /api/settings/**
    _rule("R", "/api/2.0/accounts/servicePrincipals/**", "admin.read"),  # the Databricks workspace style Service Principal Secrets API (routers/sp_secrets.py)
    _rule("W", "/api/2.0/accounts/servicePrincipals/**", NEVER),
    _rule("*", "/api/2.0/accounts/{id}/servicePrincipals/**", NEVER),  # the account style (account/api_sp_secrets.py): account permissions never come through a scoped token
    _rule("R", "/api/settings/**", "admin.read"),
    _rule("W", "/api/settings/**", "admin.manage"),
    _rule("R", "/api/2.0/preview/scim/v2/**", "admin.read"),  # the Databricks SCIM API (routers/scim.py); /Me is in ALWAYS_ALLOWED
    _rule("W", "/api/2.0/preview/scim/v2/**", "admin.manage"),
    # the Databricks account SCIM API (account/api_scim.py, control plane): unlike the rest of the console a scoped token may use it, with the same scopes as the workspace SCIM API; the handlers judge the
    # owner's own account admin standing (`access.holds_account_admin`) and every guard behind a write still sees the token's cap, so what only an account admin may touch stays out of reach
    _rule("R", "/api/{2.0|2.1}/accounts/{id}/scim/v2/**", "admin.read", pattern=r"^/api/2\.[01]/accounts/[^/]+/scim/v2(/.*)?$"),
    _rule("W", "/api/{2.0|2.1}/accounts/{id}/scim/v2/**", "admin.manage", pattern=r"^/api/2\.[01]/accounts/[^/]+/scim/v2(/.*)?$"),
    _rule("R", "/api/2.0/ip-access-lists/**", "admin.read"),  # the Databricks IP Access Lists API (account/api_ip_access.py): the handlers also need the account admin role, which a scoped token never holds
    _rule("W", "/api/2.0/ip-access-lists/**", "admin.manage"),
    _rule("R", "/api/2.0/workspace-conf", "admin.read"),  # the Databricks workspace-conf API (routers/workspace_conf.py): the two download toggles
    _rule("W", "/api/2.0/workspace-conf", "admin.manage"),
    _rule("W", "/api/diagnostics/{client-events|reports|me/preferences}", NEVER, pattern=r"^/api/diagnostics/(client-events|reports|me/preferences)$"),  # browser-only calls: a person's own events and reports
    _rule("R", "/api/diagnostics/{client-config|me/export}", NEVER, pattern=r"^/api/diagnostics/(client-config|me/export)$"),
    _rule("R", "/api/diagnostics/**", "admin.read"),
    _rule("W", "/api/diagnostics/**", "admin.manage"),
    _rule("*", "/api/onboarding/**", NEVER),  # the setup companion is for people in a browser: it keeps personal tour state and runs actions with the caller's own permissions
    _rule("R", "/api/ops/**", "admin.read"),
    _rule("W", "/api/ops/**", "admin.manage"),
    _rule("R", "/api/metrics", "admin.read"),
    _rule("R", "/api/quotas/**", "admin.read"),
    _rule("W", "/api/quotas/**", "admin.manage"),
    _rule("R", "/api/backups/**", "admin.read"),
    _rule("W", "/api/backups/**", "admin.manage"),
)

# ----------------------------------------------------------------------------------------------- expansion and validation


def validate(ids: list[str] | tuple[str, ...]) -> list[str]:
    """The ids de-duplicated in registry order. Raises ScopeError for an unknown id; `*` is not a scope and is handled by the callers."""
    wanted = set(ids)
    unknown = sorted(wanted - BY_ID.keys())
    if unknown:
        raise ScopeError(f"Unknown scope{'s' if len(unknown) > 1 else ''}: {', '.join(unknown)}. See GET /api/auth/scopes for the list.")
    return [s.id for s in SCOPES if s.id in wanted]


def expand(ids: list[str] | tuple[str, ...] | set[str] | frozenset[str]) -> frozenset[str]:
    """The ids plus everything they imply, transitively."""
    seen: set[str] = set()
    todo = [i for i in ids if i in BY_ID]
    while todo:
        i = todo.pop()
        if i not in seen:
            seen.add(i)
            todo.extend(BY_ID[i].implies)
    return frozenset(seen)


def risk_of(effective: frozenset[str] | set[str], full: bool = False) -> str:
    if full:
        return "admin"
    worst = 0
    for i in effective:
        worst = max(worst, LEVELS.index(BY_ID[i].level))
    return LEVELS[worst]


def grantable(perms: set[str] | frozenset[str], *, admin_ok: bool) -> list[str]:
    """Scope ids a creator holding `perms` may put on a token. Administrator scopes need `admin_ok` (policy allows it, owner is an administrator)."""
    return [s.id for s in SCOPES if set(s.requires) <= perms and (admin_ok or not s.restricted)]


def permission_cap(effective: frozenset[str] | set[str]) -> frozenset[str]:
    out: set[str] = set()
    for i in effective:
        out.update(BY_ID[i].grants)
    return frozenset(out)


def preview_warnings(effective: frozenset[str], full: bool) -> list[str]:
    out: list[str] = []
    if full:
        out.append("This token acts with every permission its owner has, administrator rights included.")
        return out
    code = sorted(i for i in effective if BY_ID[i].executes_code)
    if code:
        out.append("Runs code on the server: " + ", ".join(code) + ".")
    if any(BY_ID[i].restricted for i in effective):
        out.append("Includes administrator access.")
    if "sql.write" in effective:
        out.append("Can change and drop data through SQL.")
    return out


# ----------------------------------------------------------------------------------------------- grant of one token


@dataclass(frozen=True)
class Grant:
    token_id: str
    principal_id: str
    scopes: frozenset[str]  # expanded
    full: bool  # legacy or all-permissions: no scope restriction
    legacy: bool = False
    rate_class: str = "standard"
    permissions: frozenset[str] = field(default_factory=frozenset)

    def sql_write(self) -> bool:
        return self.full or "sql.write" in self.scopes

    def covers(self, needs: tuple[str, ...]) -> bool:
        return self.full or all(n in self.scopes for n in needs)


def make_grant(token_id: str, principal_id: str, scopes: list[str] | None, rate_class: str = "standard") -> Grant:
    """`scopes` None is a legacy token, ["*"] an all-permissions token."""
    if scopes is None or ALL in scopes:
        return Grant(token_id, principal_id, frozenset(), True, scopes is None, rate_class)
    eff = expand(scopes)
    return Grant(token_id, principal_id, eff, False, False, rate_class, permission_cap(eff))


def grant_of(principal: dict[str, Any] | None) -> Grant | None:
    """The grant attached to a principal that authenticated with a token (see settings_store.authenticate_token), else None."""
    info = (principal or {}).get("token")
    if not info:
        return None
    return make_grant(info["id"], principal["id"], None if info["legacy"] else info["scopes"], info.get("rate_class", "standard"))


# ----------------------------------------------------------------------------------------------- route gate


def _norm(path: str) -> str:
    return path.rstrip("/") or "/"


def _method_class(method: str) -> str:
    return "R" if method in ("GET", "HEAD") else "W"


def match_rule(method: str, path: str) -> Rule | None:
    cls, path = _method_class(method), _norm(path)
    for rule in RULES:
        if rule.methods in (cls, "*") and rule.regex.match(path):
            return rule
    return None


def route_needs(method: str, path: str) -> tuple[str, ...] | None:
    """Scopes (all required) a request needs; () for an always-allowed route; None when no rule covers the route."""
    if (method if method != "HEAD" else "GET", _norm(path)) in ALWAYS_ALLOWED:
        return ()
    rule = match_rule(method, path)
    return None if rule is None else rule.needs


def authorize_route(grant: Grant, method: str, path: str) -> tuple[str, tuple[str, ...]] | None:
    """None when the token may make this request, else (reason, needed scopes). Fails closed for routes without a rule."""
    if grant.full:
        return None
    needs = route_needs(method, path)
    if needs is None:
        return ("This API token's scopes do not cover this route. Scoped tokens are denied everything that is not mapped to a scope.", ())
    missing = tuple(n for n in needs if n not in grant.scopes)
    if not missing:
        return None
    if NEVER in needs:
        return ("This action cannot be done with an API token that has a limited scope. Sign in to the web app instead.", ())
    return (f"This API token's scopes do not allow this action. It needs: {', '.join(missing)}", missing)


# ----------------------------------------------------------------------------------------------- the running request


_active: ContextVar[Grant | None] = ContextVar("token_grant", default=None)


def bind(grant: Grant | None) -> Token[Grant | None]:
    return _active.set(grant)


def unbind(token: Token[Grant | None]) -> None:
    _active.reset(token)


@contextmanager
def granted(grant: Grant | None) -> Iterator[None]:
    token = bind(grant)
    try:
        yield
    finally:
        unbind(token)


def active() -> Grant | None:
    return _active.get()


def limited(pid: str) -> bool:
    """True while the running request is made with a scope-limited API token of principal `pid` (not a legacy or all-permissions token, not a session)."""
    g = _active.get()
    return g is not None and not g.full and g.principal_id == pid


def restrict(pid: str, perms: set[str]) -> set[str]:
    """`perms` of principal `pid` intersected with the running request's token, when the request is made with a token of that principal."""
    g = _active.get()
    return perms & g.permissions if g is not None and limited(pid) else perms


# Object kinds with ACL levels: the strongest level each scope may hold on them (levels are those of auth/permissions.LEVELS).
ACL_CEILING: dict[str, dict[str, str]] = {
    "serving-endpoint": {"ml.read": "CAN_VIEW", "ml.serve": "CAN_QUERY", "serving.manage": "CAN_MANAGE"},
    "gateway-endpoint": {"gateway.query": "CAN_QUERY"},
    "registered-model": {"ml.read": "CAN_READ", "ml.serve": "CAN_READ", "ml.write": "CAN_MANAGE"},
    "experiment": {"ml.read": "CAN_READ", "ml.run": "CAN_EDIT", "ml.write": "CAN_MANAGE"},
    "feature-view": {"ml.read": "CAN_READ", "ml.run": "CAN_MANAGE", "ml.write": "CAN_MANAGE"},
    "dashboard": {"workspace.read": "CAN_VIEW", "workspace.run": "CAN_RUN", "workspace.write": "CAN_MANAGE"},
    "alert": {"workspace.read": "CAN_RUN", "workspace.run": "CAN_RUN", "workspace.write": "CAN_MANAGE"},
    "vyx-space": {"ai.read": "CAN_VIEW", "ai.query": "CAN_RUN", "ai.manage": "CAN_MANAGE"},
    "agent": {"ai.read": "CAN_VIEW", "ai.query": "CAN_RUN", "ai.manage": "CAN_MANAGE"},
    "app": {"apps.use": "CAN_USE", "apps.manage": "CAN_MANAGE"},
    "service-principal": {"jobs.manage": "CAN_USE"},  # a token may name a service principal as a job's Run as only with the scope that edits jobs
    "mcp-server": {"ai.read": "CAN_VIEW", "ai.manage": "CAN_MANAGE"},
    "skill": {"ai.read": "CAN_VIEW", "ai.query": "CAN_USE", "ai.manage": "CAN_MANAGE"},
    "vector-index": {"vector.query": "CAN_USE", "vector.manage": "CAN_MANAGE"},
    "eval-set": {"ai.read": "CAN_VIEW", "ai.manage": "CAN_MANAGE"},
    "ingestion-pipeline": {"ingest.read": "CAN_VIEW", "ingest.write": "CAN_MANAGE"},
    "secret": {"secrets.use": "CAN_USE"},
    "docintel-project": {"docintel.read": "CAN_VIEW", "docintel.run": "CAN_RUN", "docintel.manage": "CAN_MANAGE"},
    "docintel-schema": {"docintel.read": "CAN_VIEW", "docintel.run": "CAN_USE", "docintel.manage": "CAN_MANAGE"},
    "docintel-taxonomy": {"docintel.read": "CAN_VIEW", "docintel.run": "CAN_USE", "docintel.manage": "CAN_MANAGE"},
    "docintel-policy": {"docintel.read": "CAN_VIEW", "docintel.run": "CAN_USE", "docintel.manage": "CAN_MANAGE"},
    "docintel-queue": {"docintel.read": "CAN_VIEW", "docintel.run": "CAN_REVIEW", "docintel.manage": "CAN_MANAGE"},
    "folder": {"workspace.read": "CAN_VIEW", "workspace.run": "CAN_RUN", "workspace.write": "CAN_MANAGE"},
    "notebook": {"workspace.read": "CAN_VIEW", "workspace.run": "CAN_RUN", "workspace.write": "CAN_MANAGE"},
    "file": {"workspace.read": "CAN_VIEW", "workspace.run": "CAN_RUN", "workspace.write": "CAN_MANAGE"},
    "query": {"workspace.read": "CAN_VIEW", "workspace.run": "CAN_RUN", "workspace.write": "CAN_MANAGE"},
    "job": {"jobs.read": "CAN_VIEW", "jobs.run": "CAN_MANAGE_RUN", "jobs.manage": "CAN_MANAGE"},
    "warehouse": {"compute.read": "CAN_VIEW", "sql.read": "CAN_USE", "compute.manage": "CAN_MANAGE"},
    "catalog": {"catalog.read": "CAN_READ", "catalog.write": "CAN_MANAGE"},
    "schema": {"catalog.read": "CAN_READ", "catalog.write": "CAN_MANAGE"},
    "table": {"catalog.read": "CAN_READ", "catalog.write": "CAN_MANAGE"},
}


def acl_allows(pid: str, kind: str, needed: str, levels: list[str]) -> bool:
    """False when the running request's token (owned by `pid`) cannot hold `needed` on an object of `kind`, whatever the object's access list says."""
    g = _active.get()
    if g is None or g.full or g.principal_id != pid:
        return True
    caps = ACL_CEILING.get(kind, {})
    top = max((levels.index(caps[s]) for s in g.scopes if s in caps and caps[s] in levels), default=-1)
    return levels.index(needed) <= top


def sql_write_allowed() -> bool:
    """False while a request made with a token that lacks sql.write is running: SQL it triggers is read-only."""
    g = _active.get()
    return g is None or g.sql_write()


# ----------------------------------------------------------------------------------------------- IP allow-list


def normalize_cidrs(values: list[str]) -> list[str]:
    """Validated, normalised networks ('10.0.0.1' becomes '10.0.0.1/32'). Raises ScopeError for anything that is not an address or network."""
    if len(values) > MAX_IP_ENTRIES:
        raise ScopeError(f"At most {MAX_IP_ENTRIES} addresses or networks")
    out: list[str] = []
    for raw in values:
        text = raw.strip()
        if not text:
            continue
        try:
            net = ipaddress.ip_network(text, strict=False)
        except ValueError as e:
            raise ScopeError(f"'{text}' is not an IP address or CIDR network") from e
        out.append(str(net))
    return sorted(set(out), key=lambda n: (ipaddress.ip_network(n).version, ipaddress.ip_network(n)))


def ip_allowed(cidrs: list[str], address: str | None) -> bool:
    """An empty list allows every address. A missing or unreadable address never matches a non-empty list."""
    if not cidrs:
        return True
    try:
        ip = ipaddress.ip_address((address or "").split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip.version == (net := ipaddress.ip_network(c)).version and ip in net for c in cidrs)


def cidrs_narrower(new: list[str], old: list[str]) -> bool:
    """Whether every network of `new` lies inside one of `old` (an empty `old` allows anything, an empty `new` is wider than a non-empty `old`)."""
    if not old:
        return True
    if not new:
        return False
    olds = [ipaddress.ip_network(c) for c in old]
    return all(any(n.version == o.version and n.subnet_of(o) for o in olds) for n in map(ipaddress.ip_network, new))


# ----------------------------------------------------------------------------------------------- registry listing


def registry_view() -> dict[str, Any]:
    """The body of GET /api/auth/scopes (without the per-caller fields)."""
    routes: dict[str, list[dict[str, Any]]] = {}
    for rule in RULES:
        for need in rule.needs:
            routes.setdefault(need, []).append({"methods": {"R": "GET", "W": "POST, PUT, PATCH, DELETE", "*": "any"}[rule.methods], "path": rule.human,
                                                "needs": list(rule.needs)})
    return {
        "version": 1,
        "areas": [{"id": a.id, "label": a.label, "description": a.description} for a in AREAS],
        "scopes": [{"id": s.id, "area": s.area, "level": s.level, "label": s.label, "description": s.description, "implies": list(s.implies),
                    "restricted": s.restricted, "executes_code": s.executes_code, "requires": list(s.requires), "routes": routes.get(s.id, [])} for s in SCOPES],
        "presets": [{"id": p.id, "label": p.label, "description": p.description, "scopes": list(p.scopes), "all_permissions": p.all_permissions, "warning": p.warning}
                    for p in PRESETS],
        "rate_classes": [{"id": r.id, "label": r.label, "description": r.description, "multiplier": r.multiplier} for r in RATE_CLASSES],
        "expiry_presets_days": list(EXPIRY_PRESET_DAYS),
        "always_allowed": [f"{m} {p}" for m, p in ALWAYS_ALLOWED],
    }


def sensitive(method: str, path: str) -> bool:
    """Whether a use of this route by a token is written to the audit log: anything that is not a plain read-level scope (changes, administration,
    secrets) and every route no rule covers."""
    rule = match_rule(method, path)
    if rule is None or NEVER in rule.needs:
        return True
    return any(BY_ID[n].level != "read" for n in rule.needs if n in BY_ID)


# ----------------------------------------------------------------------------------------------- hosted MCP server (/mcp)

MCP_TOOL_NEEDS: dict[str, str] = {
    "run_sql": "sql.read", "query_history": "sql.read", "list_catalogs": "catalog.read", "list_schemas": "catalog.read", "list_tables": "catalog.read",
    "list_columns": "catalog.read", "describe_table": "catalog.read", "list_dbt_models": "dbt.read", "ask_vyx": "ai.query", "vector_search": "vector.query",
    "graph_search": "graph.read", "graph_neighbors": "graph.read", "graph_path": "graph.read", "graph_impact": "graph.read", "glossary_lookup": "graph.read",
    "docintel_parse": "docintel.run", "docintel_extract": "docintel.run", "docintel_classify": "docintel.run", "docintel_process": "docintel.run",
}
SKILL_TOOL_PREFIX = "skill__"


def mcp_needs(tool: str, args: dict[str, Any]) -> tuple[str, ...] | None:
    """Scopes an MCP tool call needs; None for a tool no rule covers (denied for scoped tokens)."""
    if tool == "run_sql" and args.get("read_only") is False:
        return ("sql.write",)
    if tool.startswith(SKILL_TOOL_PREFIX):
        return ("ai.manage",)
    need = MCP_TOOL_NEEDS.get(tool)
    return None if need is None else (need,)


def authorize_mcp(grant: Grant, tool: str, args: dict[str, Any]) -> str | None:
    """None when the token may call the tool, else the reason."""
    if grant.full:
        return None
    needs = mcp_needs(tool, args)
    if needs is None:
        return f"The tool '{tool}' is not covered by any scope, so API tokens with limited scopes cannot call it."
    missing = [n for n in needs if n not in grant.scopes]
    return f"This API token's scopes do not allow the tool '{tool}'. It needs: {', '.join(missing)}" if missing else None
