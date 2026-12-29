# Concepts

This page defines the words the rest of the documentation uses. Each one links to the guide that goes deeper.

## Workspace and environment

An **environment** is a complete, isolated copy of the workspace: its own data directory, SQL warehouse file, saved queries, notebooks, jobs, settings and background processes. Typical names are Development, Staging and Production. You switch between them with the environment switcher in the top bar. The account console calls the same thing a **workspace**.

The page called **Workspace** in the navigation is something else: it is the file browser for notebooks, queries, dashboards and folders inside the current environment.

People, groups, roles, sign-in settings and API tokens are shared by all environments, so one account works everywhere. What a person may do can still differ per environment. See [Environments](/help/environments) and [Account console](/help/account-console).

## Engines and compute

An **engine** runs SQL and exposes a catalog. These engines ship with the product:

| Engine | What it is |
| --- | --- |
| DuckDB | Embedded analytical database, the default. Delta tables are written with delta-rs and read through DuckDB. |
| PostgreSQL | A managed local cluster, or any external server you connect. |
| Spark | Apache Spark in local mode with Delta Lake. Needs a JDK. |
| chDB | ClickHouse running inside the API process. |
| Unity Catalog (OSS) | The open source Unity Catalog server, queried through DuckDB. |

A **SQL warehouse** is a named, sized piece of compute bound to an engine. It starts and stops, has an auto-stop timer and shows up in the compute picker of the SQL editor. **Serverless pools**, **instances** and **cloud connections** (under Compute and Cloud) run work on other machines. You can also pick an engine directly without a warehouse.

## Catalog, schema, table

The [catalog](/help/catalog) organises data in three levels: a **catalog** holds **schemas**, and a schema holds **tables**, **views**, **volumes** (managed file storage) and **functions**. A table is addressed as `catalog.schema.table`. Tables can be plain tables, views or **Delta tables**, which add versions, time travel (`VERSION AS OF`), merges and maintenance.

**Tags**, comments, owners and permissions attach to catalog objects. **Governed tags** restrict a tag key to a list of allowed values.

## Queries, notebooks, dashboards

* A **query** is saved SQL with optional parameters, visualizations, comments and version history ([SQL editor](/help/sql-editor)).
* A **notebook** mixes SQL, Python and markdown cells. Each user gets a private Python process per notebook.
* A **dashboard** is a set of datasets (SQL) and widgets. It can be published and refreshed on a schedule.
* An **alert** runs a query on a schedule and notifies people when a condition holds.

## Pipelines and jobs

[dbt](/help/dbt) models transform data inside the warehouse. A [job](/help/jobs) is a graph of tasks (notebooks, Python, SQL, dbt, shell commands, other jobs, conditions and dashboard refreshes) with parameters, a trigger (schedule, file arrival or continuous) and notifications. Each execution is a **run**. **Data Ingestion** loads files, folders, databases, object stores and REST APIs into tables.

## Vyx

**Vyx** is the built-in AI assistant. It answers questions about your data in **spaces** (a space is a set of tables plus instructions and examples), writes and fixes SQL inline in the editor, and helps in notebooks. It needs a model, which you configure in the **AI Gateway**. See [Vyx](/help/vyx).

## Document Intelligence

**Document Intelligence** turns files into checked data. A **project** holds documents and the versioned **schemas** (fields to extract), **taxonomies** (labels) and **policies** (rules that approve, route or send to review) that process them. Every result has a confidence, a citation in the document and the exact versions behind it, and what a policy flags goes to a **review queue** where corrections improve later runs. See the [Document Intelligence guide](/help/docintel-guide).

## People, roles and permissions

* A **user** signs in with a password, a passkey or single sign-on ([SSO setup](/help/sso-setup)). A **service principal** is a non-human identity for automation. Both can have **API tokens**.
* A **role** is a bundle of **permissions** such as `sql.execute`, `code.execute`, `catalog.read`, `catalog.write` or `admin.manage`. There are three built-in roles: **Admin** (everything), **Editor** (build and run notebooks, jobs and queries) and **Viewer** (read-only). Admins can create custom roles under Settings, Identity and access.
* **Groups** collect users so roles, permissions and policies can be given to many people at once.
* An **entitlement** (`workspace-access`, `databricks-sql-access`, `allow-cluster-create`, `allow-instance-pool-create`) is a named set of permissions you can give to a user, service principal or group on its page under Settings, Identity and access, or through the [SCIM API](/help/scim). A person's access is their roles plus their entitlements, and taking an entitlement away removes only what it gave. One that a role or group already gives is shown locked: change the role or group instead.
* **Object ACLs** control individual objects such as experiments, models, gateway endpoints, MCP servers and warehouses. Folders, notebooks, saved queries and dashboards are private to their creator by default, in the creator's home folder under Users, and are shared with an access list or by filing them in the Shared folder.
* **Data policies** are row filters and column masks that apply to specific people. They are enforced by rewriting every SQL statement. See [Governance](/help/governance).
* The **account admin** role manages workspaces, metastores, identity and account-wide policies in the [account console](/help/account-console).

Running Python and SQL code (notebook cells, jobs, dbt), serving a model (creating, starting, re-pointing or editing a model serving endpoint, whose model is code), training a model and changing the feature store (each starts a process on the server) needs the `code.execute` permission; changing the feature store needs `catalog.write` as well. Hosted apps need `apps.create` and `%sh` cells need `shell.execute`; Admin and Owner hold both, Editor does not. Treat the people who hold any of them as trusted: until the execution sandbox is installed the code runs as the operating system user of the server. The [security guide](/help/security-guide) explains why.

## Audit

Changes and denials are written to an audit log per environment, and environment lifecycle events go to a control audit. Account admins read both in the account console.
