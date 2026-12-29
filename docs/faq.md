# FAQ

Short answers to common questions. Each one points to the page with the full story.

## Getting in

### Why is there no sign-in page?

`make start` enables sign-in by default. If you launched the backend directly or set `LAKEHOUSE_AUTH=disabled`, the workspace runs as its owner on loopback only. Stop it, remove the override and use `make start` to enable accounts. See [Getting started](/help/getting-started).

### I turned sign-in on and cannot get in.

The first visit shows the setup page for the owner. From another machine, or behind a proxy, it asks for the setup code: the contents of `backend/data/control/setup_code` or the value of `LAKEHOUSE_SETUP_CODE`. If you forgot the owner's password, run `python -m app.auth.recover` on the server. See [Operations](/help/operations).

### The web app loads but every call fails with 400 or 403.

A 400 that says "host name this server is not set up to answer to" means the address in the request is not one the platform knows. Add its host name to `LAKEHOUSE_ALLOWED_HOSTS`, or set `LAKEHOUSE_ORIGINS` and `LAKEHOUSE_PUBLIC_URL` to the address people really use, and restart. A 403 "Cross-site request blocked" means the page's origin is not in `LAKEHOUSE_ORIGINS` (default `http://localhost:3000`).

### Can several people use one workspace?

Yes, with sign-in on. Give people the Viewer, Editor or Admin role, or a custom role, and add groups, data policies and ACLs as needed. Read the [security guide](/help/security-guide) first: people who can run code are as powerful as the platform's operating system user.

### Can we use our identity provider?

Yes. OpenID Connect and SAML 2.0 are supported, with role and group mapping. See [SSO setup](/help/sso-setup).

## SQL and data

### My query says "Warehouse busy".

DuckDB has one writer. A dbt run (or a long statement) holds the warehouse lock, and a statement that cannot get it within 120 seconds fails. Wait for the dbt run, cancel it from the Runs tab, or raise `LAKEHOUSE_WAREHOUSE_LOCK_TIMEOUT`. Do not open `warehouse.duckdb` with another tool while the platform runs. See [dbt](/help/dbt).

### A statement stopped after 30 minutes.

DuckDB statements have a wall-clock limit of 1800 seconds (`LAKEHOUSE_SQL_TIMEOUT_SECONDS`, `0` disables it). Spark and chDB statements have no such limit. See [SQL editor](/help/sql-editor).

### Why do I see masked values or fewer rows than my colleague?

A data policy applies to you. The Policies tab of the table lists the policies, and an admin can preview the table as you. The result in the SQL editor is marked as governed. See [Governance](/help/governance).

### Delta history, merge or change feed answers 403.

A row filter or column mask applies to you on that table, and those operations read the table files directly. Read the table through SQL instead. See [Catalog](/help/catalog).

### Where is my data stored?

In `backend/data`, `backend/warehouse.duckdb` and `backend/dbt_project` for the default environment, and in `backend/data/envs/<slug>` for the others. See [Operations](/help/operations).

### How do I read an older version of a Delta table?

`select * from t version as of 3`, `timestamp as of '2026-10-14 10:00:00'` or `t@v3`. See [Catalog](/help/catalog).

### An engine shows "unavailable".

The engine says what is missing. PostgreSQL needs its server binaries (`initdb`, `pg_ctl`), Spark needs a full JDK 17 or newer with the `jdk.incubator.vector` module, and Unity Catalog needs a JDK with `javac`. The first Spark start downloads Delta jars and the first Unity Catalog start installs the server, each taking about a minute.

## Notebooks, jobs and dbt

### Why can't I run a notebook cell or a job?

Running Python or SQL code, training a model and changing the feature store need the `code.execute` permission (the feature store also `catalog.write`), which Editor and Admin have and Viewer and Analyst do not. SQL-only jobs need only `sql.execute`. A `%sh` cell needs `shell.execute` and creating, starting or editing a hosted app needs `apps.create`; Admin and Owner hold both, Editor does not, and the button says so when you lack it. Ask a workspace administrator, who can clone Editor and add them. See [Jobs](/help/jobs).

### Why can't I see my colleague's notebook, query or dashboard?

Workspaces keep these private by default: only the person who made an item, administrators and the people it is shared with can see it. Each person's work lives in their home folder under **Users**. Ask the owner to use **Share**, or to move it into the **Shared** folder, where everyone has full permission. If the item is old and had no recoverable creator, it is in `Users/Unassigned` and only an administrator can open it until they share it. See [Governance](/help/governance).

### My notebook cell was killed.

A cell has a wall-clock limit (600 seconds by default), a CPU limit and a memory limit for the kernel (4096 MB by default). Idle kernels stop after 30 minutes, and each person can hold five. The limits are listed in [Operations](/help/operations).

### My schedule did not fire.

Schedules only fire while their environment runs. Environments flagged *Run schedulers continuously* run all the time. Others start on first use and stop when idle. Also check that the trigger is not paused and that the job has tasks. See [Environments](/help/environments).

### Can I run dbt from a terminal?

You can, but start runs from the dbt page or a job when you use DuckDB, because those take the warehouse lock. With Spark, stop the Spark engine first. See [dbt](/help/dbt).

## Environments

### Everything is refused with `environment_read_only`, `deploy_freeze` or `confirmation_required`.

These come from the protection settings of the environment. Read-only refuses changes. Deploy freeze blocks deploys and promotions. Require confirmation (HTTP 428) asks you to type the environment name, and the web app does this for you. See [Environments](/help/environments).

### A workspace answers `environment_suspended`.

An account admin suspended it. Resume it in the [account console](/help/account-console).

### How do I move work from development to production?

Use Settings, Environments, Promotion: preview, apply and, if needed, roll back. See [Environments](/help/environments).

## Experiments and models

### How do I log runs, traces and models from code?

Create an access token (Settings, Developer, Access tokens; it needs the `ml.write` scope to log and `ml.read` to read, or all permissions), then point the real `mlflow` client at the workspace:

```python
import os
import mlflow

os.environ["MLFLOW_TRACKING_TOKEN"] = "lks_..."   # or export it in the shell
mlflow.set_tracking_uri("https://your-workspace-address")   # in an environment other than the default: https://your-workspace-address/__env/<name>
mlflow.set_experiment("my-team/churn")
```

The Experiments, Models and Traces pages show the exact lines for your workspace. This works from any machine that can reach the workspace, as well as from a notebook, job or hosted app on the server. Every call is checked per experiment, run, trace, model and artifact with the same access levels as the pages: CAN_READ reads, CAN_EDIT logs and tags, CAN_MANAGE deletes. An experiment or model you cannot read answers like one that does not exist, searches list only what you can read, and an experiment or model you create belongs to you and stays private until you share it. The `mlflow` tracing and registry calls work; MLflow's own AI gateway, webhooks, datasets, scorers and GraphQL are not served, and a custom artifact location is refused. The environment's MLflow port on the server machine is closed to everything but the platform. See the [security guide](/help/security-guide).

### I get 401 or "Authentication required" from the MLflow client.

`MLFLOW_TRACKING_TOKEN` is missing, expired, revoked or belongs to someone who was deactivated, or the address is not the workspace's (the old `http://127.0.0.1:<port>` address of the MLflow server no longer answers anyone but the platform). A 403 that names `ml.write` or `ml.read` means the token's scopes are too narrow; a 404 on an experiment or model that exists means you have no access to it.

### The Experiments page has no "Open MLflow UI" link.

The MLflow web interface was on the loopback port of the server machine and open to any code there, so it is no longer served. Everything it showed is in the Experiments, Models and Traces pages, with the access levels of the workspace.

### A page says "MLflow is starting" or "A managed ML service is not answering".

MLflow starts on first use and restarts on the next request when it stops, which takes several seconds. Try again. If the message names a reason (a port in use, a missing package), fix that and open the page again; the environment's MLflow log has the details.

## AI

### Vyx says no model is configured.

Add a provider and a model endpoint under AI Gateway. See [Vyx](/help/vyx).

### Does Vyx see my data?

Vyx sends the question, the table and column names of the space and a few masked sample rows to the model you configured. The SQL it writes runs as you, read-only, with your data policies. Pick providers accordingly. See [Vyx](/help/vyx).

## Other

### An MCP server, destination or data source is refused because its host is private.

Outbound connections to loopback and private addresses are refused unless the host is listed in `LAKEHOUSE_FETCH_ALLOW_HOSTS`. The error message names the variable. See the [security guide](/help/security-guide).

### How do I back up the workspace?

Stop the platform and copy `backend/data`, `backend/warehouse.duckdb` and `backend/dbt_project` together. See [Operations](/help/operations).

### What shortcuts are there?

Press `?` anywhere, or choose Keyboard shortcuts in the account menu. Cmd+P or Ctrl+P focuses the global search.

### Where can I read the licence terms?

See [Licensing](/help/licensing).
