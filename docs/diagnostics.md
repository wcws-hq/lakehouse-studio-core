# Diagnostics

Diagnostics records what people do in Lakehouse Studio and every error that happens, so a bug report can be traced back to the exact request, page and release, and fixed. It is built in: no external service is needed. You find it under **Operations > Diagnostics** (`/ops/diagnostics`).

## What is recorded

| Where | What | Kept |
| --- | --- | --- |
| **Every API request** | time, who (user id and name), method, route template (`/api/jobs/{job_id}`, never the real URL), status, duration, response size, trace id and request id, a keyed hash of the client address, environment, API token id when a token was used, and whether a permission or token scope refused the call | 30 days (setting) |
| **Page views** | the page template (`/jobs/:id`) and the browser session, when the browser reports them | 30 days |
| **Errors in the browser** | uncaught errors and rejected promises, React error boundaries, failed and slow API calls, network failures and timeouts, content security policy violations, long tasks, WebGL failures, and (optionally) `console.error` and `console.warn` | 90 days |
| **Errors on the server** | any unhandled exception in an API process or the control-plane proxy, handled 5xx answers, bursts of 422 answers on one route | 90 days |
| **Background failures** | job task and run failures, ingestion runs, notebook kernel crashes, serverless worker failures, Document Intelligence batches and documents, managed services (MLflow, LiteLLM, Feast, model serving, hosted apps, PostgreSQL, PgBouncer, PostgREST, Unity Catalog, Spark, chDB) that crash or restart, scheduler thread exceptions, SSE stream errors | 90 days |
| **Breadcrumbs** | the last 50 steps before a browser error: page changes, clicks on labeled controls (accessible name and role only), API calls (method, route template, status, duration, trace id), toasts, dialogs, switches | with the error |
| **User reports** | what a person typed into "Report a problem", plus their breadcrumbs and the trace id | 180 days |
| **Full activity trail** | clicks by label, continuously, only for people an administrator chose, for 1 to 30 days | 14 days |

An error is stored with its type, a scrubbed message, the stack (file, function and line of each frame; **local variable values are never read**), the route template, release, environment, user, role, trace and request ids.

### What is never recorded

Passwords, what is typed into any field, cookies, `Authorization` headers, request and response bodies, query strings (only a short list of harmless keys such as `tab` and `page` is kept), URL fragments, the clipboard, SQL text (query history has it), AI prompts and answers, document text, query results. Messages are scrubbed on the browser and again on the server: e-mail addresses, JWTs, API tokens, long hex and opaque strings, card numbers, `password=` style pairs and URL user names are replaced. Exceptions raised by AI, document or database code keep only their type and a generic message. After a test run the raw SQLite file is searched for these strings (`backend/scripts/check_diagnostics.py`).

Client addresses are stored as a keyed hash (HMAC with a key that never leaves the diagnostics database). An administrator can switch on storing the raw address (Settings > Activity).

The sign-in page, the About dialog and Settings > Privacy all say: *Activity and errors are logged to help support and security. No passwords or data contents are recorded.* The public page `/logging-notice` explains it in full.

## Reference IDs and "Report a problem"

Every API response carries `X-Trace-Id` and `X-Request-Id`. When a request fails, the toast and the error page show a short **Reference ID** (the first 8 characters of the trace id) with a copy button. **Report a problem** (user menu and error pages) sends an optional message together with the last 50 breadcrumbs and the trace id; no screenshots. Paste a reference ID into **Diagnostics > Trace** to see everything correlated with it.

## The Diagnostics pages

* **Overview**: requests, 5xx rate, new and regressed issues, affected people, errors over time by origin, top issues, slowest routes (95th percentile from per-route histograms), and the health of the recorder (writer running, queue depth, drops, database size against the cap).
* **Issues**: errors grouped by fingerprint. Filter by status, type (client, server, background), environment, release, person, route and time; search; sort by last seen, count or people; bulk resolve, ignore or reopen. An issue shows its stack (application frames highlighted), the occurrences (the first and the last 25), affected people, breadcrumbs of the chosen occurrence, request context, related audit rows, comments and history. **Copy for the fixer** puts a compact Markdown report (fingerprint, stack, route, release, people affected, breadcrumbs, trace ids) on the clipboard, ready to paste to a developer or an AI assistant.
* **Activity**: the request log with filters; a row opens the trace.
* **Users**: pick a person to see their requests, page views, errors, audit actions and reports in order, grouped by session. Every read is written to the audit log (`diagnostics.user.read`).
* **Trace**: an `X-Trace-Id` or `X-Request-Id` returns the request rows, error occurrences, audit rows, the related background run and the matching lines of the instance log file (bounded and scrubbed).
* **Live**: a tail of incoming errors (server-sent events) with pause.
* **Reports**: what people sent with "Report a problem".
* **Settings**: capture levels, noise rules, per-person full activity trail, privacy, retention, forwarder, alerts.

## How errors are grouped

The fingerprint of a **server** error is the exception type, the innermost application frames (file and function, no line numbers, so a code edit does not split an issue) and the route template. A **client** error uses the message with numbers, ids and quoted values replaced plus the top frames (bundle hashes removed). API failures group by method, route template and status. Background failures group by exception type, frames and source.

Statuses: `new` (not yet a day old and untouched), `ongoing`, `resolved`, `ignored`, `regressed`. An issue marked **resolved** that happens again after the resolution, on the same or a newer release, becomes **regressed** and alerts; an event from an older release (a stale browser tab) does not reopen it. Ignored issues stay ignored. Releases are ordered by when each was first seen. Set `LAKEHOUSE_RELEASE` (for example a git tag) so releases are named; otherwise the version in `backend/pyproject.toml` is used.

## Permissions

| Permission | Allows | Roles |
| --- | --- | --- |
| `diagnostics.read` | issues, activity, traces, overview, settings (read), reports | Admin, Owner, Security Admin, Auditor |
| `diagnostics.users.read` | people lists and per-person timelines; person names in the activity log | the same |
| `diagnostics.manage` | change settings, resolve, assign, comment, delete, purge, switch the full activity trail on, erase a person's data, alerts and forwarding | Admin, Owner |

Everyone who is signed in may send their own browser events and reports, read their own export and (if allowed) opt out; the person always comes from the session, never from the request body. Signed-out pages (sign-in) may send a few error types under a tight per-address limit. API tokens: reads need the `admin.read` scope and changes `admin.manage`; the browser-only calls are never open to a scoped token. A read-only environment still accepts diagnostics events.

## Alerts

New issue, regression, error-rate spike, a background task failing several times in a row, and a managed service crash. They go through notifications to everyone holding `diagnostics.manage` plus extra recipients named in the settings: the bell, toasts, e-mail (workspace mail server), personal Apprise destinations and subscribed outbound webhooks (`diagnostics.issue.new`, `diagnostics.issue.regressed`, `diagnostics.error_spike`, `diagnostics.background_streak`, `diagnostics.sidecar_crash`, `diagnostics.digest`). The same alert for the same issue is sent at most once per cooldown (60 minutes by default). With a digest interval, alerts are collected and sent as one message.

## Privacy, export and erasure

* A workspace can let people **opt out** of browser telemetry (Settings > Privacy). Server-side request metadata is part of security logging and is not affected.
* **Export**: a person downloads their own data from Settings > Privacy; a user reader can export anyone's (audited).
* **Erase**: `DELETE /api/diagnostics/users/{id}` removes a person's activity, full-trail rows, reports and preferences, and strips their name, role, session and breadcrumbs from stored occurrences (the failure stays). Erasing a person's AI content under **AI governance > Erase person** (the key-destroying crypto-erase) erases their diagnostics as well. Diagnostics holds no AI content and uses no AI key; the audit log is a tamper-evident chain and is never edited.

## Retention and storage

Each class has its own age (activity 30 days, errors 90, full trail 14, reports 180) and the store has a size cap (512 MB by default): above it the oldest activity is evicted first, then the full trail, then old occurrences. The hourly job audits as `diagnostics.purge` (by `system`) when it deleted something; **Run purge now** audits as the person. Writes are queued in memory (bounded: the oldest entries are dropped and counted, see "Dropped since start") and written in batches, so a request pays a few microseconds. Noise rules skip or sample routes (health checks, the notification stream, polling).

## Forwarding to Sentry or GlitchTip

Off by default. Settings > Forwarder takes a project DSN (`https://publickey@host/projectid`), stored sealed and never shown again. Events (already scrubbed, user id only) are sent through the safe fetch layer, so a private address needs `LAKEHOUSE_FETCH_ALLOW_HOSTS`.

## Workspaces

Diagnostics is stored per environment, in `<data root>/diagnostics/diagnostics.sqlite`. The control-plane proxy (sign-in, environments, account console) records what it answers itself, its refusals and its own exceptions in the store of the environment the caller was working in. There is no query across workspaces: an account admin who holds the permissions opens Diagnostics in each workspace. The proxy uses default settings (it does not read the per-environment settings).

## Command line and SDK

```
lakehouse diagnostics issues --status new --type server --since 2026-10-01
lakehouse diagnostics issue 12 --fixer      # the Markdown report
lakehouse diagnostics trace 0a0cc8ea247e966af76e370a650a7324
lakehouse diagnostics user analyst@example.com --types error,request
lakehouse diagnostics resolve 12 --fix-ref "PR 123"
```

See [Command line and SDK](/help/sdk-cli). Recording from code: `from app import diagnostics; diagnostics.capture("background", exc, source="job.task", group="job:12", context={"job_id": 12, "run_id": 98})` (ids only, never content) and `diagnostics.succeeded(source, group)` to end a failure streak.
