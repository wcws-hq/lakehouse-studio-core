# Operations

This page is for the person who runs Lakehouse Studio: starting and stopping it, where things live, the settings you can change, how to back up and recover, and what to check when something is wrong.

## Processes

`backend/run.sh` starts the **control-plane proxy** (port 8000 by default) and one **API process per environment**. The proxy:

* starts every environment flagged *Run schedulers continuously* at boot (the default), because jobs, alerts and ingestion only fire while their environment runs;
* starts other environments on their first request and stops them after their idle time;
* restarts an environment that dies, with a back-off from 2 to 60 seconds. Five quick failures put it in the `error` state and the proxy stops retrying; the next request for it, or a Start or Restart in Settings, tries again;
* on SIGINT or SIGTERM stops every instance (process groups first, then SIGKILL after 15 seconds). If the proxy is killed with SIGKILL, instances notice within seconds and exit. A restarted proxy stops leftovers from an earlier run.

Managed helpers run next to each environment when you use them: the AI gateway (LiteLLM), MLflow, model serving, Feast, Unity Catalog, managed PostgreSQL, Spark and hosted apps. Their ports are the base port plus the environment's offset (see [Environments](/help/environments)). Use `--port` and `--instance-base-port` to run a second copy, and `--reload` for development. When the sandbox helper is installed, hosted apps run in sandbox units that the helper stops when the API restarts: after a restart an app shows as stopped, with a line in its log, until someone starts it again (without the helper, apps survive a reload as before; see [Security guide](/help/security-guide)).

Run it as a service so it starts at boot: see [Deploy](/help/deploy) and the `lakehouse service` commands in [Command line and SDK](/help/sdk-cli).

## Where data lives

| What | Where |
| --- | --- |
| Default environment | `backend/data` (state), `backend/warehouse.duckdb`, `backend/dbt_project` |
| Other environments | `backend/data/envs/<slug>` |
| Control plane (environments, identity, sessions, SSO, promotions, account state, install secret) | `backend/data/control` |
| Logs | `backend/data/logs/<environment>.log` (files are owner-only) |

`LAKEHOUSE_HOME` moves all of it to another base directory, and `LAKEHOUSE_CONTROL_DIR` moves only the control directory. Use a throwaway `LAKEHOUSE_HOME` for tests so real data is untouched.

## Settings reference

Every variable is read in one module and listed in `backend/README.md`. The ones you change most often:

| Variable | Meaning | Default |
| --- | --- | --- |
| `LAKEHOUSE_AUTH` | `enabled` or `disabled` | `enabled` via `make start`; `disabled` when launching the backend directly |
| `LAKEHOUSE_ORIGINS` | browser origins allowed to call the API with cookies | `http://localhost:3000` |
| `LAKEHOUSE_ALLOWED_HOSTS` | extra Host names the platform answers to (any other Host gets 400), with sign-in on and off | loopback and the hosts of the origins and public URLs |
| `LAKEHOUSE_PUBLIC_URL` | web app address, used in redirects and notification links | first origin |
| `LAKEHOUSE_API_PUBLIC_URL` | API address, used for the OIDC redirect URI, SAML URLs and webhook URLs | request address |
| `LAKEHOUSE_COOKIE_SECURE` | `1` forces the Secure flag on the session cookie | https only |
| `LAKEHOUSE_SETUP_CODE` | code for the first-owner setup from another machine | contents of `control/setup_code` |
| `LAKEHOUSE_FETCH_ALLOW_HOSTS` | hosts that may be private for outbound connections | empty |
| `LAKEHOUSE_SAML_ALLOW_PRIVATE_HOSTS` | `1` lets the SAML metadata fetch use http and private addresses | off |
| `LAKEHOUSE_SQL_TIMEOUT_SECONDS` | wall-clock limit of one DuckDB statement, `0` disables | `1800` |
| `LAKEHOUSE_WAREHOUSE_LOCK_TIMEOUT` | seconds a statement waits for the DuckDB warehouse lock | `120` |
| `LAKEHOUSE_KERNEL_CELL_TIMEOUT`, `..._CELL_CPU`, `..._CPU_LIFETIME`, `..._MEMORY_MB` | notebook kernel limits | 600 s, 1200 s, 4 h, 4096 MB |
| `LAKEHOUSE_KERNEL_MAX_PER_USER`, `LAKEHOUSE_KERNEL_MAX_TOTAL` | kernels per user, and per environment | `5`, `64` |
| `LAKEHOUSE_APPS_MAX_RUNNING` | running hosted apps per environment | `20` |
| `LAKEHOUSE_MAX_BODY_MB`, `LAKEHOUSE_MAX_UPLOAD_MB` | request body ceilings | `32`, `4096` |
| `LAKEHOUSE_MAX_INSTALL_MB`, `LAKEHOUSE_MAX_INSTALL_ROWS` | most data files (MB) and rows one Marketplace install of a shared table may copy, checked before the download and while it streams; over either the install is refused with 413 | `2048`, `50000000` |
| `LAKEHOUSE_ALLOW_UNSANDBOXED_SKILLS` | `1` lets agent skills run without an OS sandbox | off |
| `LAKEHOUSE_VAPID_SUBJECT` | contact for web push | `mailto:admin@lakehouse.local` |
| `LAKEHOUSE_DOCS_DIR` | directory of the markdown files shown in the Help center | `docs/` at the repository root |
| `NEXT_PUBLIC_API_URL` | API address for the web app, set before `next build` | `http://localhost:8000` |

Variables the launcher sets for each instance (`LAKEHOUSE_ENV`, `LAKEHOUSE_DATA_ROOT`, `LAKEHOUSE_PORT_OFFSET` and so on) are not meant to be set by hand. Child processes receive an allow-list environment, so a variable you export in your shell does not reach kernels, apps or the gateway. Configure credentials in the app instead.

## Reverse proxy and TLS

Put a reverse proxy in front of both the web app (port 3000) and the API (port 8000) and terminate TLS there. Then:

* set `LAKEHOUSE_ORIGINS`, `LAKEHOUSE_PUBLIC_URL` and `LAKEHOUSE_API_PUBLIC_URL` to the public addresses and set `NEXT_PUBLIC_API_URL` to the public API address before building the web app, so the Content-Security-Policy names the right API;
* pass the WebSocket upgrade for the hosted-app proxy and do not buffer streaming responses (server-sent events carry run logs and chat answers);
* rate limit `/api/webhooks/git/` and `/api/sharing/delta/` at the proxy, and limit by the real client address there;
* the platform takes the client address from `X-Forwarded-For` only when the request comes from a trusted proxy (`LAKEHOUSE_TRUSTED_PROXIES`, default loopback, so a proxy on the same machine works). Behind Cloudflare see "Behind Cloudflare" in [Deploy](/help/deploy). With that in place the account IP access lists judge the real visitor addresses; without it, list the proxy's address. If a list locks everybody out, `python -m app.auth.recover --disable-ip-access-lists` on the server switches them off.

## Health and monitoring

* `GET /api/health` answers `{"status": "ok"}`. When sign-in is on, that is all the control plane reveals to anonymous callers.
* Each instance writes its log to `backend/data/logs/<environment>.log`, and the Engines, Compute and Settings, Environments pages show the state of what the environment runs.
* **Diagnostics** (Operations > Diagnostics) records every API request as metadata, every browser, server and background error, and lets you trace a reference ID back to the request, the error, the audit rows and the log lines. See [Diagnostics](/help/diagnostics).
* **Query History** shows slow and failed statements. Alerts and job notifications go to the destinations you configure under Settings, Notifications.
* `python scripts/smoke.py` in `backend` checks a running stack, including pages and wiring (see `backend/README.md`).


## Backups and restore

The state of the platform is files. For a consistent copy:

1. Finish [Managed PostgreSQL backups](/help/managed-postgresql#backups-and-recovery) and stop each running managed PostgreSQL instance in Managed PostgreSQL. These clusters can outlive the application. Stop other writers to the data as well.
2. Run `make stop` or `lakehouse service stop`. Copying live SQLite and DuckDB files can capture a half-written state.
3. Copy `backend/data/`, `backend/warehouse.duckdb` and `backend/dbt_project/` together. If `LAKEHOUSE_HOME` is set, copy that directory instead. Include any paths configured separately for environment data, `LAKEHOUSE_CONTROL_DIR`, `LAKEHOUSE_DUCKDB_FILE` or `LAKEHOUSE_DBT_DIR`. Keep the control directory, including `aiprotect/`, from the same point in time as the data.
4. Keep an encrypted copy off the host with access limited to backup operators. It contains both sealed secrets and their keys. Store recovery passphrases separately.

To restore, stop the platform, put the files back with the same owner and modes (the data root is mode 700), and start it. To copy one environment while the platform runs, use **Clone** in Settings, Environments: it takes a consistent copy with the SQLite online backup API and the warehouse lock. Document Intelligence keeps its database, original files, parsed models and trained classifiers in the `docintel` folder of each environment's data directory, so a file copy, a backup and a clone all include them; a clone that excludes secrets leaves out the key that encrypts stored documents (see the [Document Intelligence guide](/help/docintel-guide#environments-promotion-and-backups)).

### Backups in the app

**Settings, Backups** (administrators; people with the metrics permission can read the list) takes a consistent copy of the running environment, lists, verifies, downloads and deletes backups, and restores one. A backup always holds the workspace databases, the SQL warehouse and the dbt project; **Include Delta tables and other files** adds Delta tables, vector indexes, Git repositories, volumes and ML artifacts. Secrets (API keys, tokens, connection passwords) are left out unless you include them, which needs a passphrase because that backup is encrypted. A schedule (every N hours or daily at a UTC time, with a retention count and an optional passphrase) keeps running after a restart: the last attempt is stored with the schedule, and a backup that came due while the server was down runs at the next check.

A backup never holds user accounts, passwords and sign-in settings (they belong to the account and are shared by every environment), the PostgreSQL data of the managed cluster and of Managed PostgreSQL instances (clusters, pgBackRest repositories, pooler and Data API files; Managed PostgreSQL has its own backups), Unity Catalog and Spark managed tables, logs, or other environments. Delta Sharing recipient tokens are kept only as hashes; a restore into a new environment of a backup made without secrets revokes them, so the new environment does not serve shares to the source's recipients.

**Restore** works two ways. Into a new environment, nothing existing changes. In place, you type the environment name to confirm, a safety backup of the current state is taken first, the environment is stopped, the state is swapped in and started again; if any step fails the previous state is put back. Before either, the archive checksum is verified and the free disk space must cover twice the unpacked size; an archive with a path outside its folder or a link that leaves it is refused, device and pipe entries are skipped and setuid bits are dropped.

## Upgrades

Follow the [upgrade steps](/help/deploy#upgrade) to back up the stopped installation, update the code, rebuild the web app and restart.

### SQL runs as its own database role, and exposed secrets are replaced (behaviour change)

What people will notice: nothing in the SQL editor changes for ordinary queries. SQL on a managed PostgreSQL (Managed PostgreSQL) instance no longer runs as the cluster's superuser. It runs as the role `lakehouse_sql`, so `COPY ... PROGRAM`, `pg_read_file`, `lo_import`, reading `pg_authid` or `pg_shadow`, `CREATE EXTENSION`, `ALTER SYSTEM`, creating roles and ending other sessions fail with PostgreSQL's own "permission denied". Install extensions on Managed PostgreSQL > Extensions. Every database login issued on the Connect tab stops working once and shows "Not finished" until its owner presses Rotate; a login for someone who does not administer Managed PostgreSQL reaches only the tables that person has grants for. Remote worker hosts get the same role.

What the upgrade does, once per instance, the first time the instance is up with the new version (idempotent, safe to repeat; see [Managed PostgreSQL](/help/managed-postgresql) for the details): prepares the SQL role, replaces the platform role's password (the engine's sealed settings hold the new one, pgBackRest takes it from there at its next call), replaces the Data API login and signing secret and restarts PostgREST if it is on, locks every issued Connect login, rewrites PgBouncer's user list and disconnects its clients, and lists any other role that still holds a password. It writes one audit row, `lakebase.security.rotate`, only when an administrator calls the route; the automatic run is logged and recorded in the instance's security state.
Before upgrading, record which owners will need to rotate their logins and take a verified backup of each instance. After restarting, check `GET /api/lakebase/postgres/security` for `rotation.current` and review `unmanaged_roles` with the owners. Verify backups, Data API access and the connection endpoint before asking users to rotate their logins in **Compute > Managed PostgreSQL > Connect**.

### Workspace items are private by default

What people will notice: the notebooks, saved queries and dashboards of other people are no longer listed, searched or openable until they are shared. The workspace now has the three special folders of Databricks. **Shared** gives everyone full permission (CAN_MANAGE) on what is filed in it. **Users** holds one home folder per person, `Users/<username>`, private to that person and to administrators; it is kept when the person is deactivated. **Git folders** sit beside them, and the root, **Workspace**, lists them. None of these can be renamed, moved or deleted. A person without permission does not see an item in lists, search, Recents, lineage or Discover, and opening it by link gives a 403 page.

What the upgrade does, once:

* Existing items under the old single Home move into the home folder of their recorded owner, the person who made them. The old Drafts folder is dissolved the same way.
* Items with no recoverable creator go to `Users/Unassigned`, which only administrators see. Dashboards made before creators were recorded were handed to the person who published them, otherwise they go to Unassigned.
* Every person's home folder is created, and the Shared folder gets its access list.
* One audit row, `workspace.visibility.default`, records that the setting defaulted to private.
* Nothing is deleted and no access list you set before changes.

To go back to the old openness, open Settings > Identity and access > Workspace items and choose Open, or call `PUT /api/rbac/workspace-visibility` with `{"mode": "open"}`. Everyone with the permission then sees items nobody restricted, as Databricks does, except what is filed in a personal folder (`Users/<username>` and `Users/Unassigned`), which stays private; the new folder layout stays and nothing is moved back. Choosing Private again restores the rule. The page and the call show a preview first.

What to tell members: put work other people need in the Shared folder, or use Share on the item and name the people or groups. Ask an administrator when an old item has vanished from your list, because it may be in Unassigned.

### Objects belong to the people who made them (behaviour change)

What people will notice: an Analyst, Editor or anyone else with `sql.execute` or `catalog.write` can no longer change, delete, deploy, start, stop or reconfigure an experiment, registered model, serving endpoint, feature view, agent, MCP server, hosted app (files, environment, restart), skill, AI Search index, evaluation set, Document Intelligence object, warehouse, job or Vyx space that someone else made. They hold what an access list gives them, and nothing else. In the default private mode they also stop seeing such objects until they are shared; the object answers "not found". In open mode they can read them.

Who keeps working: the person who made an object holds CAN_MANAGE on it, and administrators manage everything. Vyx spaces (CAN_RUN) stay usable by every signed-in person (finding F13), the gateway's published aliases stay callable by everyone, and shared extraction schemas, taxonomies and policies stay usable. Jobs are no longer in that list (round two, vuln-0001): a job, its runs, logs and output belong to its creator, the person it was handed to and administrators. Scheduled, file arrival, continuous and Git push runs act as the stored Run as account (or the owner) and are not affected. A person who ran someone else's job, or a job that runs another person's job as a task, now needs Share (CAN_MANAGE_RUN on that job; for a nested job the account the parent runs as needs it). In `open` mode everyone sees every job read only (CAN_VIEW).

What the upgrade does, once, at start (idempotent):

* Every existing object gets its creator recorded: from the store (a creator column or the MLflow owner tag), otherwise from the first successful create in the audit log, otherwise `unassigned`. Nothing is deleted, no access list changes.
* An object marked `unassigned` is for administrators only. Open it in the product as an administrator and use Share to give it to the people who should have it (a registered model can also be handed over with its owner field).
* Hosted apps now run as their creator: if someone else's app was relying on the Editor role to be changed, ask its creator or an administrator for CAN_MANAGE.
* The knowledge graph, lineage and Discover show each person only what they may see. The first page load after the upgrade rebuilds that person's view.

Check it: `scripts/check_ml_ownership.py` (every kind, every grant level, the migration and a sweep of every GET route for leaks) and `scripts/check_workspace_privacy.py`.

### Writes now follow table access

What people will notice: in `grants` mode (and in `open` mode once an object carries a grant), Marketplace installs, ingestion pipelines, Visual Data Prep outputs, dbt runs, Delta writes, volume uploads, Document Intelligence results and the sample content need the same privileges as the SQL editor. A person with only the Analyst role can no longer install a Marketplace dataset over somebody else's table; the answer is a 403 that names the privilege (CREATE SCHEMA on the catalog, CREATE TABLE on the schema, MODIFY on the table) and who can grant it. A person who made a table owns it and can replace it. Administrators and data stewards (`catalog.admin`) are not limited, and a workspace with no grants and no deny rules behaves as before.

What the upgrade does, once: it adds the `run_as` column to ingestion pipelines and `installed_by` and `added_by` columns to the Marketplace tables. Nothing is deleted.

What to do afterwards:

* Open each scheduled ingestion pipeline and save it. Until then its scheduled runs fail with "saved before the person it runs as was recorded", because the run acts as the person who last saved the pipeline and an older pipeline does not say who that was. Manual runs are unaffected.
* Check the owner of scheduled jobs, alerts, quality suites, monitors, maintenance policies and sensitive data schedules: they run as that person, and fail with a clear message when the person was deleted or lost the privilege.
* dbt runs by people the mode limits are refused when the selection cannot be resolved to relations, or when the project has on-run hooks, Python models or its own `profiles.yml`; administrators are not affected. Run those as an administrator or a data steward.
* To check the result on your own copy, run `python scripts/check_write_paths.py` in `backend`.

## The code execution sandbox

Kernels, job Python tasks, hosted apps and package installs run in confined systemd units when the sandbox helper is installed (`docs/deploy.md`, Run user code in a sandbox). Day to day:

* **State.** Settings, Code execution shows whether runs are confined, refused or unconfined, and which controls the host enforces. The same facts are at `GET /api/sandbox/status` (a sentence for everyone, details for `admin.manage`).
* **Setting.** `execution_sandbox` is `auto`, `required` or `best_effort`; changing it is audited as `sandbox.settings.update`. With `required` and no working helper every kernel, job Python task, hosted app and package install is refused with a sentence that points at the fix, so test with `sudo scripts/vm_sandbox_selftest.sh` before you switch to it.
* **Running sandboxes.** Each run is a transient unit named `lakehouse-sbx-<name>-<random>` (the name carries the notebook, app or run id): `systemctl list-units 'lakehouse-sbx-*'`. The helper logs every request to the journal: `journalctl -u 'lakehouse-sandbox@*'`. A unit stops when the platform's connection to it closes, so restarting the platform ends running kernels and hosted apps (apps show as stopped until someone starts them). Orphans are not expected; `sudo systemctl stop 'lakehouse-sbx-*'` clears them.
* **Disk.** Workspaces live under `<data>/sandbox/` (per-person scratch, package environments, wheel cache, workspace file snapshots) and `<data>/apps/`. A run's own directory is removed when the run ends. A person's scratch directory survives kernel restarts and is emptied, with the kernel stopped, when it grows past the scratch limit on the Settings page; package environments are trimmed by the package limits (maximum environments and size).
* **After an upgrade.** Run `deploy/sandbox/install-sandbox.sh --yes` again so the helper and its units match the checkout (it changes only what differs), then `sudo scripts/vm_sandbox_selftest.sh`.
* **Not covered.** dbt, MCP stdio servers, document parsing and the managed sidecars run as the platform user.
* **Checks.** `backend/scripts/check_sandbox.py` (platform side, with a fake helper), `check_sandbox_helper.py` (the helper's validation, unit properties and protocol; run it as root on the server with `SANDBOX_CHECK_TMP=/var/tmp` for the real thing), `check_packages.py`, `check_kernel_data.py` and `check_workspace_files.py` run on a laptop. They do not replace `scripts/vm_sandbox_selftest.sh`, which is the only one that proves the server itself enforces the controls.

## Housekeeping

* **Audit purge.** Audit rows are never deleted when new ones are written. Switch on the automatic daily purge (Operations > Audit > Retention), or schedule `POST /api/settings/audit/purge` (needs `admin.manage`, body `older_than_days` of at least 30, default the retention setting) with an admin API token that carries the `admin.manage` scope (enable admin scopes in the token policy first), for example weekly, or the table grows without bound. Entries from the last 30 days are never removed, whatever the request asks. Each purge writes its own audit entry.
* **Old promotions.** `control/promotions/*.json` hold rollback bundles. Delete the ones you no longer need.
* **Disk.** Delta tables, DuckDB files, MLflow artifacts, serverless images (`~/.cache/lakehouse-studio/serverless-images`) and Spark and Maven caches are the big consumers.

## Recovery

* **Locked out.** On the server: `cd backend && .venv/bin/python -m app.auth.recover` sets a new password for the owner. `--user alice@example.com --reset-mfa` removes a person's second factors. `--reset-mfa --keep-password` keeps the password. As a last resort, start once with `LAKEHOUSE_AUTH=disabled` on loopback, fix accounts in Settings, and restart without it.
* **Environment in the `error` state.** The status carries a `last_error` that points at `backend/data/logs/<environment>.log`. Read the log, fix the cause, then use Restart in Settings, Environments.
* **"Warehouse busy".** A dbt run or a long statement holds the DuckDB lock. Wait, cancel it from the dbt Runs tab or the SQL editor, or raise `LAKEHOUSE_WAREHOUSE_LOCK_TIMEOUT`.
* **Engine unavailable.** Open Engines. Each engine states what is missing: PostgreSQL server binaries, a JDK for Spark, `javac` for Unity Catalog.
* **Lost `compute/secret.key`.** Stored engine passwords become unreadable and the engine reports an authentication failure. Set a new password in Engines.


