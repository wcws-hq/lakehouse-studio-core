# Operations

Everything an operator needs to run the workspace: rate limits, metrics, tracing, the `/ops` health page, a tamper-evident audit trail with export,
outbound webhooks, quotas and backups. State lives in `<data root>/ops/ops.sqlite` (`app/stores/ops.py`, one file per environment) and, for
backups, in `<control dir>/backups/<environment>/`.

Permissions: `metrics.read` (new, in the Admin role) reads health, metrics and the operations page; every change needs `admin.manage`. Viewers keep read-only access.

## Rate limiting


`app/ops/limits.py`, built on slowapi (storage, moving-window strategy) and `limits`. A pure ASGI middleware counts each request in one route class, per
principal (people, service principals and API token owners by id; callers without one, such as sign-in attempts, per client address):

| Class | What | Default per minute |
| --- | --- | --- |
| `auth` | every state-changing call under `/api/auth/`, the sign-in, recovery and SSO starts, and both calls of the public request-access form (`/api/access-requests`) | 20 |
| `heavy` | POSTs to `/api/export/`, Playground, Vyx, agents, evaluations, gateway tests | 30 |
| `write` | every other POST, PUT, PATCH and DELETE | 300 |
| `read` | GET and HEAD | 1500 |

A refused request gets `429`, `Retry-After`, `X-RateLimit-Limit`, `X-RateLimit-Class` and `{detail, code: "rate_limited", class, limit_per_minute, retry_after}`.
Never counted: anything outside `/api/`, `/api/health`, the notification SSE stream, the hosted-app proxy, `/api/webhooks/git/` and `/api/sharing/delta/` (they have their
own protection), WebSockets, and requests that carry a signed proxy claim made for a service (hosted-app SQL hook) or by the control plane itself.
A principal refused five times in a minute gets a `ratelimit.exceeded` audit row (at most one per five minutes per principal and class), and every refusal counts in the
`lakehouse_rate_limited_total` metric.

Scope and storage: counters live in memory and are per process. Each environment instance counts `read`, `write` and `heavy` for itself (a limit of 300 writes per minute
is per environment, not per installation); the control-plane proxy counts `auth` for the whole installation because it serves `/api/auth/*`. A restart resets the counters.
`enabled`, `read`, `write` and `heavy` are the environment's `kv` key `rate_limits`; the sign-in limit is one value in the control directory (`<control dir>/ops/ops.sqlite`, key
`rate_limit_auth`) that only an account admin may change. Edit them on Settings > Quotas (`GET/PUT /api/ops/limits`); changes apply within five seconds in every process.
The request-access form has three more buckets of its own that are always on, whatever Settings > Quotas says (`ops.limits.hit`): 10 submissions per address per 10 minutes, 3 per email per hour and 6 per form token.

## Metrics


`GET /api/metrics` (permission `metrics.read`; use an API token of a service principal that holds it) returns Prometheus text for one environment instance.
`GET /api/metrics?environment=all` goes to the control-plane proxy, which asks every running instance as the caller (environments where the caller lacks the permission
are left out) and merges the answers with an `environment` label plus `lakehouse_environment_up{environment,status}`.

Sources: `prometheus-fastapi-instrumentator` (`http_requests_total`, `http_request_duration_seconds`, `lakehouse_http_requests_inprogress`, by route template) and
`app/ops/metrics.py`:

| Metric | Type | Meaning |
| --- | --- | --- |
| `lakehouse_query_duration_seconds{engine,outcome}` | histogram | governed engine statements (ok, error, denied, cancelled) |
| `lakehouse_queries_running{engine}` | gauge | statements running now |
| `lakehouse_duckdb_lock_wait_seconds`, `lakehouse_duckdb_lock_timeouts_total` | histogram, counter | wait for the DuckDB warehouse lock |
| `lakehouse_export_size_bytes{format}`, `lakehouse_export_rows{format}` | histogram | result downloads |
| `lakehouse_job_task_duration_seconds{type,outcome}`, `lakehouse_job_runs{state}` | histogram, gauge | job tasks, queued and running runs |
| `lakehouse_warehouses{state}` | gauge | SQL warehouses by state |
| `lakehouse_gateway_call_duration_seconds{kind,outcome}`, `lakehouse_gateway_tokens_total{kind,direction}` | histogram, counter | AI gateway calls the platform makes |
| `lakehouse_gateway_tokens_today`, `lakehouse_gateway_spend_usd_today`, `lakehouse_gateway_requests_today{status}` | gauge | today's gateway usage from the spend log (all callers) |
| `lakehouse_mcp_call_duration_seconds{outcome}` | histogram | MCP tool calls |
| `lakehouse_notifications_queued`, `lakehouse_webhook_deliveries{state}` | gauge | notification pool backlog, outbound webhook queue |
| `lakehouse_managed_service_up{service,state}`, `lakehouse_scheduler_alive{scheduler}` | gauge | MLflow, LiteLLM, Feast, Unity Catalog, PostgreSQL, Spark; scheduler threads |
| `lakehouse_sqlite_bytes{store}`, `lakehouse_warehouse_file_bytes`, `lakehouse_data_volume_free_bytes`, `lakehouse_data_root_bytes` | gauge | storage |
| `lakehouse_backup_age_hours`, `lakehouse_quota_used{quota}` | gauge | last successful backup, workspace usage per quota today |
| `lakehouse_rate_limited_total{route_class}`, `lakehouse_quota_refused_total{quota}` | counter | refusals |

State gauges are computed at scrape time from the same local sources as the operations page (managed services are probed by a background thread every 15 seconds, never during a scrape).
Prometheus job: `metrics_path: /api/metrics`, `authorization: {type: Bearer, credentials: lks_...}`.

## Tracing and logging


`app/ops/tracing.py`. A `TracerProvider` is always installed so every request has a trace id; the FastAPI instrumentor makes the request span and `tracing.span(...)` adds child spans
around engine statements (`engine.execute`, `engine.execute_batches`), job tasks (`job.task`), AI gateway calls (`gateway.chat|embed|chat_stream`) and MCP tool calls (`mcp.call_tool`).
Statement text is never put in a span (query history has it).

* `X-Trace-Id` and `X-Request-Id` on every response (CORS exposes both). The trace id is stored in the `trace_id` column of audit rows written during the request and the web app
  shows it in error toasts, so a user can quote it to support.
* OTLP/HTTP export is off by default and needs no collector. Switch it on with `OTEL_EXPORTER_OTLP_ENDPOINT` or `LAKEHOUSE_OTLP_ENDPOINT` (other `OTEL_EXPORTER_OTLP_*` variables such as
  `OTEL_EXPORTER_OTLP_HEADERS` are honoured by the exporter) or per environment on the Operations page (Telemetry tab, `PUT /api/ops/telemetry`: endpoint and sampling ratio). The
  setting wins over the variable and applies at once. The collector address is judged for shape only (usually a private address), so only admins may set it.
* `LAKEHOUSE_LOG_FORMAT=json` writes one JSON object per log line (`ts`, `level`, `logger`, `message`, `env`, `request_id`, `trace_id`, `exception`) for uvicorn and application loggers.

## Diagnostics

Errors, the request log, traces and per-user timelines live in `app/diagnostics/` (own store `<data root>/diagnostics/diagnostics.sqlite`, API `/api/diagnostics`, UI `/ops/diagnostics`; see `docs/diagnostics.md`). It reuses `X-Trace-Id` and `X-Request-Id` from this module: the trace id on an error is the one the browser saw, the audit row carries, and the instance log mentions. Alerts go through `notify.emit` (`diagnostics.*` events), retention runs on the `ops-diagnostics` thread, and the recorder thread `diagnostics-writer` is listed with the schedulers on the Operations page.

## Operations page


`/ops` (nav: Platform > Operations; permission `metrics.read`) polls `GET /api/ops/overview` every five seconds: instances per environment (control plane), managed services, schedulers, queues,
warehouses, requests per second, error rate, p50 and p95 latency and DuckDB lock wait for the last hour (10 second buckets kept in memory, so a restart empties the charts), disk and SQLite
sizes, recent errors (HTTP 5xx, failed statements, failed job runs), the ten slowest statements of the last day, gateway usage, backup health, audit chain status and quota use.
Slow statements show statement text, so grant `metrics.read` only to people who may read everyone's statements.

Health rules (`GET/PUT /api/ops/health-rules`) are the alert hook: a rule is a metric (`error_rate`, `p95_ms`, `queue_depth`, `lock_wait_p95_ms`, `disk_free_percent`, `sidecars_down`, `schedulers_dead`,
`backup_age_hours`, `lakebase_backup_age_hours`, `lakebase_backups_failing` (Managed PostgreSQL instances whose backups or WAL archiving fail or are overdue, from `app/lakebase/backrest.py::health`, also shown on the Operations page), `webhook_dead_letters`, `audit_chain_broken`), an operator, a threshold and how long it must hold. The sampler thread evaluates enabled rules every ten seconds; on firing, while it keeps
firing (every `repeat_minutes`) and on resolving it calls `app.notify.emit("platform.health", ...)`, so it reaches the rule's owner (default: the workspace owner) through their notification channels and any
outbound webhook subscribed to `platform.health`. The rules ship disabled as templates until an admin saves them; at most 100 rules can be saved. The sampler also refreshes the cached data-root size (every five minutes).

## Audit trail


* **Integrity.** Each audit row stores `prev_hash` and `row_hash` = SHA-256 over the previous row's hash and the row's fields (`stores/settings.py::audit_hash`). `verify()` (`POST /api/ops/audit/verify`,
  and automatically once a day) reports edited rows, broken links (rows removed or inserted) and missing hashes. Rows from before the chain existed are `legacy` and not covered. A retention purge
  records the hash of the last deleted row in the `audit.purge` entry, which anchors the oldest remaining row. The chain is tamper-evident for edits made through SQL or by hand; someone who
  can rewrite the whole file can recompute every hash, so forward rows to storage you cannot edit and keep the `head_hash`.
* **Export.** `GET /api/settings/audit/export?format=csv|ndjson` with the filters of the audit page (`actor`, `action`, `q`) plus `outcome`, `since`, `until`, `max_rows`. It streams through the export spool and the
  `LAKEHOUSE_EXPORT_MAX_ROWS` cap (`X-Export-Truncated`). Every row carries its hashes. The export is itself audited (`audit.export`). Needs `audit.read`.
* **Forwarding.** `PUT /api/ops/audit/forward`: new rows (cursor = last forwarded id, restart-safe, batches of 200) go to a file under `<data root>/ops/audit-export/` (one file per day, mode 600,
  NDJSON or RFC 5424 syslog lines) or to an HTTPS endpoint (NDJSON or syslog lines, `X-Lakehouse-Timestamp` and `X-Lakehouse-Signature: v1=<HMAC-SHA256 of "<timestamp>.<body>">` with a secret shown once, sealed
  in the ops vault, delivered through `app.netsafe`). A sink starts at the newest row unless `from_now` is false. A failing sink keeps its cursor and retries every five seconds.
* **Retention.** `PUT /api/ops/audit/retention` sets `audit_retention_days` (30 to 3650, as Databricks' configurable system table retention; default 365, the free retention of `system.access.audit`) and the automatic daily purge switch (audited as `audit.retention.update`); the purge itself (`POST /api/settings/audit/purge`
  or automatic) removes rows older than the cutoff and is audited as `audit.purge`. Nothing newer than 30 days is ever removed, whatever the setting or the request says (`stores/settings.py::MIN_AUDIT_RETENTION_DAYS`, a request for fewer days is a 422), and only the oldest rows go, as one block, so the chain stays linked. A repeated purge removes nothing more.
* **Origin.** Every row written while a request is served carries `source_ip` and `user_agent` in its `details` (Databricks: `source_ip_address`, `user_agent`): the address the control-plane proxy resolved (`app/clientip.py` decides who may name a caller), control characters removed, at most 200 characters, never replaceable by a caller's own `details` keys. Rows written outside a request (schedulers) carry neither.
* **Error body.** `app/errorbody.py`, the outermost layer of every instance and of the control-plane proxy, adds Databricks' `error_code`, `message` and `details` (RequestInfo with the response's `X-Request-Id`, BadRequest field violations for a 422, RetryInfo for a 429) next to FastAPI's `detail` on any JSON error under 256 KB. `detail`, `code` and the status are never changed; streams, downloads, HEAD, WebSocket and the public access request form pass through untouched. Refusals under `/api/auth/` get no RequestInfo, so the answers for a person who exists and one who does not stay byte for byte identical. Answers the control-plane proxy gives itself (sign-in, a refused address) carry no request id.

## Outbound webhooks

Settings, Webhooks (`/settings/webhooks`) sends signed JSON requests to your own URLs. Code: `webhooks.py` (logic, queue, worker), `routers/webhooks_out.py`
(API, `/api/outbound-webhooks`, every route needs `admin.manage`; `/stats` also accepts `metrics.read`). Do not confuse it with `routers/webhooks.py`, the inbound Git receiver.

- **Events.** A subscription lists names or prefixes: every key of `notify/events.py::EVENTS` (`job.failed`, `backup.failed`, `quota.exceeded` ...) and audit events,
  `audit.<action>` for each audit row (`audit.token.create`, `audit.permission.denied`; subscribe with `audit.*` or `audit.token.*`). `GET /events` returns the catalogue.
  `notify.emit` queues the event for matching subscriptions next to the in-app delivery, whoever the in-app audience is; an audit listener does the same for audit rows.
  Audit rows whose action starts with `webhook.` are never delivered, so a delivery cannot cause another.
- **Request.** `POST` with the body `{"id", "event", "created_at", "environment", "data"}` (`data` is the emit payload, or `{id, ts, actor, action, target_type, target_id, target_name, outcome, trace_id}`
  for audit events) and the headers `Content-Type: application/json`, `User-Agent: LakehouseStudio-Webhooks/1`, `X-Lakehouse-Event`, `X-Lakehouse-Delivery` (stable across retries, use it to
  drop duplicates), `X-Lakehouse-Timestamp` (unix seconds, fresh on every attempt) and `X-Lakehouse-Signature: v1=<hex>`.
- **Verifying.** The signature is the hex HMAC-SHA256, keyed with the subscription's secret, of `<timestamp>.<raw body>`. Compute it over the bytes received, compare in constant time and reject
  timestamps older than a few minutes:
  ```python
  expected = "v1=" + hmac.new(secret.encode(), timestamp.encode() + b"." + raw_body, hashlib.sha256).hexdigest()
  ok = hmac.compare_digest(expected, headers["X-Lakehouse-Signature"])
  ```
  The secret (`whsec_...`) is generated by the server, shown once when the webhook is created or its secret rotated, and kept sealed with `Vault("ops")` (`data/ops/secret.key`, mode 600); the API
  returns only a hint. A rotation applies to every later attempt, queued retries included.
- **Delivery.** URLs pass `netsafe.check_url` when saved and `netsafe.fetch` sends the request to the address that passed (private and loopback hosts need `LAKEHOUSE_FETCH_ALLOW_HOSTS`).
  Timeout 10 s, redirects are not followed (a redirect is a failed attempt), the response body is kept up to 2 KB. 2xx is success; any other result is a failed attempt (a 410 is noted in the log
  but does not disable the webhook). Queue rows live in `webhook_deliveries` (`pending`, `retrying`, `succeeded`, `dead`; a test send that fails is `failed`) so a restart loses nothing; the daemon
  thread `ops-webhooks` starts with the app (`webhooks.start()`) or on the first queued event and runs up to 4 sends at once. Waits between attempts: 10 s, 30 s, 2 min, 10 min, 1 h, 6 h
  (each with 20% jitter); attempts per webhook default to 6 (1 to 10), after which the delivery is a dead letter. Disabled webhooks pause their queue.
- **Log and dead letters.** `webhook_attempts` records status code, duration, error, a response snippet and the request headers without the signature. The newest 5000 delivery rows are kept
  (pruned on write; queued rows and dead letters are never pruned). Dead letters stay until redelivered (`POST /deliveries/{id}/redeliver`, or `POST /deliveries/redeliver` for all or a
  webhook's) or discarded (`DELETE /deliveries/{id}`). `POST /subscriptions/{id}/test` sends a `webhook.test` event synchronously, with one attempt.
- **Audit.** `webhook.create`, `update`, `delete`, `rotate`, `test`, `redeliver` and `discard`; secrets never appear in audit rows.
- **Environments.** State is in the environment's own `ops/ops.sqlite`. Cloning always empties the delivery log and queue; a clone that excludes secrets also drops the subscriptions and does not copy `ops/secret.key`.
- **Health.** `webhooks.queue_stats()` returns `{pending, retrying, dead, oldest_pending_age_seconds}` for the health snapshot; `GET /stats` adds the last success per webhook.
- **Limits.** Dead letters are kept until someone discards them, so a webhook that never works grows that list; delete or fix it. Events carry what `emit` and the audit row carry, nothing is stripped.

## Quotas

Settings, Quotas (`/settings/quotas`). Code: `quotas.py` (limits, ledger, checks), `routers/quotas.py` (API), `components/ops/quotas/` (page). Every limit is empty (unlimited) until set.

| Quota | Scopes | Counted as |
| --- | --- | --- |
| `max_concurrent_queries` | workspace, person | governed statements running now (in memory) |
| `sql_seconds_per_day` | workspace, person | wall-clock seconds of governed statements, per UTC day |
| `export_rows_per_day` | workspace, person | rows written to downloads (query exports and rows posted from the grid), per UTC day |
| `ai_tokens_per_day` | workspace, person | `total_tokens` of AI gateway calls per UTC day: the app's own calls (`chat`, `embed`, `chat_stream`, recorded for the signed-in person) and calls made with a virtual key (recorded by the proxy hook for the key's user) |
| `ai_spend_per_day` | workspace, person | workspace: sum of `cost` in the AI request log for today (`stores/ai.py::daily_totals`); person: sum of `cost` of today's rows whose `principal_id` is that person (`stores/ai.py::principal_spend`). Rows written before the column existed have no person and count toward the workspace only |
| `serverless_spend_per_day` | workspace | uptime of serverless segments today times their hourly price (`stores/serverless.py::spend_by_day`, same derivation as the account usage page) |
| `storage_bytes` | workspace | size of the environment's data root (`health.data_root_bytes`) plus the warehouse file when it lives outside the root; measured in the background at most every 5 minutes |

A workspace limit applies to the sum over everyone. A person's limit is their override for that quota when there is one (`null` means unlimited for that person), otherwise the per-user default. Administrators
(`admin.manage`) are not exempt from workspace limits; only a per-user override of `null` lifts a person's own limit. Days are UTC. State: kv key `quotas` (limits), table `usage_daily(day, scope, principal_id,
metric, amount)` (workspace rows have an empty principal id; metrics `sql_seconds`, `queries`, `export_rows`, `ai_tokens`, `refused`, `storage_bytes`; incremented in place, pruned after 120 days) and
`quota_notices` (one notification per quota, person and day). A clone copies the limits and starts with an empty ledger.

Where limits are enforced (a refusal raises `QuotaExceeded`, an `EngineError`, so every caller shows its plain message; routes answer HTTP 429 `{detail, code: "quota_exceeded", quota, limit, used, scope,
resets_at}` through the handler registered in `main.py`; the SQL editor, `POST /api/sql/execute` and both export routes pass it through, other routes that catch `EngineError` answer 400 with the same text):
- Statements: `quotas.statement(engine)` is entered by `hooks.engine_call` around every governed `execute` and `execute_batches`: it checks concurrency and SQL run time, counts the statement while it runs and
  adds its seconds and one query to the ledger. Statements issued by the platform for itself go through the same path and count too; there is no exemption.
- Exports: `POST /api/export/query` refuses at the limit and stops at the rows that remain of today's quota (the response then reports truncated); `POST /api/export/rows` refuses a batch that would pass it.
- AI: `ai/gateway.py` `chat`, `embed` and `chat_stream` refuse with a `GatewayError` carrying the message while a token or spend limit is used up, and record the call's tokens afterwards. Calls made with a virtual key
  reach the LiteLLM proxy directly and are checked and recorded by its hooks (`ai/litellm_hooks.py`): `async_pre_call_hook` runs `quotas.check_ai` for the key's user (the same limits and the same message, prefixed
  "Quota exceeded: ", HTTP 429 `quota_exceeded`) and the logger adds the call's tokens to the ledger for that user after the call. The app's own calls use the master key: the hooks neither check nor record their tokens (the app
  does, so nothing is counted twice) and only read the person from the request metadata (`principal_id`, believed for the master key only) to write it into the request log. Spend needs no ledger entry: both
  scopes are summed from the request log. A call whose person is unknown (an agent runtime call, a credential-less hook) is logged without a person.
- Serverless: `serverless/service.py::check_budget` (every worker start, manual or for a run) refuses while the workspace's serverless spend is at its limit; running workers are not stopped.
- Storage, the write paths covered: SQL statements whose first write is not a DROP, TRUNCATE, DELETE, DETACH, VACUUM or CHECKPOINT (`GovernedEngine._plan` via `quotas.check_write_statement`, so space
  can still be freed with SQL), volume file uploads, Delta table upload, ingestion file upload, ingestion run start (manual and scheduled; a scheduled run that is refused is skipped) and vector index
  document upload. Other writers (notebooks and jobs that write files directly, dbt, model training, Git folders, kernels) are not checked, and the measurement lags by up to 5 minutes, so the limit can be
  passed by what is written in that time.

Each refusal adds to the `refused` metric, writes a `quota.exceeded` audit row (outcome `denied`, at most one a minute per person and quota) and emits the `quota.exceeded` notification to the person (once per
quota and day). API: `GET /api/quotas`, `PUT /api/quotas` (workspace and per-user defaults, audit `quota.update` with from and to), `PUT` and `DELETE /api/quotas/users/{principal_id}` (audit
`quota.override.update` and `quota.override.delete`), `GET /api/quotas/usage?days=30` (series, top users, storage), all `admin.manage`; `GET /api/quotas/me` for any signed-in person. `usage_summary()` returns
today's workspace totals for the health snapshot. The account console reads the ledger read-only (`export_rows`, `sql_seconds`, `ai_tokens`).

## Backups and restore

Settings, Backups (`/settings/backups`). Code: `backups.py` (create, verify, schedule, retention, health), `backup_crypto.py` (encryption), `restore.py` (control-plane restore),
`routers/backups.py` (instance API, `/api/backups`), `env/restore_api.py` (control-plane restore routes), `components/ops/backups/` (page).

- **What a backup is.** `clone.snapshot()` of the live environment into a staging directory, packed into `<control dir>/backups/<environment>/<id>.tar.gz` and described by `<id>.json` next to it.
  The folder is outside the data root, so backups are never cloned and survive deleting the environment. The manifests are the source of truth (listing scans the folder, there are no rows):
  id, `created_at`, `created_by`, `kind` (`manual`, `scheduled`, `pre-restore`), options, `size_bytes`, `sha256` of the file as stored, `encrypted`, contents (files, SQLite databases, warehouse, dbt files, left out
  paths), `status` (`running`, `ok`, `failed`), `error`, `duration_s`, DuckDB and SQLite versions and the last verification. SQLite stores go through the online backup API, the DuckDB file and WAL are copied
  under the engine's exclusive warehouse lock, the dbt project is copied, and absolute paths, ports and run state are rewritten for the staging root. The archive is streamed (tar, gzip, then encryption), written to
  `<id>.tar.gz.part` and renamed; the staging directory is always removed. One backup runs at a time per environment (a flock on `<folder>/.lock`, so it also holds across processes); a `running` manifest whose
  process died is shown as failed.
- **Options.** Always: the SQLite stores, the DuckDB warehouse, the dbt project and small configuration files. `include_delta` adds Delta tables, chDB data, vector indexes and uploads, Git repositories, volumes,
  ingestion uploads, MLflow artifacts and served models, and the downloaded Unity Catalog server and Spark ivy caches (`backups.BULK_PREFIXES`, passed to `snapshot(skip_prefixes=...)`). `include_secrets` (default off) keeps credentials: without it the snapshot's
  `exclude_secrets` rules apply (see `env/clone.py`: no key files, provider keys, tokens, connection passwords, destinations, cloud credentials). A backup that includes secrets must be encrypted; the API refuses
  the combination without a passphrase. Not in any backup: the control directory, other environments, logs, the managed PostgreSQL cluster, the Spark metastore, Unity Catalog metadata and identity.
- **Encryption (`LHBK1`).** Optional passphrase, 8 characters at least, never stored (the manifest records only `encrypted: true`). Key: scrypt (`N=2^15, r=8, p=1`, 16 byte salt) to 256 bits. Data: AES-256-GCM in
  1 MiB chunks, nonce = 8 random bytes (per file) + 4 byte chunk counter, associated data = the header plus a final-chunk flag, so truncation, reordering and edits fail. File: `LHBK1`, log2 N, r, p, salt, nonce
  prefix, chunk size bits (33 header bytes), then chunks of ciphertext plus a 16 byte tag. To open a downloaded archive outside the app (needs only the `cryptography` package; the passphrase comes from
  `LAKEHOUSE_BACKUP_PASSPHRASE` or a prompt):
  ```bash
  cd backend && python -m app.ops.backup_crypto decrypt lakehouse-qa-<id>.tar.gz.lhbk backup.tar.gz && tar tzf backup.tar.gz
  ```
  The archive holds `lakehouse-backup.json`, `root/` (the data root), `warehouse/` (the DuckDB file) and `dbt_project/`.
- **Verify.** Recomputes the SHA-256 of the stored file and compares it with the manifest (no passphrase needed). With a passphrase, or for an unencrypted backup, the archive is also read from end to end through
  decryption, gzip (CRC) and tar. A wrong passphrase, a cut or an edited file give a plain error. **Download** streams the stored file, encrypted backups stay encrypted.
- **Schedule and retention.** Kv key `backup_schedule` in `ops.sqlite`: every N hours, or daily at a UTC time, backups to keep, include Delta data, and optionally a passphrase sealed with `Vault("ops")` (the API
  returns only `passphrase_set`). Scheduled backups never include secrets and are unencrypted unless a passphrase is stored. The daemon thread `ops-backups` (`start_scheduler()`, called from the lifespan hook) checks every
  30 s; a failed run waits for the next slot. After each successful backup the oldest manual and scheduled backups beyond `retention_count` are deleted (never the newest successful one, audited as `backup.delete` by
  `system`), failed records beyond the newest 5 are removed and the newest 3 `pre-restore` backups are kept. `backup.finished` and `backup.failed` notifications are emitted.
- **Health.** `backups.health()` returns `healthy` (last successful backup newer than twice the interval, `null` without a schedule), `age_hours`, `last_ok_at`, `last_failed_at`, `last_error`, `next_run_at`, `count`,
  `total_bytes`, `schedule_enabled`. `GET /api/backups/status` adds the running backup and the retention.
- **API** (`admin.manage` or `metrics.read` reads; changes and download need `admin.manage`): `GET /api/backups`, `POST /api/backups` (`include_delta`, `include_secrets`, `passphrase`, `note`; 202 with the manifest),
  `GET /api/backups/{id}`, `POST /api/backups/{id}/verify`, `GET /api/backups/{id}/download`, `DELETE /api/backups/{id}`, `GET|PUT /api/backups/schedule`, `GET /api/backups/status`. Audit actions:
  `backup.create`, `backup.verify`, `backup.download`, `backup.delete`, `backup.schedule.update`, `backup.restore`. Creating and verifying are also allowed in a read-only environment.
- **Restore into a new environment** (`POST /api/environments/restore-from-backup`, control plane; account admin and `admin.manage` in the source environment): the archive is checksum-verified and extracted to a scratch
  folder, `clone.snapshot(..., also_roots=(recorded staging root,))` copies it into the new environment's directories with paths, ports and run state rewritten, and `provision.create` registers and starts it like any
  other environment. The new environment records `backup.restore` in its own audit when it first starts.
- **Restore in place** (`POST /api/environments/{slug}/restore-backup`; `admin.manage` in that environment and the typed environment name; refused for suspended workspaces, while a backup or another restore runs).
  Steps, each shown by the job record behind `GET /api/environments/restore-jobs/{id}`: verify the checksum; unpack and prepare the state next to the live root (`<root>.restore-new`, still running); take a safety
  backup of the current state (`pre-restore`, all data, no secrets); stop the instance; replace the state; start the instance. The replacement moves the current state into `<root>.restore-old` entry by entry and
  the new state in, keeping a journal: if any move fails all are undone and the instance is started again with its old data. Left alone: anything the backup does not carry (control directory, logs, other environments,
  PostgreSQL, Spark metastore, Unity Catalog metadata, key files and credential stores of a backup made without secrets, bulk trees of a backup without Delta data) and, for a backup made without secrets, the
  backup schedule. A backup made without secrets leaves credentials stored in the workspace databases empty after an in-place restore. If the restored instance does not start, `<root>.restore-old` is kept and the next
  restore refuses until it is removed. The instance writes `backup.restore` to its own audit when it starts, from the marker `<data root>/ops/restored.json` (`backups.on_start()`); the control audit
  records `environment.restore`.
- **Limits.** A restore needs free disk for the extracted archive and the prepared copy. Restoring into a new environment needs the DuckDB file to be named `warehouse.duckdb`. A backup made with a newer DuckDB than the
  installed one is refused. Backup folders are not shipped anywhere: copy `<control dir>/backups` to storage you trust, and keep the passphrases of encrypted backups separately.
