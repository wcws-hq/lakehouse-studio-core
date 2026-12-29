# Environments

Databricks-style environment switching for Lakehouse Studio. Users pick **Development**, **Production** or any custom environment (Staging, QA, a team sandbox) from the top bar. Every environment is a fully isolated workspace.

## Architecture

```
browser ──► proxy :8000 ──► dev instance   127.0.0.1:18001   data: backend/data (unchanged)
 (ls-env      │         └─► prod instance  127.0.0.1:18002   data: backend/data/envs/prod
  cookie)     └─ control plane: sign-in, /api/environments*, shared identity
```

* **One API process per environment.** Each instance is the unchanged FastAPI app (`app.main:app`) started by the proxy with
  `LAKEHOUSE_ENV`, `LAKEHOUSE_DATA_ROOT`, `LAKEHOUSE_DUCKDB_FILE`, `LAKEHOUSE_DBT_DIR`, `LAKEHOUSE_PORT_OFFSET`. Everything that touches disk or a port goes through `app/paths.py`, so an instance has its own SQLite stores, DuckDB warehouse, Delta/chdb/vector/git/MLflow/Feast/UC state, background schedulers (jobs, alerts, ingestion, serverless idle, apps, warehouses), managed subprocesses and connections.
* **The proxy** (`proxy.py`) listens on :8000, the address the frontend already calls. It picks the environment from the `/__env/<slug>/` path prefix, then the `X-Lakehouse-Env` header, then the `ls-env` cookie, then the default environment. An unknown slug in the prefix or the header is a 404 (`environment_unknown`), never a silent fall back to the default environment; only a stale cookie naming a deleted environment falls back. It authenticates the request, signs who the caller is and forwards it. HTTP bodies and responses stream both ways (SSE works), and WebSockets (hosted-app proxy) are bridged.
* **Instances are not reachable directly.** The proxy sends a claim in `X-Lakehouse-Proxy`: JSON signed with HMAC-SHA256 under a per-install secret (`control/install_secret`, mode 600), valid 30 seconds and only for one environment slug (`signing.py`). An instance refuses everything without a valid claim (403 `direct_access_denied`), including its own health check, and strips the header before the request reaches hosted app code (`gate.py`).
* **Calls back into the platform go through the proxy too.** Instances run with `LAKEHOUSE_API_URL=http://127.0.0.1:<proxy>/__env/<slug>` and report `request.base_url` with the same prefix, so notebook kernels, hosted apps, job workers and webhook URLs always reach their own environment. Kernel credentials are bound to the environment that minted them.
* **Single sign-on across environments.** Users, groups, roles, tokens, passwords, sessions, SSO settings and the cookie signing key live in the control directory (`control/identity.sqlite`, `control/auth.sqlite`, `control/auth_secret`). The proxy serves `/api/auth/*` itself, so signing in works whatever the state of the environments. The first start copies the existing identity out of `backend/data` into `control/`; the originals are left in place and become stale.
* **Per-environment role overrides.** Settings > Environments > *env* > Access replaces a user's roles inside one environment: admin in dev, viewer in prod. Instances apply the override wherever permissions are computed (`stores/settings.py`), and `/api/auth/me` reports the roles of the environment currently selected.
* **Per-environment audit.** Workspace audit entries are written to the environment's own `settings.sqlite`. Environment lifecycle, settings, access and promotion events are in the control audit (`GET /api/environments/audit`), and each promotion also writes an entry into the audit log of both environments.

## Where things live

| | dev (the original workspace) | other environments |
| --- | --- | --- |
| state directory | `backend/data` (never moved) | `backend/data/envs/<slug>` |
| DuckDB warehouse | `backend/warehouse.duckdb` | `backend/data/envs/<slug>/warehouse.duckdb` |
| dbt project | `backend/dbt_project` | `backend/data/envs/<slug>/dbt_project` |
| port offset | 0 (today's port numbers) | +1000, +2000, ... (a multiple of 1000, chosen at creation) |
| log | `backend/data/logs/dev.log` | `backend/data/logs/<slug>.log` |

`backend/data/control/` (environment definitions, identity, promotions, install secret), `envs/` and `logs/` live inside `backend/data` but are not part of any environment's own state; snapshots skip them.

Setting `LAKEHOUSE_HOME` moves all of the above (including dev's warehouse and dbt project) to another base directory; use it for tests so real data is never touched.

### Ports

Managed subprocess ports are computed by `app.paths.port(name, base)` and `port_range(name, low, high)`: the base number plus the environment's offset. No other code hard-codes one.

| service | base | prod (+1000) |
| --- | --- | --- |
| AI gateway (LiteLLM) | 4000 | 5000 |
| MLflow | 5010 | 6010 |
| model serving | 5100-5199 | 6100-6199 |
| Feast | 6566 | 7566 |
| Unity Catalog | 8085 | 9085 |
| hosted apps | 8600-8699 | 9600-9699 |
| SkyPilot API servers | 46600-46900 | 47600-47900 |
| managed Postgres (plus its slot, 0 for the primary and 1 to 15 for Managed PostgreSQL clones) | 54329 | 55329 |
| Managed PostgreSQL PgBouncer endpoint (plus the slot) | 54360 | 55360 |
| Managed PostgreSQL Data API, PostgREST (plus the slot) | 54390 | 55390 |

Internal instance ports are `--instance-base-port` + 1, + 2, ... (default 18001, 18002, ...), allocated when an environment is created.

## Running it

```bash
cd backend
./run.sh                        # proxy on :8000 and every configured environment
./run.sh --reload               # development: instances run with uvicorn --reload --reload-dir app
./run.sh --port 8100 --instance-base-port 18100     # alternative ports (tests)
```

`run.sh` is `python -m app.env.launcher`. The proxy starts all environments flagged *run schedulers* at boot (the default, because jobs, alerts and ingestion only fire while their environment runs) and restarts one that dies (back-off 2s ... 60s, five fast failures put it in the `error` state). Other environments start on their first request and stop after `idle_stop_minutes` without traffic. SIGINT or SIGTERM stops the proxy and every instance (process groups, then SIGKILL after 15s). If the proxy is killed with SIGKILL, instances notice within seconds and exit; a restarted proxy also stops leftovers from a previous run (`control/instances/*.pid`).

Switching from a bare `uvicorn app.main:app --port 8000` to the launcher needs no data migration: environment `dev` is created on first start and points at the existing `backend/data`, `backend/warehouse.duckdb` and `backend/dbt_project`. Run the API directly (without the launcher) and it behaves as a single workspace exactly as before; `GET /api/environment/current` then answers `{"managed": false}` and the UI hides the environment controls.

Environment variables read by the launcher and proxy: `LAKEHOUSE_AUTH` (`enabled` or `disabled`), `LAKEHOUSE_ORIGINS`, `LAKEHOUSE_HOME` (base directory, tests), `LAKEHOUSE_CONTROL_DIR`. Every variable of the backend is listed once in `backend/README.md`.

## Environment settings

All stored in the control plane (`control/control.sqlite`), edited in Settings > Environments, applied by instances within about a second (no restart).

* **General:** name, slug (fixed), description, colour tag (red, amber, green, blue, accent, gray), default engine (used when a request names none) or default warehouse (its engine is used), **dbt target name** and **schema suffix**.
* **Protection** (for any environment; Production is the usual case):
  * `protected`: shows the persistent banner; promotions into it ask for the typed name.
  * `read_only`: mutating API verbs are refused with 403 `environment_read_only`, except an allow-list of endpoints that only read (query execution, previews, Vyx questions, inference, user-level notification state, cancel buttons; `protection.READ_ONLY_ALLOWED`, extendable per environment with `readonly_allow`). SQL is classified token by token (`sqlguard.py`): reads pass, DDL, DML and anything unrecognised is refused, with a message that names the statement. The same check sits in the governed engine, so jobs, alerts, kernels and apps are stopped too. dbt seed/run/build and promotion are refused.
  * `require_confirm`: deletes, stopping compute (warehouses, engines, serving, serverless, services), VACUUM and `DROP`/`TRUNCATE`/`DELETE` statements answer 428 `confirmation_required` until the request carries `X-Lakehouse-Confirm: <environment name>`; the UI asks the user to type the name and repeats the request.
  * `deploy_freeze`: app deploys, Git pull/merge/checkout and webhooks, dashboard publishing, serving endpoint creation, model stage changes, job definition changes and promotions are refused with 403 `deploy_freeze`.
  * `settings_editors`: user names or group names allowed to change the environment's settings. Empty means any admin of the environment. The workspace owner is always allowed.
* **Variables:** key/value pairs, optionally secret (encrypted at rest with a key derived from the install secret, masked in the API and UI). They are injected into dbt runs, notebook kernels (and so notebook and Python job tasks), hosted apps and local serverless workers. Changes apply to the next process started; running workers keep the values they started with.
* **Access:** role overrides per user, see above.
* **Connections:** *copy from environment* copies LLM providers, cloud connections, Git credentials, notification destinations, MCP servers, marketplace providers and external engines from another environment, re-keyed for the target. The target is restarted for it. Cloning with *exclude secrets* leaves all of them out.

### dbt target per environment

Under the launcher each environment gets a generated `dbt-profile/profiles.yml` in its own state directory (`dbt_profile.py`): the profile name from `dbt_project.yml`, `target` = the environment's dbt target (default: its slug with hyphens as underscores), `path` = the environment's own DuckDB file, `schema` = `main` plus `_<suffix>` when a suffix is set. The workspace project's own `profiles.yml` is not used; projects checked out from a Git folder that bring their own profile still use it. So `dbt run` in prod builds into prod's warehouse file under target `prod`. DuckDB has one database per file, so there is no separate database suffix; the file is the database.

## Creating environments

*Create environment* (top bar or Settings): name, slug, template **empty** (a dbt skeleton, empty stores) or **clone** (snapshot of another environment), colour, protected, run schedulers. A clone (`clone.py`) takes a consistent copy of a running source: SQLite stores through the online backup API, the DuckDB file and its WAL under the same exclusive lock the engine uses, files for Delta/vector/git/volumes/MLflow/Feast, with absolute paths, ports and run state rewritten so the clone never writes into the source. Managed Postgres, Spark and Unity Catalog metadata are not copied (they pin absolute locations and are locked by their servers); the new environment starts its own.

Environments cannot be renamed by slug. Deleting one stops it and removes its definition; its data stays on disk unless *delete data* is ticked (typed confirmation).

## Promotion (dev to prod, bundle style)

Settings > Environments > Promote. Choose source, target and asset kinds: queries, notebooks, dashboards, alerts, jobs, Vyx spaces, agents, skills, dbt project files, ingestion pipelines, prep flows, role assignments, compute policies (`assets.py`).

1. **Preview** exports the source, applies the mapping rules, then runs the target's import in dry-run mode: every asset is *new*, *changed* or *unchanged*, identified by name (queries and notebooks by workspace path, dbt files by relative path) with a content hash that ignores ids, timestamps, run history and secrets. *Changed* assets show before/after.
2. **Mapping rules** rewrite environment-specific references in the source payload: engine, warehouse, catalog and schema names, plus text find/replace.
3. **Apply** upserts the selected assets idempotently, creating folders as needed. Importing twice changes nothing. Dry run does everything except write.
4. Everything an apply overwrote or created is stored as a **rollback bundle** (`control/promotions/<id>.json`); *Rollback* restores previous versions and deletes assets the promotion created.
5. A promotion writes an audit entry in both environments and the control audit.

Rules: the acting user needs a write role in the *target* environment (role overrides apply); a read-only or frozen target blocks it; a protected target with `require_confirm` needs the typed name. Secrets are never exported; an existing asset keeps its stored secrets on import and a new asset starts without them. Not promoted: dashboard subscription schedules, upload-based ingestion pipelines, row filters, column masks, model rules, and `profiles.yml`.

## HTTP API

Control plane (served by the proxy; no instance involved):

```
GET    /api/environments                          list with status; `current` = environment of this browser
POST   /api/environments/switch                   {slug}: starts it when stopped, sets the ls-env cookie
POST   /api/environments                          create (template empty|clone)
GET/PATCH/DELETE /api/environments/{slug}         read, change settings, delete (?confirm=<name>&delete_data=)
POST   /api/environments/{slug}/start|stop|restart
GET/PUT /api/environments/{slug}/variables        GET/PUT .../role-overrides
GET    /api/environments/connection-kinds         POST /api/environments/{slug}/copy-connections
GET    /api/environments/audit                    lifecycle, settings, access and promotion events
GET    /api/environments/promotions/kinds         POST .../promotions/preview   POST /api/environments/promotions
GET    /api/environments/promotions[/{id}]        POST .../promotions/{id}/rollback
POST   /api/environments/restore-from-backup     restore a backup into a new environment (account admin; see app/ops/README.md, Backups and restore)
POST   /api/environments/{slug}/restore-backup   restore a backup in place (typed environment name)   GET /api/environments/restore-jobs/{id}
GET    /api/health                                proxy health and instance states
```

Instance side (`routers/environments.py`, reached through the proxy): `GET /api/environment/current`, `GET /api/environment/assets`, `POST .../assets/export|import|restore`, `POST .../audit`.

## Permissions

Reading needs a signed-in user. Switching needs a signed-in user (read-only roles may switch) whom the workspace admits: a workspace restricted to assigned users is hidden from, and refuses, everyone else except account admins, and a suspended workspace cannot be switched to, started or restarted (see `app/account/README.md`). Creating and deleting environments needs the account admin role. Changing an environment's settings, variables, access, connections or lifecycle needs `admin.manage` in that environment and, when `settings_editors` is set, membership in it.

## Verification notes and limits

* Role overrides replace permissions and displayed roles; data-policy matching by roles that come only through group membership still uses the user's own groups.
* Hosted-app, kernel and job callbacks assume the proxy is reachable at the address the instance was started with (`127.0.0.1:<proxy port>`).
* One proxy per machine; there is no multi-host mode.
* Offsets are multiples of 1000 up to 9000, so at most ten environments. An offset that would put a managed service on a port the control plane itself listens on (the proxy, an instance) is skipped when one is chosen and refused (409) when one is given: with the default proxy on :8000, offset 4000 would put the AI gateway (4000) on it.

## More than one process per environment (`LAKEHOUSE_WORKERS`)

With `LAKEHOUSE_WORKERS=N` (default 1) the manager runs, per environment, the primary on the environment's `instance_port` and N-1 front processes on free loopback ports (`Manager._tend_fronts`, logs `data/logs/<slug>-w<i>.log`, pid files `<slug>-w<i>.pid`). Fronts start once the primary answers, die with it, and are restarted by the supervisor. `Proxy._relay` asks `Manager.route` where a request goes: `routing.py` lists the (method, path) pairs a front may serve, the front with the fewest requests in flight wins against the primary, everything else goes to the primary; a refused connection or a front's 421 `X-Lakehouse-Retry: primary` is retried once on the primary. The role of a process is `app/workers.py` (`LAKEHOUSE_WORKER_ROLE`, set by the manager). Design, audit and measurements: `docs/scale.md`, "More than one process". Checks: `scripts/check_workers.py`.
