# Environments

An **environment** is a fully isolated workspace: its own data, saved queries, notebooks, jobs, settings, warehouse file and background processes. Use environments to separate Development, Staging and Production, or to give a team a sandbox. You switch with the environment switcher in the top bar, and you manage them under **Settings, Environments**.

Environments are available when the platform is started with the launcher (`backend/run.sh`). If you run the API directly, there is a single workspace and the environment controls are hidden.

## How it works

```
browser -> proxy :8000 -> one API process per environment (127.0.0.1)
  (ls-env cookie)   |
                    +-> control plane: sign-in, environments, shared identity
```

* The **proxy** listens on port 8000. It picks the environment from the `ls-env` cookie (or the `/__env/<slug>/` path prefix or the `X-Lakehouse-Env` header), checks who you are, signs that and forwards the request.
* Each environment runs **its own API process** on an internal port. Instances accept only requests that carry the proxy's signature, so they cannot be reached directly.
* **Sign-in is shared.** Users, groups, roles, tokens and SSO settings live in the control directory, so one sign-in works in every environment.
* **Ports are per environment.** Managed services (AI gateway, MLflow, model serving, hosted apps, managed Postgres and so on) use a base port plus the environment's offset (+1000 for the second environment, +2000 for the third, and so on). The table in `backend/app/env/README.md` lists them. There is room for ten environments.
* **Where data lives.** The default environment (`dev`) keeps its data in `backend/data`, the warehouse in `backend/warehouse.duckdb` and the dbt project in `backend/dbt_project`. Other environments live in `backend/data/envs/<slug>`. Setting `LAKEHOUSE_HOME` moves all of it to another base directory.

## Creating an environment

**Settings, Environments, Create environment** asks for:

* **Name** and **slug** (the slug appears in URLs and file paths and cannot be changed later).
* **Template**: *Empty environment* (no data, queries or settings; a dbt skeleton) or *Clone an environment* (a consistent copy of another environment's data, including a running one). A clone can *exclude secrets* so keys, tokens and passwords are not copied.
* **Protected environment** (a banner is shown) and **Run schedulers continuously**. With schedulers on, jobs, alerts and ingestion fire all the time. With them off, the environment starts on first use and stops after the idle time you set.

Managed PostgreSQL, Spark and Unity Catalog metadata are not copied by a clone. The new environment starts its own. Creating and deleting environments needs the **account admin** role. Deleting stops the environment and removes its definition. Its data stays on disk unless you tick *delete data* and type the name.

## Environment settings

Open an environment to find six tabs.

### General

Name, description and colour, the **default engine** or **default warehouse** that requests use when they name none, the **dbt target** and **schema suffix** (see [dbt](/help/dbt)), whether schedulers run continuously, and the idle time after which a non-continuous environment stops.

### Protection settings

| Setting | Effect |
| --- | --- |
| Protected environment | Shows a prominent banner, and promotions into it ask for the typed name. |
| Read-only | Refuses every change except an allow-list of endpoints that only read: running queries, previews, Vyx questions, inference and your own notification state. SQL is checked statement by statement: reads pass, DDL, DML and anything unrecognised is refused with a message that names the statement. dbt seed, run and build and promotions are refused. |
| Require confirmation | Deleting, stopping compute, VACUUM and DROP, TRUNCATE or DELETE statements ask you to type the environment name first. |
| Deploy freeze | Blocks app deploys, Git pull, merge and checkout, webhooks, dashboard publishing, serving endpoint creation, model stage changes, job definition changes and promotions. |
| Who can change these settings | Usernames or group names. Empty means any admin of the environment. The workspace owner is always allowed. |
| Read-only allow-list | API path prefixes that stay writable while the environment is read-only. |

Read-only applies to jobs, alerts, notebooks and apps too, because the check sits in the governed SQL engine. For PostgreSQL the engine also sets the session read-only, but a database role without write grants is the stronger control.

### Variables

Key and value pairs, optionally marked secret. Secrets are encrypted at rest and masked in the API and the UI. Variables are given to dbt runs, notebook kernels (and so notebook and Python job tasks), hosted apps and local serverless workers. A change applies to the next process that starts. Running workers keep the values they started with.

For secrets that need access control, versions and audit, use the secrets manager, see [Secrets](/help/secrets).

### Access

Who holds which role inside this one environment. Each entry is a **workspace scope role assignment** (a role given to a person, service principal or group, with allow or deny and an optional expiry), added on top of the account scope assignments that apply in every environment. The same person can be Admin in Development and Viewer in Production. Permissions are computed from both scopes together, and the account menu shows the roles of the current environment. See [Security guide](/help/security-guide#access-control-roles-and-assignments) for the rules. A workspace can also be restricted to assigned users, see [Account console](/help/account-console).

**Migration from role overrides.** Earlier versions kept a per-environment override list that replaced a person's roles in that environment. Assignments replace it, and nothing a person could do before was lost or added when an installation moved over:

* A person's old global roles became account scope assignments, which apply in every environment.
* For a person who had an override in some environments, the global roles were assigned in each environment without an override instead of at account scope, and the override roles were assigned in the environments that had one.
* Where a person would still inherit extra roles from a group in an environment that had an override, a **deny** assignment of a generated role named `Migrated deny <code>` cancels exactly the permissions the override did not give. This reproduces "the override replaces everything". The role has kind `migrated`, cannot be edited, and shows up in the access review. To retire it, give the person the roles they should have and remove the deny assignment, or change the group.
* The workspace owner received the Owner role and account admins received Account Admin.

Assignments created by the migration have the source `migrated`. They are not exported by `lakehouse rbac roles export` and are never promoted.

### Connections

Copies LLM providers, cloud connections, Git credentials, notification destinations, MCP servers, marketplace providers and external engines from another environment, re-keyed for the target. The target is restarted. Tick *exclude secrets* in a clone to leave all of them out.

### Audit

Lifecycle, settings, access and promotion events of the environment. Workspace audit entries (what people did inside it) are kept in the environment itself and are shown under Settings, Security, Audit log.

## Promotion

**Settings, Environments, Promotion** moves assets from one environment to another, the way a bundle deploy does. Choose a source, a target and the kinds of assets: queries, notebooks, dashboards, alerts, jobs, Vyx spaces, agents, skills, dbt project files, ingestion pipelines, prep flows, role assignments, compute policies and Document Intelligence (projects, extraction schemas, taxonomies and decision policies). A Document Intelligence schema, taxonomy or policy moves with its whole version history, so version numbers match in every environment; documents, results and review items never move. See [Environments, promotion and backups](/help/docintel-guide#environments-promotion-and-backups).

1. **Preview** exports the source, applies your mapping rules and runs the target's import as a dry run. Each asset is *new*, *changed* or *unchanged*, compared by content (ids, timestamps, run history and secrets are ignored). Changed assets show before and after.
2. **Mapping rules** rewrite environment-specific references: engine, warehouse, catalog and schema names, plus text find and replace.
3. **Apply** writes the selected assets. It is idempotent: applying twice changes nothing.
4. Everything an apply changed or created is stored as a **rollback bundle**. **Rollback** restores previous versions and deletes assets the promotion created.

Rules: you need a write role in the *target* environment. A read-only or frozen target blocks promotion. A protected target that requires confirmation asks for its name. Secrets are never exported. An existing asset keeps its stored secrets and a new asset starts without them, so re-enter secrets of a promoted ingestion pipeline once. Not promoted: dashboard subscription schedules, upload-based ingestion pipelines, row filters, column masks, model rules and `profiles.yml`.

**Promoting access never escalates.** The kind `role_assignments` (who holds which role in the source workspace, by person, service principal or group name and role name) follows these rules, which are enforced in the target:

* Roles are not promoted. The role registry, the people and the groups are account-wide and shared by every environment, so a role is already the same role everywhere. Editing a custom role changes it in every environment at once; promotion cannot stage that. It only copies who holds a role in one workspace.
* An assignment of a role that holds `admin.manage`, `identity.manage` or `account.admin` is never promoted, and neither is any account scope assignment (they apply in every environment already) or an assignment that was not made by hand or by a promotion (migrated, single sign-on). The preview lists each of these under **Not promoted** with the reason. Only assignments at workspace scope of the source are read, and only the target workspace is written.
* Mapping rules (names and text find and replace) never rewrite an assignment, so a rule such as `dev` to `prod` cannot hand a role to a different person.
* You need `identity.manage` (or `admin.manage`) in the source and in the target workspace, or the account admin role, to preview, apply or roll back role assignments. Other kinds only need a write role.
* You cannot give a role in the target that holds a permission you do not hold in the target yourself, the same rule as granting access anywhere.
* A person, service principal, group or role that does not exist in the target is skipped with a message. Promotion never creates people.
* Promotion only adds and updates (a changed expiry is updated); it never removes an assignment that is missing from the source. Changes go through the same code as the access API, so they are audited, and assignments written by a promotion have the source `config`. Rollback removes what the promotion created and puts an expiry back. It leaves alone an assignment whose role has become administrative since, and reports it as failed so you can remove it by hand.

## Limits

* One proxy per machine, and at most ten environments.
* Callbacks from kernels, apps and job workers go to the proxy at the address the instance was started with.
* A role assignment with an expiry keeps its expiry when promoted. Assignments with the source `migrated` or `sso` are not promoted.
* Deny assignments cancel allowed permissions in the environment they are in. Data policies that match by roles which come only through group membership still use the person's own groups.
* The deployment guidance in [Operations](/help/operations) and [Security guide](/help/security-guide) applies per environment. Anyone who can run code in an environment can read its data directory.
