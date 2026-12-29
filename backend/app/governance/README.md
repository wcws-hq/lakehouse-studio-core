# Governance

Compute policies, data policies and model access rules are stored in `governance/policies.sqlite` under the active environment's data directory (`app.paths.data_dir`) and changed through `/api/policies` (changes need admin.manage; everyone signed in can read policies and run the Cedar and access-rule simulators; the data preview runs SQL as another principal, so it is admin only). Every change and every denial is written to the audit log (`compute_policy.*`, `data_policy.*`, `model_rule.*`, `compute_policy.denied`, `data_policy.denied`).

| Module | Role |
| --- | --- |
| `context.py` | `PrincipalContextMiddleware` publishes the request's principal in a ContextVar so enforcement that has no request object can see who is acting. Outside any request (scheduled jobs, timers) the actor is the workspace owner. In enforced-auth mode a request that reaches the app without a user (the hosted-app SQL hook) is `anonymous` and is subject to every policy. |
| `compute_policy.py` | Cedar (cedarpy) compute policies: schema, validation, evaluation with explanation, enforcement, form builder. |
| `data_policy.py` | Conditions, mask expressions, predicate binding, governed tag values. |
| `rewrite.py` | The SQL rewrite (sqlglot) that enforces row filters and column masks. |
| `engine_hook.py` | `GovernedEngine`: what `app.engines.get_engine()` returns. |
| `system_tables.py` | The `system` catalog (`system.access.audit`, `table_lineage`, `column_lineage`, `system.lakeflow.jobs`, `job_tasks`) as one-statement relations; which permission reads which table. |
| `lineage_capture.py` | Records what a statement that wrote a table read (table and column lineage, creator, entity, statement id; names only), called by `GovernedEngine.execute`, ingestion and dbt. Never fails the statement. |
| `lineage_tables.py` | The lineage events as `system.access.table_lineage` and `column_lineage` for the person reading: their rows only, the unseen end masked. |
| `job_tables.py` | The job and task versions as `system.lakeflow.jobs` and `job_tasks` for the person reading: the jobs they may view, the tasks of the jobs they may manage. |
| `table_access.py` | The table grants check of a statement (SELECT, MODIFY, CREATE TABLE, CREATE SCHEMA, MANAGE), called from `rewrite.plan`. |
| `volume_paths.py` | Traces the file path of a SQL file reader or `COPY ... TO` to the one volume it lies in (links, `..`, patterns and case spellings resolved); the rewrite asks the resolver for READ VOLUME or WRITE VOLUME on that volume. |
| `write_access.py` | The same check for code that changes data without running a statement as the person: raw connections, delta-rs, volumes, dbt, ingestion, Marketplace. `scripts/check_write_paths.py` proves every mutating route uses it. |
| `pg.py` | PostgreSQL RLS and column privilege generation. |
| `model_rules.py` | Allow and deny rules layered on the ML permission lists. |

## Compute policies (Cedar)

Governed actions: `warehouse.create`, `warehouse.update`, `warehouse.start`, `instance.launch`, `cloud.connect`, `engine.configure`, `job.run_on`. They are called from the routers that perform them (`warehouses`, `instances`, `clouds`, `remote` for worker setup and engine registration, `engines` for engine config, `jobs` when a task's Run on host is chosen) through `compute_policy.enforce(...)`, which raises HTTP 403 with a message that names the policy and rule, for example `Create a SQL warehouse is blocked by compute policy "Cap warehouse size" (max-size-small): Warehouses larger than Small are not allowed.`

* The caller is a Cedar `User` (id is the username) who is a member of `Group` and `Role` entities named after the workspace groups and roles. Resources are `Warehouse`, `Instance`, `CloudAccount`, `Engine` and `Job`, all with the same attributes (`GET /api/policies/compute/meta` lists them): `size`, `size_rank` (2X-Small=1 ... 4X-Large=9), `type`, `engine`, `min_clusters`, `max_clusters`, `auto_stop_minutes` (0 = never), `max_runtime`, `est_cost_per_hour` (Cedar `decimal`), `provider`, `region`, `instance_type`, `disk_gb`, `host`, `task_type`, `components`, `tags` (`key=value` strings) and `tag_keys`. Attributes that do not apply to an action carry an empty value.
* Policies are validated against that schema when saved, so unknown attributes are rejected.
* Cedar semantics: allowed when some enabled `permit` matches and no enabled `forbid` matches. The built-in baseline policy `permit (principal, action, resource);` makes the workspace default-allow explicitly. It cannot be edited or deleted; disabling it makes the workspace default deny.
* A policy with assignments (users, groups or roles) is only evaluated for those principals. A policy with none applies to everyone. Administrators are not exempt from compute policies.
* `est_cost_per_hour` for warehouses is `DBU rate of the size x max clusters x USD_PER_DBU_HOUR (0.55)`, an estimate. For instances it is the provider's published hourly price, looked up only when an enabled policy mentions the attribute; if the provider publishes none it is 0.
* Limits: enforcement happens when an action is requested (create, edit, start, setup, choosing a host for a task). Existing warehouses, running instances and saved jobs that already violate a newer policy are not stopped; the next edit or start is checked. Scheduled runs of a job with a Run on host are not re-checked.

## Data policies (row filters and column masks)

* A row filter is a SQL predicate over one table. A column mask replaces one column with `hash`, `redact`, `partial`, `email`, `nullify` or a custom SQL expression using `{col}`. A mask can also target a catalog tag: every column carrying the tag, in every table, is masked (attribute based control). Governed tags restrict a tag key to a list of values, in the Policies tab and in the catalog's tag editor.
* Each policy is conditioned on the principal: `apply_to` (only the listed groups, roles and users) or `exempt` (everyone except them), with workspace administrators exempt by default (`admins_exempt`). Predicates and custom masks may call `is_account_group_member('g')`, `has_role('r')` and `current_user()`, resolved for the running principal.
* Enforcement is a rewrite at the one place every statement passes: `get_engine()` returns a `GovernedEngine` whose `execute()` calls `rewrite.plan()`. That covers the SQL editor, SQL warehouses, notebooks, dashboard datasets, Vyx (queries and the sample rows sent to the model), apps, jobs, alerts, the catalog sample and insights, and the playground tools. Principals no policy applies to (administrators by default) get their SQL back byte for byte and pay only a cached policy lookup.
* The rewrite replaces each read of a restricted table with a derived table that applies the masks in its projection and the filters in its WHERE clause: `FROM sales.customers c` becomes `FROM (SELECT id, <mask> AS email, ... FROM sales.customers WHERE <filter>) AS c`. Because it happens at the table reference, it covers JOINs, subqueries (including correlated and LATERAL), CTEs (a CTE that shadows a table name is resolved with sqlglot's scoping, so `WITH customers AS (SELECT * FROM customers)` still rewrites the inner read), UNION/INTERSECT/EXCEPT, `SELECT *`, whole-row references, PIVOT, INSERT ... SELECT and CREATE TABLE AS sources, comments and quoting or case tricks. User predicates run on masked values, so filtering on a masked column cannot reveal the real value.
* Name resolution follows `USE` and `SET search_path` inside the statement and the engine's default catalog and schema. A bare name that matches policies in several schemas, or a statement that changes the search path in a way the rewrite cannot follow, is refused as ambiguous rather than guessed.
* Views: for a restricted principal, a view that reads restricted tables is expanded inline (DuckDB and PostgreSQL), so its tables are rewritten too, to a depth of four.
* Fail closed, for a restricted principal only: statements that cannot be parsed and mention a restricted table; UPDATE, DELETE and MERGE on restricted tables; renaming restricted tables or their columns; ATTACH, COPY (except `COPY (SELECT ...) TO 'file'` into a volume, below), INSTALL, LOAD, EXPORT, CALL, DO, PREPARE, EXECUTE; CREATE of anything but tables, views, schemas, indexes and sequences; dynamic and file-reading functions (`query`, `query_table`, `read_text`, `read_blob`, `glob`, `pg_read_file`, `dblink` and friends); file readers (`read_csv`, `read_parquet`, `*_scan`, direct `FROM 'file'`) except on files inside catalog volumes; column statistics tables (`pg_stats`); Spark direct file queries (`delta.\`path\``). A restricted table referenced somewhere the rewrite cannot reach is refused, not allowed. Denials are HTTP 403 from `/api/sql/execute` and the warehouse execute endpoint, are logged to query history, and are audited.
* Files in volumes: a file reader (`read_csv`, `read_csv_auto`, `read_parquet`, `read_json`, `sniff_csv`, `parquet_scan` ...) on a literal path is allowed only when the path lies inside one volume and the person holds READ VOLUME on it, and `COPY (SELECT ...) TO 'file'` only with WRITE VOLUME (plain format options only). Both questions go to the resolver (`rbac.decide_object`, the one the volume routes ask), so grants, ownership, administrators, data stewards, table access mode and API token scopes decide them here exactly as there. A path that cannot be traced to one volume is refused: outside the volumes root, a remote or `file:` address, a relative path, the root or a folder above a volume, `..` or a link that ends in another volume or outside the root, a pattern with a match outside the volume it starts in, a name built at run time, a list of files. Readers that follow references stored in a file (`delta_scan`, `iceberg_scan`, `sqlite_scan`, `postgres_scan`, `mysql_scan`) stay refused.

### Guarantees

* For a principal a policy applies to, and a statement that reaches an engine through `get_engine()`, no value of a masked column and no row removed by a filter is returned by any statement shape the rewrite accepts, and statements it cannot prove safe are refused.
* Masks and filters apply to data movement made by that principal: a table they create from restricted data holds the masked, filtered rows.
* Vyx's cached schema context is keyed by principal, so sample rows masked for one user are never served to another.
* Policies follow table, schema and catalog renames and are removed when an object is dropped through the catalog.

### Limits

* The control is in the application. Anything that talks to the engine without `get_engine()` is outside it: the dbt CLI and other child processes with their own database connection, a database client connected directly to DuckDB or PostgreSQL. The PostgreSQL panel generates RLS and column privileges for the last case, see below.
* Objects created by someone a policy does not apply to (an administrator's table copy or view) hold whatever that person put in them; policies do not follow data into them. Views over restricted tables are expanded for restricted principals, but only for DuckDB and PostgreSQL; Spark views are not.
* Dashboard refresh timers and notebooks run as the workspace owner (administrator), so what they write is unmasked. Job runs act as the person who started them, or as the job's owner for scheduled, file arrival and Git triggered runs (`routers/jobs.py` copies the context into every task thread), so masks and filters apply to them. A request with auth disabled runs as the owner too; use a token or enabled auth to run as another principal. A kernel credential is only honored when `LAKEHOUSE_AUTH=enabled`.
* Renaming a restricted table or column with SQL is refused for restricted principals but allowed for exempt ones; after such a rename the policy still names the old identifier. Rename through the catalog, which moves the policies.
* A rewrite rewrites table references only; it does not hide that a row exists through side channels such as error messages, timing or `EXPLAIN` cost estimates, and aggregate functions over a filtered table reflect the filtered rows.
* A qualified column reference that includes the schema (`sales.customers.email`) is not supported on a rewritten table and fails with a binder error; use the table name or its alias.
* Predicates and custom masks are SQL in the dialect of the engine that runs them. A policy written for DuckDB is rewritten with DuckDB syntax even if the same table is queried through another engine.
* Column mask functions change the type of a masked column to text for `hash`, `redact`, `partial` and `email`.

### PostgreSQL defence in depth

`GET /api/policies/data/postgres-script?fqn=catalog.schema.table&engine=postgres` generates row level security policies (permissive allow-all plus restrictive filters for each condition) and column privileges (`REVOKE SELECT` then `GRANT SELECT (allowed columns)`) for `NOLOGIN` roles named `lh_g_<group>`, `lh_r_<role>` and `lh_u_<user>`; `POST /api/policies/data/postgres-apply` runs it (or its revert). Grant those roles to the database logins that should be restricted. Differences from the app rewrite: PostgreSQL column privileges can hide a column but not mask it, masks that apply to "everyone except" are skipped with a note, superusers and the table owner bypass RLS, and application users are not database roles, so the app itself never switches role.

## Model and endpoint access rules

`/api/policies/models/*` adds allow and deny rules for users and groups on one object or on every object of a kind (`*`), on top of the ML permission lists (`stores.ml` ACL). `routers/ml_permissions.has_level` and `require_level` consult them: a deny rule removes a level and everything stronger even if an ACL entry or group grants it; an allow rule grants a level like an ACL entry and makes the object restricted. Administrators are never affected. `POST /models/check` explains which ACL entry or rule decided an outcome.

## Trying it

* `POST /api/policies/data/preview` runs a table (or any statement) as a chosen user or group and returns the rewritten SQL, the policies that fired and the rows they would get; the catalog Policies tab wraps it.
* `POST /api/policies/compute/evaluate` returns the Cedar decision with one trace row per policy statement; the Compute policies settings page wraps it.
* `POST /api/policies/models/check` explains an access decision for a model or endpoint.
