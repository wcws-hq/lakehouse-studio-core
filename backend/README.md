# Lakehouse Studio backend

FastAPI app (`app/main.py`) managed with uv. Run it through the launcher so that environments work (see `app/env/README.md`):

```bash
cd backend
./run.sh                                          # control-plane proxy on :8000 and every environment instance
./run.sh --port 8100 --instance-base-port 18100   # another set of ports (tests)
```

Every router in `app/routers` that exposes `router` is mounted automatically. Each package under `app/` has its own README for its internals.

## Configuration

One place per kind of setting:

* **Storage and ports:** `app/paths.py` (`data_dir`, `data_file`, `duckdb_file`, `dbt_dir`, `port`, `port_range`). Nothing else builds a path from `backend/data` or hard-codes a managed-subprocess port. The base port of every service is in the table in `app/env/README.md`.
* **Public addresses:** `app/auth/config.py` (`allowed_origins`, `frontend_url`, `api_public_url`).
* **Frontend:** `NEXT_PUBLIC_API_URL` (default `http://localhost:8000`, `frontend/src/app/lib.ts`).

Environment variables you set (each is read in one module):

| Variable | Meaning | Default |
| --- | --- | --- |
| `LAKEHOUSE_HOME` | base directory of the original workspace, `envs/`, `control/` and `logs/`; also moves its warehouse and dbt project. Use it for tests. | `backend/data` |
| `LAKEHOUSE_CONTROL_DIR` | control-plane state shared by all environments | `<home>/control` |
| `LAKEHOUSE_AUTH` | `enabled` or `disabled` (`app/auth/config.py`) | `disabled` |
| `LAKEHOUSE_ORIGINS` | comma separated browser origins allowed to call the API with cookies | `http://localhost:3000` |
| `LAKEHOUSE_PUBLIC_URL` | frontend URL used in redirects, alert, job and notification links | first origin |
| `LAKEHOUSE_API_PUBLIC_URL` | API URL used for the OIDC redirect URI and webhook URLs when the request address is not the public one | the request's own |
| `LAKEHOUSE_COOKIE_SECURE` | `1` forces the Secure flag on the session cookie behind a TLS proxy | https only |
| `LAKEHOUSE_SAML_ALLOW_PRIVATE_HOSTS` | `1` lets the SAML metadata fetch use http and reach private, loopback and internal addresses (an IdP inside the network, tests). Off by default so the fetch cannot be aimed at internal services | off |
| `LAKEHOUSE_FETCH_ALLOW_HOSTS` | comma or space separated host names (`*.corp.example`), IP addresses and CIDR ranges the server may connect to even though they are loopback or private: MCP servers, notification destinations, Delta Sharing providers, REST, database and S3-compatible ingestion sources, and the remotes of Git folders (`app/netsafe.py`). Link-local and cloud metadata addresses are never allowed. | empty: only public addresses |
| `LAKEHOUSE_GIT_MAX_CLONE_MB` | most a Git folder clone may write (objects and working tree, megabytes; also capped at 200,000 files and 180 seconds). A clone that passes it is stopped and removed | `1024` |
| `LAKEHOUSE_INGEST_MAX_PARALLEL` | the most chunks of a database pipeline an owner may set to be read at once (`models.parallel_limit`); never above the hard maximum of 32 | `16` |
| `LAKEHOUSE_WAREHOUSE_LOCK_TIMEOUT` | seconds a statement waits for the DuckDB warehouse lock | `120` |
| `LAKEHOUSE_WAREHOUSE_LINGER_SECONDS` | seconds the DuckDB warehouse stays open after its last statement, so the next one does not re-register the SQL functions (about 40 ms of CPU each time); `0` closes it at once. A dbt run closes it immediately (`app/engines/duckdb_engine.py`) | `20` |
| `LAKEHOUSE_DUCKDB_MEMORY_LIMIT`, `LAKEHOUSE_DUCKDB_THREADS`, `LAKEHOUSE_DUCKDB_TEMP_DIR` | memory ceiling (`8GB`, `60%`), thread count and spill directory of the DuckDB instance of each environment's API process (`duckdb_config` in `app/engines/duckdb_engine.py`); unset means DuckDB's own defaults (80% of the machine's memory, every core). Sizing: `docs/scale.md` | unset |
| `LAKEHOUSE_WORKERS` | API processes per environment: one primary plus `N-1` front processes that serve the reads and small writes of `app/env/routing.py` (docs/scale.md "More than one process"). Read by the control plane. `1` changes nothing. Each process takes about 1 GB of memory | `1` |
| `LAKEHOUSE_API_THREADS` | threads for light blocking work in each API process (a small pool is faster: 25 requests a second with 4 threads, 8 with 40, same workload; `app/concurrency.py`) | `2` |
| `LAKEHOUSE_API_ENGINE_SLOTS` / `LAKEHOUSE_API_LONG_SLOTS` / `LAKEHOUSE_API_FAST_SECONDS` | requests that run SQL or read a table at once in one process, for their first `FAST_SECONDS`, and how many may run longer than that | `2` / half the cores, at least `4` / `1` |
| `LAKEHOUSE_API_IO_SLOTS` | requests that wait on a model or a remote service at once in one process | `16` |
| `LAKEHOUSE_MAX_INFLIGHT` | requests the control plane forwards to one environment at once; `0` turns the gate off (`app/admission.py`) | cores times 8, between 64 and 256 |
| `LAKEHOUSE_QUEUE_MAX` / `LAKEHOUSE_QUEUE_WAIT_SECONDS` | requests that may wait for a place (more are answered 503 with `Retry-After`), and how long one waits | `max(256, 8 x MAX_INFLIGHT)` / `10` |
| `LAKEHOUSE_MAX_INFLIGHT_PER_USER` | requests of one person in flight or waiting; the next is answered 429 with `Retry-After` | `32` |
| `LAKEHOUSE_MAX_STREAMS` | open notification streams the control plane holds (they have a connection pool of their own) | `20000` |
| `LAKEHOUSE_SIGNIN_SLOTS` / `LAKEHOUSE_SIGNIN_MEMORY_MB` / `LAKEHOUSE_SIGNIN_WAIT_SECONDS` | password hashes that run at once (default: the cores, at most memory budget / 32 MiB), the memory budget for them, and how long a sign-in waits before it is answered 503 with `Retry-After` (`app/auth/hashgate.py`) | cores / `512` / `20` |
| `LAKEHOUSE_EXPORT_MAX_ROWS` | most rows one query download may hold (the default and the ceiling of `max_rows`, `app/routers/export.py`) | `1000000` |
| `LAKEHOUSE_KERNEL_CELL_TIMEOUT`, `LAKEHOUSE_KERNEL_CELL_CPU`, `LAKEHOUSE_KERNEL_CPU_LIFETIME`, `LAKEHOUSE_KERNEL_MEMORY_MB` | notebook kernel limits (`app/kernel/README.md`) | see README |
| `LAKEHOUSE_KERNEL_MAX_PER_USER`, `LAKEHOUSE_KERNEL_MAX_TOTAL` | live notebook kernels one user may hold, and all kernels (notebooks and job runs) in an environment | `5`, `64` |
| `LAKEHOUSE_APPS_MAX_RUNNING` | running hosted-app processes per environment | `20` |
| `LAKEHOUSE_SQL_TIMEOUT_SECONDS` | wall-clock limit of one DuckDB statement (it holds the single warehouse lock); `0` disables. A managed PostgreSQL engine gets `statement_timeout` from its own setting (default 10 minutes for new configurations) | `1800` |
| `LAKEHOUSE_MAX_BODY_MB`, `LAKEHOUSE_MAX_UPLOAD_MB` | request body ceilings, enforced while the body streams in: JSON, form and text bodies, and every other body type (uploads, proxied app uploads) (`app/limits.py`) | `32`, `4096` |
| `LAKEHOUSE_MAX_INSTALL_MB`, `LAKEHOUSE_MAX_INSTALL_ROWS` | most data-file megabytes and rows one Marketplace install of a shared table may copy; checked against the provider's listing before the download and against what arrives while it streams, 413 over either (`app/limits.py`, `app/marketplace_stage.py`) | `2048`, `50000000` |
| `LAKEHOUSE_ALLOW_UNSANDBOXED_SKILLS` | `1` lets agent skills run Python without an operating system sandbox when none exists on the host (macOS `sandbox-exec` and Linux `bwrap` are used when present); otherwise skills refuse to run | off |
| `LAKEHOUSE_SERVERLESS_IMAGES` | cache directory of serverless worker images | `~/.cache/lakehouse-studio/serverless-images` |
| `LAKEHOUSE_SKY_BIN` | SkyPilot binary | `sky` on `PATH`, else `~/.local/bin/sky` |
| `LAKEHOUSE_AWS_ENDPOINT_URL` | AWS-compatible endpoint for key-based AWS connections | unset |
| `LAKEHOUSE_PG_PASSWORD` | password of a managed remote Postgres in generated dbt profiles | unset |
| `LAKEHOUSE_PG_PUBLIC_BIND` | IP address of a network interface (for example `0.0.0.0`) that a Managed PostgreSQL PgBouncer endpoint may listen on once an administrator exposes it with TLS and an allow-list (`app/lakebase/pooler.py`, `docs/managed-postgresql.md`). Unset keeps every endpoint on 127.0.0.1 | unset: off |
| `LAKEHOUSE_VAPID_SUBJECT` | web push contact (`mailto:` or https URL) | `mailto:admin@lakehouse.local` |
| `LAKEHOUSE_DOCS_DIR` | directory of the markdown files the Help center serves (`app/helpdocs.py`) | `docs/` at the repository root |
| `LAKEHOUSE_LOG_FORMAT` | `json` writes one JSON object per log line with `request_id` and `trace_id` (`app/ops/tracing.py`) | text |
| `LAKEHOUSE_RELEASE` | release name stored with every Diagnostics error (`app/diagnostics/failures.py`) | version of `pyproject.toml` |
| `LAKEHOUSE_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_ENDPOINT` | OTLP/HTTP collector for traces, for example `http://localhost:4318`; the Operations page can override it per environment (`app/ops/README.md`) | unset: no export |

Variables the launcher sets for each environment instance (do not set them by hand): `LAKEHOUSE_ENV`, `LAKEHOUSE_DATA_ROOT`, `LAKEHOUSE_DUCKDB_FILE`, `LAKEHOUSE_DBT_DIR`, `LAKEHOUSE_PORT_OFFSET`, `LAKEHOUSE_AUTH_DIR`, `LAKEHOUSE_IDENTITY_DB`, `LAKEHOUSE_API_URL` (the instance's own address through the proxy, also given to kernels, apps and job workers), `LAKEHOUSE_PROXY_PID`, `LAKEHOUSE_PARENT_PID`. Hosted apps additionally receive `LAKEHOUSE_APP_ID`, `LAKEHOUSE_APP_NAME`, `LAKEHOUSE_APP_PORT`, `LAKEHOUSE_BASE_PATH` and `LAKEHOUSE_RESOURCE_*`; workers receive `LAKEHOUSE_WORKER_DB`, `LAKEHOUSE_JOB_PARAMETERS`; the AI gateway process receives `LAKEHOUSE_AI_DB`.

## Smoke test and policy gate

`scripts/smoke.py` (standard library only) checks a running stack and exits non-zero on any failure. It enforces the NO DEAD CODE, NO BAD ROUTES policy, so it is meant for CI as well:

```bash
cd backend
python scripts/smoke.py                                        # API :8000, web :3000, default environment
python scripts/smoke.py --api http://localhost:8000 --web http://localhost:3000 --env qa
python scripts/smoke.py --only api-wiring,page-wiring         # static checks, no web server needed
python scripts/smoke.py --list
```

| Check | Fails when |
| --- | --- |
| `health` | `/api/health` does not answer ok |
| `contract` | a curated endpoint does not return 200 with its documented JSON shape (`CONTRACT` in the script) |
| `get-sweep` | a GET route that needs no parameters answers 5xx (every such route of the OpenAPI document is called, except streams: a path ending in `/stream`, `/events`, `/live`, `/download` or `/export`, or an operation that declares `text/event-stream`, never ends on its own) |
| `api-wiring` | the frontend calls a route that does not exist or not with that method, or a backend route is never called by the frontend and is not in `ALLOWED_UNCALLED` (with its reason) |
| `page-wiring` | a link, redirect or `nav.ts` entry points at a page that does not exist, or a page is linked from nowhere and not in `ALLOWED_UNLINKED` |
| `help` | a document named in the Help display order (`app/helpdocs.py` `GROUPS`) is missing, a document lacks one `# Title` line or repeats a heading anchor, search does not find a known title, a slug can leave the docs directory, a link in a document or a `<LearnMore doc anchor>` in the frontend points at a missing document, heading or page |
| `shortcuts` | a shortcut listed in `components/help/shortcuts.ts` cites a file that does not contain the cited code |
| `pages` | a Next.js page does not answer 200 (dynamic pages use ids read from the API, see `PAGE_PARAMS`) |
| `secrets` | (write check, run by name) the secrets manager does not resolve a reference at run time, shows a value, or skips its audit rows and limits |

The wiring checks read the source of `frontend/src` next to the script and the OpenAPI document of the API, so run them from a full checkout. Each one is a static approximation (string literals, `const` path prefixes, named wrapper helpers): when a new helper builds paths the check cannot follow, add it to `WRAPPERS` rather than adding the route to the allow-list. Nothing is created or modified: every request is a GET, except the `secrets` check, which is not in the default run (`--only secrets`): it creates a secret and a job, proves that a job run resolves the reference and that the value never shows in the run, its log, the API or the audit rows, exercises rollback, the audited and rate limited reveal and (with `SMOKE_VIEWER_TOKEN`) a Viewer's refused write, then deletes both. With sign-in on, give it an administrator's API token in `SMOKE_TOKEN`. See `docs/secrets.md`.

## Retries

`app/retry.py` is the one retry policy of the platform: attempts, initial delay, backoff multiplier, maximum delay, jitter, and what is worth retrying (`retry_on` is `transient` or `all`). It decides (`decide`), waits (`wait`, which ends at once when the caller's cancel event is set) and describes attempts (`attempt_record`, `finish_attempt`). Callers keep their own attempt loops. Job tasks use it in `routers/jobs.py::_execute_task` (the task's `retries` count plus `retry` options, or the job's `default_retry`, frozen into the task run at launch; attempts are stored in `task_runs.attempts`). Ingestion pipelines use it in `ingest/runner.py::_attempts` (`pipelines.retry`, `pipelines.notify_on_retry`, `runs.attempts`); every attempt restores dlt's incremental state first, and `sink.load` loads DuckDB targets in one transaction. A load that may have changed a Spark target in more than one statement is a `PartialLoad` and is never retried. Database pipelines are the exception (`ingest/database.py`, docs/ingestion.md "Database pipelines"): their tables are tasks in `stores/ingest.py` (`ingest_tasks`, `ingest_chunks`, `ingest_state`), each chunk is committed with `sink.commit` (one transaction on DuckDB and PostgreSQL, with a marker in `_ingest_commits`), an attempt resumes the pass instead of undoing it, and `scripts/check_ingest_resume.py` and `scripts/check_ingest_database_scale.py` check it. Data quality suites, Delta maintenance and SQL alerts run on shared single-threaded or small-pool schedulers where a backoff would hold up other work; they are not covered. `python scripts/check_retry.py` checks the policy, the job migration and default, and exactly-once ingestion across a failed first attempt against a throwaway workspace.

## Paging lists (`app/pagination.py`, `app/pagination_routes.py`, `docs/rest-conventions.md`)

Every collection GET pages with `page_size`, `page_token` and `next_page_token` (the Databricks convention); the public contract is `docs/rest-conventions.md`. The contract of the helper:

* **Tokens** are opaque, URL-safe and signed (HMAC-SHA256 with a key derived from `auth.config.secret()`). A token expires (one hour, `LAKEHOUSE_PAGE_TOKEN_TTL_SECONDS`) and the signature covers the principal id, the route template and a hash of the path and every query parameter except `page_size` and `page_token`: an edited, expired, foreign (another person, route or filter) or hostile token is a 400, never another list. `page_size` is a positive whole number (400 otherwise), clamped to the route's maximum, never above `CEILING` (1000).
* **Marking a route.** `@router.get("", **paged("items"))` for `{"items": [...]}`, `paged(None)` for a bare array (the next token travels in `X-Next-Page-Token`, the shape never changes), `bounded("why")` for a collection that cannot grow (a fixed catalogue, a cap enforced in code; the reason lands in OpenAPI as `x-bounded`). `PageMiddleware` (innermost ASGI layer, so it knows the person) answers the paging parameters; four modes: `slice` (the handler returns its whole filtered list, the middleware cuts the page and the token carries the offset plus the identity of the last item), `offset` (the handler already takes `limit` and `offset`), `cursor` (the handler already takes `cursor` and answers `next_cursor`), `native` (the handler pages itself).
* **Native paging** for lists that grow while someone reads them (history, audit, notifications, runs, activity, deliveries): `pg.from_request(request, default=, maximum=, exclusive=("offset",))`, then `pg.sql_after([cols], pager)` / `pg.keyset_finish(pager, rows, key_of)` for a keyset over a stable order that ends in a unique column (`order by started_at desc, id desc`, `limit pager.size + 1`), `pg.offset_of` / `pg.offset_finish` for a store that can only skip rows, or `pg.keyset_slice` / `pg.slice_list` for an in-memory list. Filtering (visibility, ownership, masking) happens before the page is cut, so a page is never short because rows were hidden and no total counts them.
* **Compatibility.** `limit`, `offset` and `cursor` keep their meaning; a caller that sends no paging parameter gets the route's old answer (a `slice` list is cut at its default of 1000 and says so with a token). `offset` or `cursor` beside `page_size` or `page_token` is a 400. Jobs 2.1, Clusters 2.1, SCIM, the MLflow mirror, Unity Catalog and Delta Sharing keep their own documented paging.
* **Checks.** `scripts/pagination_inventory.py` lists every collection route (from the OpenAPI document) with how it paged before and how it pages now; `scripts/check_pagination.py` seeds a stack with more than 25 items per kind, follows every paged route to its end with a tiny `page_size` (no duplicate, no gap, stable order, no token on the last page), tampers with tokens, replays them as another person, on another route and another filter, and fails for any collection route that is neither paged nor bounded.

## Setup companion (`app/onboarding/`, `routers/onboarding.py`, `docs/onboarding-contract.md`, `docs/getting-started.md`)

The guided first-login tour and setup walk-through. It is a server-side registry rendered generically by the web app (`/get-started`, the coachmark overlay and the dock), so a new step needs no web change.

* **Steps** (`steps/<phase>.py`, `STEPS` tuples of `model.Step`, collected by `registry.py`): id, phase, title, why, how, a `check()`, permissions, dependencies, goal or profile gating, docs and actions. 14 phases from `welcome` to `golive`. A check is side effect free, caller independent, quick, and returns counts and booleans only; the engine runs them in threads with a 3 second limit each and caches the outcome for about 5 seconds. "Done" is never stored: a step is green only while its check passes, and goes back when the state is undone. A check that raises or times out is "could not verify", never green. A step that needs something from outside (cloud credential, provider key, mail server, identity provider, KMS) returns `needs_input`; the companion guides and offers a real Test connection, it never fakes a tick.
* **Actions** call the existing stores and services, after `Ctx.require` (the single RBAC resolver, `rbac.has_any`) re-checked the permission of the feature. The router checks `action.permissions or step.permissions` first, the action checks again. Every action is idempotent (`changed` false the second time). `example` and `undo` exist only for `scripts/check_onboarding.py`.
* **Presets** (`presets_data.py` data, `items/*.py` one `PresetItem` per setting, `presets.py` the transaction): a bundle is the merge of a baseline, the industry, the sensitivity and one overlay per compliance regime (the stricter value wins). The preview is a diff of current against recommended; apply needs `onboarding.manage` and, per item, the permission of the setting; each applied item is audited (`onboarding.preset.apply`) and recorded with its previous value; undo restores an item only while it still holds what the apply set. Idempotency key replay, a lock between apply and undo, and "already matches" make a second apply change nothing. Bundles are guidance with a disclaimer, not legal advice.
* **State** (`store.py`): one SQLite file per environment (`<data root>/onboarding/onboarding.sqlite`): profile, skipped steps, preset batches, sample manifest, last self-test, sign-off, settings, and per person the tour state (completed, dismissed, hints, job title, theme).
* **Sample content** (`sample.py`): synthetic tables, a query, a dashboard, a notebook, glossary terms and a paused job, all tagged `sample`, recorded in a manifest as they are created, removed object by object, never touching anything outside the manifest.
* **Self-test** (`selftest.py`): real probes (SQL, catalog, a job run, the AI gateway, an in-app notification, a backup) with a time limit each and cleanup.
* **Access**: permission `onboarding.manage` (Owner, Admin, Security Admin). `/api/onboarding` is in `rbac.SELF_GATED_PREFIXES` (a Viewer keeps their own tour; actions are gated by the feature's permission), `NEVER` in `scopes.RULES` (browser sessions only), and only the tour, ask-admin and the self-test are in the read-only allow-list of `env/protection.py`. Ask an admin raises the `onboarding.help` notification to every holder of `onboarding.manage`, once per person and step per hour.
* **Check**: `uv run python scripts/check_onboarding.py` (in-process, throwaway home, sign-in on): registry integrity, preset data for every combination, the API contract, preset diff, apply, replay, undo and concurrency against the real settings, account policies and AI governance, the permission matrix (Owner, Admin, Security Admin, Editor, Analyst, Viewer, an onboarding-only role, anonymous, tokens), the tour, skip and resume, sample content twice, the self-test, read-only environments, hostile input, and then, in a second process with an empty workspace, every step's check, example, second call, undo. `ONBOARDING_STEPS_ONLY=operations` limits that last part to some phases while debugging.

## Clusters API (`app/routers/clusters_api.py`, `docs/clusters-api.md`)

| Path | What it is | Check |
| --- | --- | --- |
| `/api/2.1/clusters` | The Databricks Clusters API over the existing compute: engines with a lifecycle (`engine:<name>`) and serverless pools (`serverless:<id>`). It calls the same route functions as the Compute pages, refuses every field Lakehouse cannot honor with a 400 that names it, and answers errors as `{"error_code", "message"}` | `uv run python scripts/check_clusters_api.py` (in-process, throwaway home, sign-in on; the local worker is a stand-in so no network or process is needed) |

## Jobs API (`app/routers/jobs_api.py`, `docs/jobs-api.md`)

| Path | What it is | Check |
| --- | --- | --- |
| `/api/2.1/jobs` | The Databricks Jobs API (create, update, reset, delete, get, list, run-now, runs/submit, runs/get, runs/list, runs/get-output, runs/cancel, runs/cancel-all, runs/delete, runs/repair) on top of the native jobs. A request becomes a `JobIn` and goes through the same functions as `/api/jobs` (`save_job`, `update_job`, `start_run`, `repair_run`, `cancel_run`), so access levels, Run as rules, audit and the store are the same. Fields that do not map are refused with a 400 that names them; errors are `{"error_code", "message"}`; tasks without a Databricks form travel as `lakehouse_task` | `uv run python scripts/check_jobs_api.py` (in-process, throwaway home, sign-in on) |
| `For each` task, Run as, job `timeout_seconds` | `job_tasks._run_for_each` runs the nested task per input as task runs of its own (`task_runs.parent`, `iteration`, `input`); a job's `run_as` makes `_run_as_owner` execute every run as that account (`governance.as_run_as`); who may name a service principal is CAN_USE on the object kind `service-principal` | `uv run python scripts/check_jobs.py` |

## SCIM APIs (`app/scim_core.py`, `app/routers/scim.py`, `app/account/api_scim.py`, `docs/scim.md`)

| Path | What it is | Check |
| --- | --- | --- |
| `/api/2.0/preview/scim/v2` | The Databricks workspace SCIM API (Users, ServicePrincipals, Groups, Me) on the instance, including writable `entitlements` (named permission bundles held through hidden roles at workspace scope, `docs/scim.md`). A facade over the Settings pages' functions (`routers/settings.py`, `rbac_admin.change_group_members`, `rbac_admin.plan_entitlements`), so guards, approvals and audit are theirs | `uv run python scripts/check_scim.py`, `uv run python scripts/check_entitlements.py` |
| `/api/2.1/accounts/{account_id}/scim/v2`, `/api/2.0/accounts/{account_id}/scim/v2` | The Databricks account SCIM API (Users, ServicePrincipals, Groups), served by the control plane (`proxy._route` sends `rbac.ACCOUNT_API_PREFIXES` to `control_api`). The same core as the workspace API with the account console's functions behind it (`account/api_identity.py`), the account audit trail, the `account_admin` role on users, no entitlements. The account id is `stores/account.py account_id()`, shown by `GET /api/account/settings`. An account admin only; a scoped token needs `admin.read` or `admin.manage` | `uv run python scripts/check_scim_account.py` (in-process and through a real launcher on free ports, throwaway home, sign-in on) |

## Download switches and workspace-conf (`app/workspace_settings.py`, `app/routers/workspace_conf.py`, `docs/security-guide.md`)

| Path | What it is | Check |
| --- | --- | --- |
| `/api/2.0/workspace-conf` | Databricks' workspace configuration API for the two download switches only: `GET ?keys=enableExportNotebook,enableResultsDownloading` answers string values, `PATCH {"enableExportNotebook": "false"}` sets them (empty body back). They are the workspace settings `notebooks.export_enabled` and `results.download_enabled` (on by default), changed with `admin.manage` and audited with the old and the new value; any other key or a value other than `"true"` or `"false"` is a 400 `INVALID_PARAMETER_VALUE` | `uv run python scripts/check_workspace_conf.py` (in-process, throwaway home, sign-in on) |
| `workspace_settings.require_enabled` | The one check every route that exports a notebook or writes results to a file calls first (notebook export, folder archive, notebook promotion, `/api/export/query` and `/rows`, dashboard PDF, Document Intelligence CSV). Off answers 403 `{detail, code: "workspace_setting_disabled", setting}`; `capabilities` in `GET /api/settings/whoami` lets the web app hide the buttons. A new route that hands out a notebook or result as a file must call it | `uv run python scripts/check_workspace_conf.py` |
| `workspace_settings.DIRECT_ACCESS` (`gateway.direct_access_enabled`) | Workspace switch for AI Gateway virtual keys, on by default, changed with `PUT /api/settings/workspace` by `admin.manage`. Off: `litellm_hooks.user_api_key_auth` refuses every virtual key (403 `direct_access_disabled`) and `POST /api/gateway/keys` and `/keys/{id}/rotate` call `require_enabled`; master-key (app) calls are unaffected. Not in the workspace-conf API | `uv run python scripts/check_gateway_quotas.py` |
| AI quotas on virtual-key calls | `litellm_hooks.SpendLogger` runs `quotas.check_ai(who)` for the key's user before a key call (429 `quota_exceeded`, message prefixed "Quota exceeded: ") and `_record` adds the key call's tokens to the ledger; master-key calls are checked and recorded by `ai/gateway.py` only. `spend_logs.principal_id` (nullable) names the person: the key's user, or for master-key calls the `principal_id` that `ai/gateway.py` puts in the request metadata. `ai_spend_per_day` accepts a per-person limit through `ai.principal_spend` | `uv run python scripts/check_gateway_quotas.py` (in-process hooks, throwaway home) |

## MLflow tracking API (`app/ml/gateway.py`, `app/routers/mlflow_gateway.py`, `app/ml/guard.py`, `app/ml/tracking_server.py`, `docs/security-guide.md`)

| Path | What it is | Check |
| --- | --- | --- |
| `/api/2.0/mlflow/**`, `/api/3.0/mlflow/**`, `/api/2.0/mlflow-artifacts/**` | The tracking URI of the real `mlflow` client (`MLFLOW_TRACKING_URI` = the workspace address, `MLFLOW_TRACKING_TOKEN` = an API token). A table of routes (`gateway.API_ROUTES`, `ARTIFACT_ROUTES`; anything else is a 403) authorizes each call per object with the REST routers' own checks (experiment and model levels, 404 for what the caller cannot read, filtered searches with exact paging, creators recorded on create), then relays it to the MLflow server. Token scopes `ml.read` (also the search POSTs, `scopes.MLFLOW_READ_POSTS`) and `ml.write`. A new MLflow endpoint after an upgrade must be added to the table or to `NOT_SERVED` in the check | `uv run python scripts/check_mlflow_auth.py` (real HTTP port, real `mlflow` client in child processes, throwaway home, sign-in on) |
| MLflow server on loopback | Refuses every request without `app.ml.SERVER_TOKEN` (random per platform process, in memory, sent by the platform's own code: `app.ml.server_headers()`, the MLflow client's header provider, `app.ml.child_env` for training and evaluation children). New direct calls to `MLFLOW_URI` must send it | `uv run python scripts/check_mlflow_auth.py` |

## SQL function `secret(scope, key)` (`app/docintel/sqlfuncs/secretgate.py`, `secretfn.py`, `docs/secrets.md`)

| Path | What it is | Check |
| --- | --- | --- |
| `secret('env', 'name')` in SQL | A DuckDB UDF with a per statement macro, the mechanism of the AI functions, plus the dbt callback `POST /api/sql/function-callback` for dbt models. The value is looked up for the person the statement acts as (CAN_USE through `secrets_manager.use`, so also the `secrets.use` token scope), audited as `secret.use`, limited to 120 lookups a minute per person, and hidden: `GovernedEngine` masks results, exports and errors with the statement's `Redactor`. String literal arguments only; a statement that writes may call it only inside `sha`, `sha1`, `sha2`, `md5` or `aes_encrypt`; engines other than DuckDB refuse it. No new route, no new scope | `uv run python scripts/check_sql_secret.py` (a real launcher on free ports with sign-in on, a real dbt run, a throwaway home; also asserts the value is in no file of the installation) |

## System tables and the SQL file guard (`app/governance/system_tables.py`, `app/governance/fileguard.py`, `app/engines/relations.py`, `docs/security-guide.md`)

| Path | What it is | Check |
| --- | --- | --- |
| `system.access.audit` in SQL | The audit log as a table with Databricks' columns, for `audit.read` holders on the duckdb engine; read-only; snapshot per statement as an Arrow relation bound while the statement runs. No new route, no new scope | `uv run python scripts/check_system_tables.py` |
| `system.access.table_lineage`, `system.access.column_lineage` in SQL | Lineage events captured when a governed statement writes a table (`governance/lineage_capture.py`, stored in `lineage.sqlite` by `stores/lineage_events.py`, 365 days, purged by `ops/lineage_retention.py`), as read-only relations with Databricks' columns (`governance/lineage_tables.py`); `catalog.read` reads them, administrators see every row, others the rows of tables they may see (the other end masked). No new route, no new scope | `uv run python scripts/check_lineage_tables.py` |
| `system.lakeflow.jobs`, `system.lakeflow.job_tasks` in SQL | The versions of every job and task (SCD2: a changed job or task is a new row, a deletion a row with `delete_time`, a save that changes nothing no row), written by `stores/jobs.py` in the transaction of create, update, owner, Run as and delete (`job_versions`, `job_task_versions` in `jobs.sqlite`, 365 days, purged with the run purge), as read-only relations with Databricks' columns (`governance/job_tables.py`); `catalog.read` reads them, rows by CAN_VIEW (`jobs`) and CAN_MANAGE (`job_tasks`) on the job. An unchanged save is a no-op (`stores.jobs.same_settings`). No new route, no new scope | `uv run python scripts/check_job_system_tables.py` |
| File guard | `fileguard.check` refuses any statement of anyone that reaches the state directory (settings, identity, warehouse, other environments); called by `engine_hook.plan_statement`, which Delta readers share | `uv run python scripts/check_system_tables.py` |
