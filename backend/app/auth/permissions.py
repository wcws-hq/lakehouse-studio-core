# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The permission registry: every permission a role can hold, the built-in and preset roles, and the object kinds that carry access lists.

One place, no logic. `rbac.py` computes who holds what from these definitions and the stored assignments; `scopes.py` maps API token scopes
onto the same permission names. Imports nothing from the stores, so the settings store can import it.

Risk levels (shown as badges and used to decide when a grant needs a second pair of eyes):
  low       read-only access to metadata or data the caller may already see
  medium    changes things inside the workspace
  high      runs code on the server, manages compute, reads audit and secret metadata, or erases data
  critical  changes who can do what, or can do everything (administration)
"""
from dataclasses import dataclass
from typing import Any

RISKS = ("low", "medium", "high", "critical")


@dataclass(frozen=True)
class Area:
    id: str
    label: str
    description: str


@dataclass(frozen=True)
class Permission:
    key: str
    area: str
    label: str
    description: str  # plain language, what holding it lets a person do
    risk: str
    account: bool = False  # only meaningful at account scope: a workspace assignment of a role holding it does not grant it


AREAS: tuple[Area, ...] = (
    Area("data", "Data and SQL", "Browse the catalog, run SQL and use warehouses."),
    Area("build", "Build and run", "Run code on the server: notebooks, jobs, hosted apps, dbt and agent skills."),
    Area("docintel", "Document Intelligence", "Projects, documents, parsing and review queues."),
    Area("secrets", "Secrets and tokens", "Secret metadata and management, API tokens."),
    Area("ops", "Operations and audit", "Platform health, the audit log, engines and data erasure."),
    Area("ai", "AI governance", "AI policies and templates, encryption of AI content, retention, and the AI activity record."),
    Area("identity", "Identity and access", "Users, groups, roles and who holds them."),
    Area("account", "Account", "Account-wide administration, usage and billing."),
)

_P = Permission
PERMISSION_LIST: tuple[Permission, ...] = (
    _P("catalog.read", "data", "Browse the catalog", "See catalogs, schemas, tables and their data the person is allowed to read.", "low"),
    _P("catalog.write", "data", "Change catalog objects", "Create, change and drop catalogs, schemas, tables and volumes, and edit workspace items.", "medium"),
    _P("catalog.admin", "data", "Manage all data access", "Read and change every catalog, schema and table whatever the grants say, and change catalog permissions. The data steward role.", "high"),
    _P("sql.execute", "data", "Run SQL", "Run SQL statements, including statements that change data.", "medium"),
    _P("warehouses.use", "data", "Use SQL warehouses", "Run queries on SQL warehouses they have access to.", "low"),
    _P("warehouses.manage", "data", "Manage SQL warehouses", "Create, edit, start, stop and delete SQL warehouses.", "high"),
    _P("code.execute", "build", "Run code on the server",
       "Run Python and SQL notebook cells, jobs, dbt and agent skills, create, start, re-point and edit model serving endpoints (a served model is code, and its endpoint runs it on the server), "
       "and train models and change the feature store (each starts one of the platform's own processes on the server; changing the feature store also needs the permission to change the catalog). "
       "When the execution sandbox is installed the code a person writes runs inside it, with its own files and limited reach into the server; "
       "until then it runs as the platform's operating system user. Shell commands and hosted apps need their own permissions.", "high"),
    _P("shell.execute", "build", "Run shell commands",
       "Run %sh cells and other shell commands in notebooks, including notebooks a job runs (checked for the account the job runs as). A shell starts any program its user may start, "
       "so give it only to people you would trust with that access.", "high"),
    _P("apps.create", "build", "Create and run hosted apps",
       "Create, deploy, start, restart and edit the source and the environment variables of hosted apps. An app is a long-running program on the server that acts with its creator's data access. "
       "Stopping, deleting and reading the logs of an app stay with CAN_MANAGE on that app.", "high"),
    _P("docintel.read", "docintel", "See Document Intelligence", "See projects, documents, results, review queues and evaluations.", "low"),
    _P("docintel.run", "docintel", "Run Document Intelligence", "Upload documents and parse, extract, classify, decide, process batches, review and evaluate.", "medium"),
    _P("docintel.manage", "docintel", "Manage Document Intelligence",
       "Create and change projects, schemas, taxonomies, policies, queues and retention, and purge stored documents.", "high"),
    _P("secrets.read", "secrets", "See secret metadata", "See secrets' names, versions and last use. Values are never shown.", "low"),
    _P("secrets.manage", "secrets", "Manage secrets", "Create secrets, write new versions, roll back, delete and choose who may use them.", "high"),
    _P("tokens.create", "secrets", "Create API tokens", "Create API tokens for themselves, capped by their own permissions.", "medium"),
    _P("metrics.read", "ops", "See platform health", "View platform health, metrics, traces and the operations dashboard.", "low"),
    _P("audit.read", "ops", "Read the audit log", "Read the audit log, and every person's query history, agent runs and traces.", "high"),
    _P("engines.manage", "ops", "Manage engines", "Configure, start and stop engines.", "high"),
    _P("pii.erase", "ops", "Erase personal data", "Erase a person's rows from tables (data subject erasure) and read erasure certificates.", "high"),
    _P("diagnostics.read", "ops", "See errors and activity", "See the errors, issues, request log and traces of this workspace, and the people affected by an error. Never the content of queries, documents or AI prompts.", "high"),
    _P("diagnostics.users.read", "ops", "See what a person did", "Open one person's timeline of requests, page views, errors and actions. Every look is written to the audit log.", "high"),
    _P("diagnostics.manage", "ops", "Manage diagnostics", "Change what is captured and for how long, resolve, assign and delete issues, turn the full activity trail on for a person, erase a person's diagnostics data and set up alerts and forwarding.", "high"),
    _P("onboarding.manage", "ops", "Manage the setup companion",
       "Save the workspace profile, apply and undo industry presets, load and remove sample content, and reset other people's tour. Each preset item also needs the permission of the setting it changes.", "medium"),
    _P("ai.governance.manage", "ai", "Manage AI governance",
       "Change AI policies and templates, run encryption key rotation, migration and retention, and open legal access to a person's AI content.", "critical"),
    _P("ai.activity.read", "ai", "See AI activity",
       "See which AI calls were allowed, redacted or blocked, and why. Metadata only: no prompts or answers.", "high"),
    _P("identity.read", "identity", "See users and groups",
       "See the full list of users, service principals and groups with their email addresses, roles and group memberships. Everyone signed in can still search for a person or group by name to share something with them.", "medium"),
    _P("identity.manage", "identity", "Manage users, groups and roles",
       "Create users, service principals, groups and custom roles, and assign roles. Cannot hand out permissions the person does not hold themselves.", "critical"),
    _P("admin.manage", "identity", "Administer the workspace",
       "Full control of the workspace: settings, environments, every object, and everything the other permissions allow.", "critical"),
    _P("account.admin", "account", "Administer the account", "Manage workspaces, metastores, account identity, account policies and account-level roles.", "critical", True),
    _P("account.billing.read", "account", "See usage and billing", "View account usage, cost and billing reports.", "low", True),
    _P("access_requests.read", "account", "See access requests", "See the people who asked for access through the public request form, and their decisions.", "medium", True),
    _P("access_requests.manage", "account", "Decide access requests",
       "Approve (which invites the person with the default role), decline and delete access requests, and change nothing else. Approving hands out the invitation role, within what the approver may hand out.", "high", True),
)
PERMISSIONS: dict[str, Permission] = {p.key: p for p in PERMISSION_LIST}
ACCOUNT_PERMISSIONS = frozenset(p.key for p in PERMISSION_LIST if p.account)
WORKSPACE_PERMISSIONS = frozenset(PERMISSIONS) - ACCOUNT_PERMISSIONS
GRANTS_ADMIN = frozenset({"admin.manage", "identity.manage", "account.admin"})  # holding one of these lets a person change who can do what


def risk_of(perms: Any) -> str:
    """The highest risk among `perms` (low for none)."""
    worst = 0
    for p in perms:
        meta = PERMISSIONS.get(p)
        if meta:
            worst = max(worst, RISKS.index(meta.risk))
    return RISKS[worst]


# ---------------------------------------------------------------------------------------------------------------------------------- roles


@dataclass(frozen=True)
class RoleDef:
    name: str
    description: str
    permissions: tuple[str, ...]
    kind: str  # system: Owner, Admin, Editor, Viewer, Account Admin; preset: the ready-made job roles. Both are protected templates: cloned, never edited.


_ALL_WORKSPACE = tuple(sorted(WORKSPACE_PERMISSIONS))
SYSTEM_ROLES: tuple[RoleDef, ...] = (
    RoleDef("Owner", "The workspace owner. Everything an Admin can do, plus the account. Cannot be removed or denied.", tuple(sorted(PERMISSIONS)), "system"),
    RoleDef("Admin", "Full control of the workspace.", _ALL_WORKSPACE, "system"),
    # Editor, Analyst and the presets below hold neither shell.execute nor apps.create: none of them means "builds apps" or "needs a shell" (Data Engineer builds pipelines and
    # jobs, ML Engineer trains and serves models, which are serving endpoints, not hosted apps). Owner and Admin hold both through the full list; an administrator who wants a
    # builder role clones Editor and adds them.
    RoleDef("Editor", "Build and run notebooks, jobs, queries and dashboards. No shell commands or hosted apps.",
            ("tokens.create", "warehouses.use", "sql.execute", "code.execute", "catalog.read", "catalog.write",
             "secrets.read", "secrets.manage", "docintel.read", "docintel.run", "docintel.manage"), "system"),
    RoleDef("Viewer", "Read-only access to data.", ("catalog.read", "warehouses.use", "secrets.read", "docintel.read"), "system"),
    RoleDef("Account Admin", "Administers the account: workspaces, metastores, account identity and policies. No access to workspace data on its own.",
            ("access_requests.manage", "access_requests.read", "account.admin", "account.billing.read"), "system"),
)
PRESET_ROLES: tuple[RoleDef, ...] = (
    RoleDef("Analyst", "Explore data and run SQL. Cannot change the catalog or run code.",
            ("catalog.read", "warehouses.use", "sql.execute", "secrets.read", "docintel.read", "tokens.create"), "preset"),
    RoleDef("Data Engineer", "Build pipelines, tables and jobs, and manage warehouses.",
            ("tokens.create", "warehouses.use", "warehouses.manage", "sql.execute", "code.execute", "catalog.read", "catalog.write", "secrets.read", "secrets.manage",
             "docintel.read", "docintel.run", "docintel.manage", "metrics.read"), "preset"),
    RoleDef("ML Engineer", "Train, track and serve models. Runs code, changes the catalog, no warehouse administration.",
            ("tokens.create", "warehouses.use", "sql.execute", "code.execute", "catalog.read", "catalog.write", "secrets.read", "metrics.read", "docintel.read",
             "docintel.run"), "preset"),
    RoleDef("Auditor", "Read data, the audit log, AI activity and the list of users and groups. Changes nothing.",
            ("catalog.read", "audit.read", "metrics.read", "secrets.read", "ai.activity.read", "identity.read", "diagnostics.read", "diagnostics.users.read"), "preset"),
    RoleDef("Security Admin", "Manages users, groups, roles, the audit trail and AI governance. No data access beyond reading.",
            ("identity.manage", "identity.read", "audit.read", "metrics.read", "catalog.read", "ai.governance.manage", "ai.activity.read", "diagnostics.read", "diagnostics.users.read", "onboarding.manage"), "preset"),
    RoleDef("Billing and Ops Viewer", "See usage, cost and platform health. Assign it at account scope.", ("account.billing.read", "metrics.read"), "preset"),
)
PROTECTED_ROLES: dict[str, RoleDef] = {r.name: r for r in (*SYSTEM_ROLES, *PRESET_ROLES)}
OWNER_ROLE, ADMIN_ROLE, ACCOUNT_ADMIN_ROLE = "Owner", "Admin", "Account Admin"


# ------------------------------------------------------------------------------------------------------------------------------ entitlements


@dataclass(frozen=True)
class Entitlement:
    """A Databricks entitlement: a named bundle of workspace permissions. Held by a person, service principal or group when their permissions (roles and explicit
    grants together) cover the whole bundle; granted explicitly by assigning its hidden system role at workspace scope (kind `entitlement`, never listed with the roles)."""
    name: str  # the API name Databricks uses (SCIM `entitlements[].value`)
    label: str
    description: str  # plain language, what holding it lets a person do
    permissions: tuple[str, ...]  # the bundle
    role: str  # the hidden role that carries it


ENTITLEMENT_LIST: tuple[Entitlement, ...] = (
    Entitlement("workspace-access", "Workspace access", "Open the workspace and browse the catalog, notebooks, jobs and models the person may see. Running code and changing things need roles.",
                ("catalog.read",), "Entitlement: workspace-access"),
    Entitlement("databricks-sql-access", "Databricks SQL access", "Run SQL statements on SQL warehouses they have access to.",
                ("sql.execute", "warehouses.use"), "Entitlement: databricks-sql-access"),
    Entitlement("allow-cluster-create", "Allow unrestricted cluster creation", "Create SQL warehouses (Databricks ties warehouse creation to this entitlement).",
                ("warehouses.manage",), "Entitlement: allow-cluster-create"),
    Entitlement("allow-instance-pool-create", "Allow pool creation", "Create and manage serverless pools, clusters and engines. Lakehouse has no instance pools: a serverless pool is the cluster.",
                ("engines.manage",), "Entitlement: allow-instance-pool-create"),
)
ENTITLEMENTS: dict[str, Entitlement] = {e.name: e for e in ENTITLEMENT_LIST}
ENTITLEMENT_ROLE_KIND = "entitlement"
ENTITLEMENT_OF_ROLE: dict[str, str] = {e.role: e.name for e in ENTITLEMENT_LIST}
ENTITLEMENT_SOURCE = "entitlement"  # `role_assignments.source` of an explicit grant
ENTITLEMENT_ROLES: tuple[RoleDef, ...] = tuple(RoleDef(e.role, e.description, e.permissions, ENTITLEMENT_ROLE_KIND) for e in ENTITLEMENT_LIST)
# `workspace-consume` is a real Databricks name this product has no counterpart for: named in the error, never stored. Consumer access to the AI Gateway is the CAN_QUERY level on a
# gateway endpoint (a read-only role may hold it), not an entitlement; see docs/ai-governance.md.
UNSUPPORTED_ENTITLEMENTS = frozenset({"workspace-consume"})


def entitlements_covered(held: Any) -> list[str]:
    """The entitlements whose whole bundle is inside `held` (a set of permissions), in registry order."""
    return [e.name for e in ENTITLEMENT_LIST if set(e.permissions) <= set(held)]


# ------------------------------------------------------------------------------------------------------------------------------ object kinds


@dataclass(frozen=True)
class ObjectKind:
    kind: str
    label: str
    levels: tuple[str, ...]  # weakest to strongest; each level includes the ones before it
    shared: str | None = None  # the strongest level an object with no access list of its own gives every signed-in person who holds the permission for it; None: closed to all but its creator and administrators
    follows_setting: bool = False  # the workspace setting `workspace_items_visibility` applies: in `private` mode `shared` is not given, the object is for its creator, administrators and its access list
    parent: str | None = None  # the kind of the container whose access list this object inherits (folder, schema, catalog)
    scope: str | None = None  # which token scope family caps it (see scopes.ACL_CEILING)


_V = ("CAN_VIEW", "CAN_RUN", "CAN_EDIT", "CAN_MANAGE")
_A = ("CAN_VIEW", "CAN_USE", "CAN_EDIT", "CAN_MANAGE")


def _own(kind: str, label: str, levels: tuple[str, ...], **extra: Any) -> ObjectKind:
    """A kind whose objects belong to the person who made them (Databricks: the creator holds CAN MANAGE, nobody else holds anything until it is granted). Workspace
    mode `private` keeps it that way; mode `open` shows it to everyone who holds the permission, read only (the first level): changing, running or deleting one
    always needs ownership or a grant."""
    return ObjectKind(kind, label, levels, shared=levels[0], follows_setting=True, **extra)


OBJECT_KIND_LIST: tuple[ObjectKind, ...] = (
    _own("serving-endpoint", "Serving endpoint", ("CAN_VIEW", "CAN_QUERY", "CAN_MANAGE")),
    ObjectKind("gateway-endpoint", "Gateway endpoint", ("CAN_VIEW", "CAN_QUERY", "CAN_MANAGE"), shared="CAN_QUERY"),  # administrators publish aliases for everyone to call
    _own("registered-model", "Registered model", ("CAN_READ", "CAN_EDIT", "CAN_MANAGE_STAGING_VERSIONS", "CAN_MANAGE")),
    _own("experiment", "Experiment", ("CAN_READ", "CAN_EDIT", "CAN_MANAGE")),
    _own("feature-view", "Feature view", ("CAN_READ", "CAN_EDIT", "CAN_MANAGE")),
    ObjectKind("folder", "Workspace folder", _V, shared="CAN_MANAGE", follows_setting=True),
    ObjectKind("notebook", "Notebook", _V, shared="CAN_MANAGE", follows_setting=True, parent="folder"),
    ObjectKind("file", "Workspace file", _V, shared="CAN_MANAGE", follows_setting=True, parent="folder"),  # Databricks file ACLs: CAN VIEW reads, CAN RUN runs, CAN EDIT edits, CAN MANAGE shares
    ObjectKind("query", "Saved query", _V, shared="CAN_MANAGE", follows_setting=True, parent="folder"),
    ObjectKind("dashboard", "Dashboard", _V, shared="CAN_MANAGE", follows_setting=True, parent="folder"),
    ObjectKind("alert", "Alert", ("CAN_RUN", "CAN_MANAGE"), shared="CAN_MANAGE", follows_setting=True, parent="folder"),  # Databricks alert ACLs have these two levels only; CAN_RUN already sees the alert
    _own("job", "Job", ("CAN_VIEW", "CAN_MANAGE_RUN", "CAN_MANAGE")),  # Databricks job levels (IS OWNER is the job's owner: jobs.owner, the creator the resolver treats as CAN_MANAGE); unshared: private to its owner and administrators, `open` mode shows it read only (CAN_VIEW)
    ObjectKind("warehouse", "SQL warehouse", ("CAN_VIEW", "CAN_USE", "CAN_MONITOR", "CAN_MANAGE"), shared="CAN_USE"),
    ObjectKind("catalog", "Catalog", ("CAN_VIEW", "CAN_READ", "CAN_EDIT", "CAN_MANAGE"), shared="CAN_MANAGE"),
    ObjectKind("schema", "Schema", ("CAN_VIEW", "CAN_READ", "CAN_EDIT", "CAN_MANAGE"), shared="CAN_MANAGE", parent="catalog"),
    ObjectKind("table", "Table", ("CAN_VIEW", "CAN_READ", "CAN_EDIT", "CAN_MANAGE"), shared="CAN_MANAGE", parent="schema"),
    ObjectKind("vyx-space", "Vyx space", _V, shared="CAN_RUN"),
    _own("agent", "Agent", ("CAN_VIEW", "CAN_RUN", "CAN_MANAGE")),
    _own("app", "Hosted app", ("CAN_USE", "CAN_MANAGE")),
    ObjectKind("service-principal", "Service principal", ("CAN_USE", "CAN_MANAGE")),  # Databricks "Service Principal User" (may run jobs as it) and "Service Principal Manager"; closed to all but administrators until granted
    _own("mcp-server", "MCP server", ("CAN_VIEW", "CAN_USE", "CAN_MANAGE")),
    _own("skill", "Skill", _A),  # CAN_USE runs its tools, CAN_EDIT changes it and reads its Python source, CAN_MANAGE deletes it and shares it
    _own("vector-index", "AI Search index", _A),  # CAN_USE searches it (a table-backed index also needs read access to its source table), CAN_EDIT syncs it and changes its documents
    _own("eval-set", "Evaluation set", _V),  # CAN_RUN starts runs against it, CAN_EDIT changes its rows
    _own("ingestion-pipeline", "Ingestion pipeline", ("CAN_VIEW", "CAN_RUN", "CAN_MANAGE")),  # Databricks pipeline levels: CAN_VIEW sees it and its runs, CAN_RUN starts and stops runs, CAN_MANAGE edits, schedules, deletes and shares it
    ObjectKind("secret", "Secret", ("CAN_READ", "CAN_USE", "CAN_MANAGE")),
    _own("docintel-project", "Document Intelligence project", _V),
    ObjectKind("docintel-schema", "Extraction schema", _A, shared="CAN_USE"),  # shared vocabularies: everyone may use one, only its creator or a grant changes it
    ObjectKind("docintel-taxonomy", "Taxonomy", _A, shared="CAN_USE"),
    ObjectKind("docintel-policy", "Decision policy", _A, shared="CAN_USE"),
    _own("docintel-queue", "Review queue", ("CAN_VIEW", "CAN_REVIEW", "CAN_MANAGE")),
)
OBJECT_KINDS: dict[str, ObjectKind] = {k.kind: k for k in OBJECT_KIND_LIST}
WORKSPACE_ITEM_KINDS = ("folder", "notebook", "file", "query", "dashboard", "alert")  # what the workspace setting `workspace_items_visibility` governs (see auth/workspace_visibility.py)
LEVELS: dict[str, list[str]] = {k.kind: list(k.levels) for k in OBJECT_KIND_LIST}

SCOPE_TYPES = ("account", "workspace")
ACCOUNT_SCOPE_ID = "*"
