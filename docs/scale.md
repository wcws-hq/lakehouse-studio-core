# Scale and sizing

What Lakehouse Studio does with big tables, many people and many requests at once, as measured, what was fixed, and what to size. Read the last two sections before you plan a deployment: a single API process has a hard ceiling, and the numbers below say where it is.

## What was measured, and on what

| | |
| --- | --- |
| Machine | Apple M1 Max, 10 cores, 32 GB RAM, NVMe, macOS. A shared development laptop: a browser, a VM, other agents and the memory compressor were running, so every figure is an upper bound on latency and a lower bound on throughput |
| Stack | the real launcher (control-plane proxy plus one API process per environment), sign-in on, DuckDB 1.5.6, deltalake 1.6.6, Python 3.13. One machine only |
| Table | 14 columns: BIGINT, INTEGER, SMALLINT, two DOUBLE, four STRING (one 20 to 50 characters, one MD5), TIMESTAMP, DATE, BOOLEAN. About 70 bytes a row on disk as Delta/Parquet |
| Workspace for the people tests | 2,000 people (1,000 Editors, 500 Analysts, 500 Viewers), 100 groups of 20 to 100, 5,000 objects (1,300 notebooks, 1,200 saved queries, 1,200 dashboards, 1,300 jobs), 190,001 object access-list rows (38 on every object) and 10,005 table and schema grants: about 200,000 grants |
| Reproduce | `uv run python scripts/bench_scale.py load ...` and `data ...` (docs in the script); `uv run python scripts/check_scale_smoke.py` is the small version that belongs to the checks |

Linear or not: DuckDB work (scans, group-by, window, join) grew about linearly with rows, or better. Python-side work (anything that builds a list of rows or of objects in the API process) grows with the number of rows or objects per request, and the API process is one process, so it does not use more cores when you add them.

## Big tables

Everything below went through the app's own routes (SQL editor route, catalog, profiling, PII, export, Delta routes), as the owner, with sign-in on.

| Workload | 1M rows | 10M rows | 50M rows | Limit or finding |
| --- | --- | --- | --- | --- |
| `CREATE TABLE ... USING DELTA AS SELECT` (from `range`) | 2.8 s, +0.4 GB RSS | 13.6 s, +0.9 GB | 78 s, +1.2 GB (3.5 GB on disk) | streams Arrow batches into Delta: memory stays flat as rows grow |
| `count(*)` | 0.10 s | 0.10 s | 0.11 s | answered from the Delta log |
| group by 2 columns | 0.21 s | 0.19 s | 0.52 s | flat memory |
| group by 100,000 groups, top 10 | 0.22 s, +80 MB | 0.29 s, +373 MB | 0.79 s, +174 MB | |
| join to a 1,000-row dimension | 0.13 s | 0.16 s | 0.29 s | |
| window (`row_number` over a partition, then aggregate) | 0.16 s | 0.41 s, +86 MB | 2.6 s, **+1.8 GB** | window and sort hold the data: size the memory limit for this |
| point filter, `like` scan | 0.13 s, 0.16 s | 0.12 s, 0.24 s | 0.18 s, 0.69 s | |
| Catalog table page: table, sample 100 rows, details, quality, history | 0.05 to 0.25 s | same | same | independent of size (before the fixes below: about 0.17 s table, 0.23 s sample) |
| Catalog `/insights` (nulls, distinct, min, max of every column) | 0.9 s, +108 MB | 2.2 s, +827 MB before the fix; **4.5 s, +199 MB** after (first call, cold), 0.06 s from the cache | **11 s, +5.9 GB** before the fix; after the fix not measured | exact `count(distinct)` of every column held every value in memory. Fixed: approximate distinct counts above 2,000,000 rows and a cache per table version. The approximation is coarse: 116,297 reported for 100,000 real values and 11.2M for 10M (12 to 16% high), so the page shows distinct counts that are estimates on big tables |
| Profiling run (100,000-row sample) | 2.2 s | 3.3 s | 5.5 s | memory +30 MB; the sample, not the table, is read into Python |
| PII scan (5,000-row sample) | 12.3 s the first time (model load), +473 MB | 1.7 s | 2.3 s | bounded by the sample |
| Quality: propose rules from a profile | 1.6 s | 1.8 s | 3.4 s | |
| OPTIMIZE | 0.03 s | 0.03 s | 0.03 s | the tables were already large files (7 files for 10M, 35 for 50M), so nothing to compact |
| VACUUM (dry run, then 0 hours) | 0.03 s, 0.10 s | 0.03 s, 0.10 s | 0.02 s, 0.26 s | |
| Time travel `VERSION AS OF 0` count | | 0.11 s | 0.11 s | |
| Add column | | 0.21 s | 0.22 s | metadata only |
| Rename or drop column | | 5.6 s / 4.7 s, +1.4 GB | **20.8 s / 20.3 s, +1.8 GB** | rewrites the whole table; plan it as a maintenance operation |
| Export of 1,000,000 rows (default cap), source 10M: CSV 194 MB | 15.6 s | | | memory growth up to 0.74 GB; JSON 357 MB in 15.4 s, Parquet 53 MB in 11.6 s, **Excel 119 MB in 75 s** |
| Responsiveness during an export or CTAS | | | | a light authenticated call every 100 ms answered in p95 117 to 530 ms (max 700 ms): the event loop is not blocked, the GIL is shared |

What breaks or hangs, found by reading the code (not exercised at size here, so treat as risks, not measurements):

| Where | Behaviour | Bound |
| --- | --- | --- |
| SQL editor route | `row_limit` up to 100,000 rows, all fetched and converted cell by cell in Python | memory and a few seconds of GIL for 100,000 rows by 50 columns |
| Export | rows are spooled to disk first (pickle), then streamed: the first byte arrives after the whole query ran. Excel is 5 times slower than CSV. No cap on concurrent exports | `LAKEHOUSE_EXPORT_MAX_ROWS` (1,000,000) |
| Export of 10M rows | needs `LAKEHOUSE_EXPORT_MAX_ROWS=10000000`; **not measured** | spool disk about the CSV size |
| Ingestion upload | the type sniff reads the whole CSV (`sample_size=-1`) and counts it again, inside the upload request; one global lock serialises pipelines; disk need is 2 to 3 times the file. **1 GB CSV and Parquet uploads were not measured** | `LAKEHOUSE_MAX_UPLOAD_MB` (4096) |
| Quality suites | one global lock; a sample of up to 500,000 rows goes into pandas | `MAX_SAMPLE` 500,000 |
| Vector index of a table | reads at most 100,000 rows and silently ignores the rest. 1,000,000-row indexing **not measured** | `MAX_ROWS` 100,000 |
| Dashboards | each dataset is capped at 10,000 rows; every viewer re-runs every dataset | `ROW_LIMIT` 10,000 |
| Alerts | a non-`first` aggregation pulls up to 100,000 rows into Python; 8 evaluation workers | 600 s each |
| Marketplace install | refused over the listing's declared size or rows before download, and again while it streams | `LAKEHOUSE_MAX_INSTALL_MB` 2048, `LAKEHOUSE_MAX_INSTALL_ROWS` 50,000,000 |
| dbt | a run holds the warehouse exclusively for its whole duration; every other statement waits up to 120 s and then fails with "Warehouse busy" | `LAKEHOUSE_WAREHOUSE_LOCK_TIMEOUT` |
| Visual Data Prep, dbt model on a big table, lineage capture cost, 100M rows | **not measured** | |

DuckDB keeps memory after a query (a buffer pool), so the API process looks big when idle. Without `LAKEHOUSE_DUCKDB_MEMORY_LIMIT` DuckDB may take 80% of the machine, and the dbt process and the other services come on top. Set it.

## People and objects

With the workspace above, one signed-in request to a list endpoint, seconds idle, one person, warm. Before is the code as found, after is the code with the fixes below.

| Endpoint | Before | After |
| --- | --- | --- |
| any light authenticated call (`/api/history`, `/api/notifications`, 403s) | 59 to 60 ms | 17 to 20 ms |
| `/api/home` | 1,075 to 1,240 ms | 200 ms |
| `/api/workspace/tree` and `/api/workspace/nodes` | 435 to 455 ms | 41 to 49 ms |
| `/api/queries?page_size=50` | 495 to 510 ms | 50 to 65 ms |
| `/api/dashboards?page_size=50` | 495 to 515 ms | 100 ms |
| `/api/jobs?page_size=50` (a Viewer) | 2,470 ms | 57 ms |
| `/api/discover/home` (an Editor, a Viewer) | 1,490 and 1,580 ms | 190 ms |
| `/api/discover/search` (an Editor, a Viewer) | 1,410 and 1,770 ms | 950 to 990 ms (measured before the last two fixes, not repeated) |
| catalog tree / table page / sample 50 rows | 136 / 169 / 231 ms | 51 / 74 / 78 ms |
| one SQL statement `select count(*) ... where customer_id = 7` | 90 ms | 33 ms |
| `/api/auth/users` (administrator, 2,000 people) | 1,260 ms | fixed (three queries instead of 6,000); not repeated |
| sign-in | median 348 ms, peak 470 ms | scrypt cost (N=2^15, r=8, p=3: about 0.3 s CPU and 32 MiB per hash); the look-up of the user was changed from "build all 2,000 people" to one row, not repeated |

Notes:

* Seeding cost, for planning an import: 2,000 people took 89 s with 8 parallel clients (one scrypt hash each), a bulk role assignment of 500 people 20 s, 5,000 objects 137 s, and 5,000 access-list updates of 38 entries 410 s (12 a second; the route looks every entry up one by one).
* Every list request still costs time in proportion to the objects the person may see, because the list is built whole and the page is cut afterwards (`PageMiddleware`). At 5,000 objects that is 50 to 200 ms; at 50,000 it is ten times that. `home` and `discover` touch every object.
* The access-list index of 190,001 rows used to be rebuilt on every filtered list (about 250 ms); it is now rebuilt only when the ML store changes.
* Token validation latency was **not measured** (the benchmark's token step failed on a policy switch and was not rerun).
* Storage growth while seeding: `settings.sqlite` (audit) 2.3 to 5.8 MB for 5,000 access-list updates; `identity.sqlite` 2.7 MB for 2,000 people and their assignments.

## Many people at once

The crowd is `light_person` in `scripts/bench_scale.py`: home, catalog tree and table page and sample, open a notebook, a small query, save and delete a query, dashboards. The seeded workspace above, the API process after all fixes in this document, think time 2 s between actions, 45 to 60 s runs, a table of 1,000,000 rows. No answer was a 5xx, none was refused with a 429, there was no `database is locked` line and the activity writer dropped nothing in any run.

| People | Requests per second | p50 | p95 | API process CPU (average) | API peak RSS |
| --- | --- | --- | --- | --- | --- |
| 10 | 11.8 | 72 ms | 1.8 s | 102% of one core | 1.2 GB |
| 25 | 8.0 | 0.37 s | 11.4 s | 232% | 1.1 GB |
| 50 | 5.4 | 17.8 s | 29.9 s | 260% | 1.1 GB |
| 100 | 7.3 | 31 s | 51 s | 308% | 1.1 GB |
| 200 | 7.8 | 53 s | 102 s | 312% | 1.2 GB |

Read it plainly: on this machine, with this workspace, **one API process serves about 10 people who act every 2 seconds, or about 50 people who act every 10 seconds (that is what `check_scale_smoke.py` runs). Beyond that throughput does not stay level, it falls**, and the CPU of the process goes up while it does (230 to 310% of a core for 5 to 8 requests a second). I did not isolate the cause. The candidates, none confirmed: contention between the 100 to 170 threads of the process for the interpreter lock, DuckDB using every core for tiny catalog statements, and the per-request cost of `home` (200 ms) and the catalog trio. A first attempt to sample the process under load was cut short.

Not measured, because the budget for this work ended: 1,000 concurrent people, 20 heavy queries at once, 5 exports at once, one person's heavy statements against everybody else's latency, the proxy compared with the API process alone (a request served by the proxy alone, `/api/auth/me`, is 6 ms; the extra hop to the API is part of the 17 to 20 ms floor), and the activity writer at 1,000 requests a second. From the code (the pool, thread, per-person and sign-in items were changed in the second round: see "The fall in throughput" below):

* **Proxy to API pool.** The control plane forwards through one HTTP client limited to 400 connections (50 kept alive for 2 s, 30 s to wait for a free one). Every open browser tab holds one notifications stream (`/api/notifications/stream`) through it, ended and reopened every 30 s. With more than about 400 tabs open the pool is full of streams and ordinary requests wait 30 s and then fail with 502. `--streams` in the benchmark reproduces this; I did not run it.
* **Thread pool.** Every API route that is a plain `def`, and the authentication of every request, run on the default 40-thread pool. A statement waits in it while DuckDB works. 40 slow statements stop everything else, whoever started them.
* **Per-person limits.** Rate limits (per person and minute: read 1,500, write 300, heavy 30; sign-in 20 per client address, so 1,000 people behind one office address need `auth` raised) and the quota `max_concurrent_queries` (per person and for the workspace) exist. The quota has **no default**: out of the box one person can start any number of statements. Set it (table below). The SQL editor route has no queue; only a SQL warehouse queues (10 statements per cluster, 20 waiting, 600 s).
* **Sign-in burst.** Measured again in the second round, with the control plane's own memory this time (the 2.6 GB first reported counted the API process, its child, as well): 60 sign-ins at the same moment took it from 527 MB to 1,606 MB (each hash holds 32 MiB; median answer 1.21 s). Now at most `slots` hashes run together (10 on this machine) and the rest wait their turn in the event loop: 523 MB to 591 MB (median 0.88 s, all 60 answered 200). With more waiting than `LAKEHOUSE_SIGNIN_WAIT_SECONDS` allows, the answer is 503 with `Retry-After`. 1,000 people at once cost 1,000 times 0.3 s of core: about 30 s on 10 cores, 10 s on 32. `check_scale_smoke.py` asserts the bound.
* **dbt** takes the warehouse exclusively and is queued behind every running statement; new statements wait behind it.

## The fall in throughput: cause, fixes, and the new curve

The first round (above) measured that throughput fell past about 10 busy people and said the cause was not isolated. It was reproduced and isolated in the second round, on the same machine, with a workspace built by `scripts/bench_scale.py load --objects ... --groups ...` (1,200 people, 60 groups, 3,000 objects with 38 access-list entries each: 114,000 rows, 6,000 table grants, a table of 1,000,000 rows), the same `light_person` mix, 2 s think time, 40 s a level.

**Cause.** One API process is a single Python interpreter. The seeded mix costs about 85 ms of CPU per person-action (`/api/home` 116 ms, a table page 65 ms, a sample 70 ms, the catalog tree 41 ms, the dashboard list 51 ms, one SQL statement 24 ms, the floor of any call 11 ms), so one core saturates at about 12 actions a second, 24 people. That is the plateau. The fall after it had a second, avoidable cause: the process ran every blocking call on anyio's pool of 40 threads, and 40 threads that each do short SQLite and Python steps fight for the interpreter lock. Each SQLite call lets go of the lock and must wait to get it back from whoever holds it; the process burned 230 to 370% of a core to answer 8 requests a second. Measured, same workload, 50 people, only the pool size changed: 8.4 requests a second with 40 threads, 10.3 with 16, 13.8 with 8, 20 with 4, 25 to 30 with 2 (light threads plus one or two statement slots). Not the proxy hop, not SQLite write contention (no `database is locked` line in any run), not the activity writer (already batched, dropped nothing), not the thread count of DuckDB.

**Before and after, one API process, same machine, same workspace** (`LAKEHOUSE_WORKERS` unset; people act every 2 s; the probe is one light call every 250 ms, counted in the request rate):

| People | Before: req/s, p50, p95 | After: req/s, p50, p95, errors | API CPU after |
| --- | --- | --- | --- |
| 10 | 13.6, 38 ms, 0.44 s | 13.9, 37 ms, 0.52 s, 0 | 65% |
| 25 | 13.7, 0.15 s, 5.8 s | 20.8, 0.11 s, 2.1 s, 0 | 175% |
| 50 | 8.1, 4.8 s, 18.5 s | 16.0, 1.7 s, 11.2 s, 0 | 260% |
| 200 | 10.7, 33.9 s, 69.7 s | 18.6, 10.2 s, 26.4 s, 189 answered 503 with `Retry-After` (the queue wait of 10 s ran out) | 261% |

At 200 people one process is 8 times over its capacity: the platform now answers the surplus quickly with a 503 and a `Retry-After` header (or a 429 for one person with more than 32 requests of their own in flight) instead of letting every request wait a minute. The curve no longer falls, it is flat at the CPU limit. The DuckDB threads (`LAKEHOUSE_DUCKDB_THREADS`) are the rest of the CPU figure. An unseeded workspace (2 objects) went from 38 requests a second at 200 people with a 4.5 s median to the same plateau and was not repeated after the fixes.

What was changed for it (all in the API process and the control plane, nothing in how a request is answered):

| Change | Where | Effect |
| --- | --- | --- |
| The worker-thread pool is 2 threads for light work plus lanes for slow work. SQL, catalog reads, exports, ingestion and scans take an `engine` lane: 2 places for a request's first second, then it gives that place back and holds one of `LAKEHOUSE_API_LONG_SLOTS` (half the cores, at least 4); calls to models and remote services take an `io` lane of 16. A request waits for its lane suspended in the event loop, holding no thread, so a long statement can never stop the light calls and short statements never wait behind long ones | `app/concurrency.py`, wired in `app/main.py` | 8.4 to 25 requests a second at 50 people in the pool experiments, and the end state above |
| A gate on what the control plane forwards: at most `LAKEHOUSE_MAX_INFLIGHT` requests per environment run, the rest wait in a queue that is fair across people (round robin, so a person with 200 waiting delays everybody else by one turn), for at most `LAKEHOUSE_QUEUE_WAIT_SECONDS`; one person holds at most `LAKEHOUSE_MAX_INFLIGHT_PER_USER` places (the next request is 429 with `Retry-After`); a full queue or a spent wait is 503 with `Retry-After`. A caller that disconnects while waiting loses its place. Streams and WebSockets take no place | `app/admission.py`, `app/env/proxy.py` | the surplus is answered, not queued for a minute; one person or script cannot take everybody's places |
| Notification streams (one per open tab) have a connection pool of their own (`LAKEHOUSE_MAX_STREAMS`, 20,000) and the open-file limit is raised to 65,536 at start | `app/env/proxy.py`, `app/concurrency.py` | with more than about 400 tabs open the shared pool used to fill and ordinary requests failed with 502 after 30 s (found by reading, not run) |
| Password hashes: at most `slots` run at once (the cores, bounded by `LAKEHOUSE_SIGNIN_MEMORY_MB` / 32 MiB), in arrival order; sign-ins wait in the event loop, not on pool threads; one that waits `LAKEHOUSE_SIGNIN_WAIT_SECONDS` gets 503 with `Retry-After`. The memory the hashes can hold is bounded by slots times 32 MiB | `app/auth/hashgate.py`, `app/auth/passwords.py`, `app/env/proxy.py` | see the sign-in burst below |
| Per-request base cost: the control plane read the environment table and the workspace state from SQLite 6 to 10 times per request; each is now one read per change of the file (stat signature plus a few seconds of maximum age, dropped at once by this process's own writes); the caller's principal is kept with the resolver's snapshot; resolving the state directories did a `realpath` and 4 system calls each time; a token used on every request wrote `last_used_at` each time, which took the identity database's single writer lock and made every request after it reload the whole snapshot of people (now one write a minute per token); the data-access snapshot read all 114,000 access-list rows every 5 s to use 3 kinds of them; the lake registry ran its schema script on every connection | `app/stores/environments.py`, `app/stores/account.py`, `app/stores/settings.py`, `app/auth/rbac.py`, `app/paths.py`, `app/dbsig.py`, `app/auth/data_access.py`, `app/stores/ml.py`, `app/stores/lake.py` | the control plane's share of a light call fell by about 1.5 ms of 11; the identity-write storm for token clients is gone |
| `workspace.sqlite`, `dashboards.sqlite`, `ml.sqlite`, `apps.sqlite` and `auth.sqlite` run in write-ahead-log mode (they were in rollback-journal mode: a commit blocked every reader of the file and cost two syncs). Left as they were on purpose: `history.sqlite`, `alerts.sqlite` (sealed or credential-bearing content) and `ip_access.sqlite` (its own reason, see the store) | the stores' `_connect` | no reader waits for a writer; the files convert themselves at first use |

Found and not fixed (they are the next 2x for light calls): every request scans about 3,600 route patterns twice (FastAPI's own matching and OpenTelemetry's span naming, about 1 ms each in a quiet process); `/api/home`, the dashboard list and the workspace listing decide access for every object a person might see (4,500 decisions for one `home`), because lists are built whole and the page is cut afterwards; `/api/workspace/nodes/{id}` and dashboard opens write `opened_at` on a read.

## More than one process (`LAKEHOUSE_WORKERS`)

One API process per environment cannot use more than about one core of Python however big the server is. `LAKEHOUSE_WORKERS=N` (default 1, nothing changes) makes an environment one **primary** process and N-1 **front** processes. The control plane starts them (the fronts after the primary answers, because the primary does the start-up work), supervises them (a dead front is restarted with back-off; one that keeps failing is left out and the primary serves its share), and stops them with the primary. They share the data folder and nothing else.

**What runs where.** The primary is the process an environment always had and owns everything that exists once per environment: the DuckDB warehouse (one process may open `warehouse.duckdb` for writing), notebook kernels, hosted apps, MLflow, model serving, Postgres, the LiteLLM gateway, the schedulers of jobs, alerts, quality, ingestion, graph builds, retention, backups and audit forwarding, every start-up recovery (failing runs a dead process left, reaping orphan processes, migrations), the registries a cancel request has to find (running statements, job runs, exports, dbt runs) and the live notification streams. A front serves only what `app/env/routing.py` lists and starts no thread, no child process, no recovery; `LAKEHOUSE_WORKER_ROLE=front` is set by the control plane. In a front, opening the warehouse, starting a sidecar, a kernel, an app or any child process raises `PrimaryRequired` (`app/workers.py`), so a route sent there by mistake fails loudly.

**What a front serves** (an allowlist: a new route stays on the primary until its handler has been read and added): `GET` of `/api/settings/whoami|workspace`, `/api/notifications` and `/unread-count`, `/api/workspace/tree|nodes` and `nodes/{id}`, `/api/queries` (also `POST`) and `queries/{id}` (also `DELETE`), `/api/dashboards` and `dashboards/{id}`, `/api/history`, `/api/jobs`, `jobs/{id}`, `jobs/runs`, and `/api/home`, `/api/home/recents`, `/api/catalog/tree|favorites|recents`. The last group reads an inventory snapshot of the warehouse that the primary keeps in `catalog.sqlite` (rewritten when it changes, checked every 10 s from the stat signature of the warehouse and the lake registry, at most 30 s without a write): a table made by SQL shows on a front's catalog tree after up to about 10 s; a front with no snapshot younger than 120 s answers 421 and the control plane asks the primary instead. A request goes to the process with the fewest requests in flight (the primary included), so a lone request meets the primary and the fronts take the overflow. Everything else, `/api/sql/*`, table pages and samples, exports, kernels, apps, cancels, notification streams, WebSockets, goes to the primary. A front that refuses a connection costs the request one retry on the primary. Responses carry `X-Lakehouse-Worker` (`primary` or `front-N`).

**What was audited** (two read-only audits of every module-level cache, lock, thread, scheduler and managed process, about 95 findings, and the route handlers above; the full tables are in the working notes of this change): 30 sites would have corrupted or duplicated work with a second process (start-up sweeps that fail every running job, ingest run, ML job and quality scan of the others, `_reap_orphans` at import killing a sibling's MLflow and serving processes, schedulers firing every due job once per process, PgBouncer and LiteLLM restarts killing each other's sidecars, the DuckDB lock, which is shared across processes and excludes nobody except dbt) and 11 registries a request landing on another process would not find. All of them are gated to the primary or kept on the primary by routing. Fixed on the way because fronts read them: the policy snapshot (row filters, column masks, allow and deny rules) was invalidated only by the process that wrote it, so any other process kept an old mask or rule until restart; it is now keyed on the policies file (`app/stores/policies.py`); first-use key and secret files are created with `O_EXCL` and read once written (`app/auth/config.py`, `app/cloud/vault.py`, `app/stores/ai.py`, `app/notify/push.py`). Staleness a front has and the primary does not, in seconds: table grants and the table-access mode up to 5, group and role changes up to 3 (the rbac snapshot itself follows the identity file, so up to about 5 ms), the inventory snapshot up to 10. Per-process in-memory counters stay per process: the rate limits (read 1,500 a minute per person per process, so up to N times that in total), the `max_concurrent_queries` quota (statements run on the primary, so exact), the operations-page request histogram and `/api/metrics` (scrape the primary, or each process by its port).

**What it costs.** Each process imports the whole application: about 1.1 GB of memory each (4 processes: 3.9 GB measured). Processes start in parallel and take 15 to 25 s to answer.

**Rate limits are counted per process.** The per-minute limits (`app/ops/limits.py`) keep their counters in each process's memory, so with N processes the reads a front serves are counted separately from the primary's: one person can get up to about N times the configured read limit through in a minute. Sign-in is not affected, because it is never routed to a front (the allowlist above). Seen on a real 4 vCPU server with 3 processes: one person sending 1,800 reads in a few seconds got 1,000 through, against 215 with one process (the same 1,500 per minute setting; the one-process run came right after other runs that used the budget, so the exact numbers are rough, the direction follows from the code). If you need an exact ceiling, set the read limit to the wanted figure divided by `LAKEHOUSE_WORKERS`.

**First check on a Linux server (4 vCPU, 8 GB, Ubuntu 24.04, `LAKEHOUSE_WORKERS=3`).** The three processes start, use about 830 MB each, requests are routed to the fronts and the primary (`X-Lakehouse-Worker`), and 700 mixed requests at 30 at a time returned 700 successes with 1 and with 3 processes. It showed no speed-up on a mix where one request in seven was a SQL query over 1 million rows (those stay on the primary): 36.6 requests per second with one process, 38.6 with three. A proper many-person test on this hardware was not run; the measured gain above is from the Mac only.

**Measured** (same machine, the seeded workspace, same mix, `LAKEHOUSE_WORKERS` 1 against 4; the 4 processes are the primary and 3 fronts):

| People | N=1 req/s, p50, p95 | N=4 req/s, p50, p95, errors | API CPU, N=4 | API memory, N=4 |
| --- | --- | --- | --- | --- |
| 50 | 16.0, 1.7 s, 11.2 s | 29.8, 42 ms, 8.0 s, 0 | 298% | 3.9 GB |
| 200 | 18.6, 10.2 s, 26.4 s, 189 shed | 54.1, 2.8 s, 8.0 s, 0 | 544% | 3.8 GB |

The p95 is the requests pinned to the primary (SQL, table pages, samples), which are 40% of the mix by count; the light and listing calls are served in tens of milliseconds by the fronts. The primary is still one interpreter for those, so adding more processes past about 4 for this mix moves the limit to the primary. 1,000 people were **not run** (see below).

## Databases that grow

Not measured at millions of rows; this is the audit of the code, and **none of it was changed**:

| Store | What grows | Retention | Finding |
| --- | --- | --- | --- |
| Query history (`history.sqlite`) | one row with the full statement per statement | **none** | every list pages with `count(*)` plus OFFSET, filters on user and status scan the table, rollback-journal mode (a commit per statement waits for fsync) |
| Audit (`settings.sqlite`) | one row per change | 365 days; automatic purge **off** by default | the purge is one transaction; list filters scan |
| Diagnostics activity | one row per API request, through a bounded in-memory queue (50,000, oldest dropped and counted, one writer thread) | 30 days and a 512 MB cap, hourly | at 1,000 requests a second the writer must drain more than that or rows are dropped (`dropped_total` in `/api/diagnostics/overview`) |
| Lineage | table and column events | 365 days, 1M and 5M rows, every 6 h | one transaction, `secure_delete`, rollback-journal mode |
| Sessions | one per sign-in | purged on sign-in only, no index on expiry | |
| AI spend, agent runs, ingestion runs | one per call or run | none by default | |

Use the retention settings (`audit_retention_days`, the Diagnostics settings) and turn automatic audit purge on. No VACUUM runs anywhere except after an agent purge.

## Fixes made

| Fix | Where | Effect |
| --- | --- | --- |
| The resolver's snapshot of people, groups and roles reloaded on **every check**: an empty write-ahead log, which every open connection creates and removes, looked like a change | `app/auth/rbac.py` `_sig` | the floor of every request fell from 60 to 18 ms (in-process profile 85 to 21 ms) |
| The access-list and creator index of the ML store (190,001 rows) was rebuilt on every filtered list | `rbac._acl_and_owners`, `stores/ml.py` `signature`; kept until the store changes, with the file's modification time for other processes and `ml.ACL_GEN` for this one | tree, nodes, queries, dashboards: 450 to 500 ms became 40 to 100 ms |
| Jobs list: per job a resolver call that opened a connection, a query for its runs and one for who it runs as | `rbac.owner_of` in bulk, `stores/jobs.owner_index`, `recent_runs_by_job`, `routers/jobs.py` | 2.5 s to 57 ms |
| The warehouse was closed after every statement that was alone, and opening it registers the SQL functions again (42.7 ms of CPU per statement) | `app/engines/duckdb_engine.py`: stays open for `LAKEHOUSE_WAREHOUSE_LINGER_SECONDS` (20) after the last statement; a dbt run closes it at once; closed at exit | 42.7 to 3.0 ms per statement; catalog pages and `home` 2 to 3 times faster |
| Catalog insights held every distinct value of every column | `routers/catalog.py` | approximate distinct counts above 2,000,000 rows, profile cached per table version (and per person when a data policy shaped it) for 300 s. At 10M rows memory growth 827 MB to 199 MB, repeat opens 0.06 s; the first open was slower in this run (4.5 s against 2.2 s) |
| Admin user list (three connections per person) and sign-in (built all 2,000 people to find one) | `auth/store.account_status`, `stores/settings.user_by_username`, `routers/auth.py` | 6,000 connections per list gone; not repeated at size |
| Saved-query list asked the resolver three times per query | `routers/queries.py` | one answer per query per request |

## What to size

One API process serves about one core of Python at a time (about 12 person-actions a second of the seeded mix, 24 people acting every 2 s, 120 acting every 10 s). More cores help DuckDB, not that process. Set `LAKEHOUSE_WORKERS` to run the primary plus fronts (see "More than one process"): measured 2.9 times the throughput at 200 people with 4 processes on 10 cores; more people on one environment than that still need more environments or calmer people. The sizes below are starting points: only 1 and 4 processes on a 10-core laptop were measured.

Settings (names the code reads; `app/engines/duckdb_engine.py`, `app/limits.py`, `app/ops/limits.py`, `app/routers/export.py`, `backend/README.md`):

| Setting | Small: up to 50 people, up to 10M rows | Medium: up to 300 people, up to 100M rows | Large: 1,000 or more people, 100M or more rows |
| --- | --- | --- | --- |
| Host | 4 vCPU, 16 GB RAM, 200 GB SSD | 16 vCPU, 64 GB, 1 TB NVMe | 32 or more vCPU, 128 GB or more, 2 TB or more NVMe. **Unproven**: see below |
| `LAKEHOUSE_DUCKDB_MEMORY_LIMIT` | 8GB | 32GB | 64GB |
| `LAKEHOUSE_DUCKDB_THREADS` | 4 | 12 | 24 |
| `LAKEHOUSE_DUCKDB_TEMP_DIR` (spill, on the data disk) | `<data>/tmp-duckdb` | same, NVMe | same, free space of twice the RAM |
| `LAKEHOUSE_WAREHOUSE_LINGER_SECONDS` | 20 (default) | 20 | 20 |
| `LAKEHOUSE_WORKERS` (API processes per environment, about 1.1 GB each) | 1 | 4 (extrapolated from the 4 measured) | 8 (extrapolated; the primary stays one interpreter for SQL and table pages) |
| `LAKEHOUSE_API_THREADS` / `LAKEHOUSE_API_ENGINE_SLOTS` / `LAKEHOUSE_API_LONG_SLOTS` / `LAKEHOUSE_API_IO_SLOTS` | 2 / 2 / 4 / 16 | 2 / 2 / 8 / 16 | 2 / 2 / 16 / 32 |
| `LAKEHOUSE_MAX_INFLIGHT` / `LAKEHOUSE_MAX_INFLIGHT_PER_USER` (per environment) | 64 / 32 | 128 / 32 | 256 / 48 |
| `LAKEHOUSE_SIGNIN_SLOTS` (default: the cores, at most 16) | 4 | 16 | 16 |
| `LAKEHOUSE_SQL_TIMEOUT_SECONDS` | 600 | 1800 (default) | 1800 |
| `LAKEHOUSE_WAREHOUSE_LOCK_TIMEOUT` | 120 (default) | 120 | 60 |
| `LAKEHOUSE_EXPORT_MAX_ROWS` | 1000000 (default) | 1000000 | 5000000, and tell people Excel takes 75 s per million rows |
| `LAKEHOUSE_MAX_UPLOAD_MB` | 1024 | 4096 (default) | 4096 |
| `LAKEHOUSE_MAX_BODY_MB` | 32 (default) | 32 | 32 |
| `LAKEHOUSE_MAX_INSTALL_MB` / `LAKEHOUSE_MAX_INSTALL_ROWS` | 512 / 10000000 | 2048 / 50000000 (default) | 2048 / 50000000 |
| `LAKEHOUSE_KERNEL_MAX_PER_USER` / `LAKEHOUSE_KERNEL_MAX_TOTAL` | 2 / 16 | 3 / 48 | 3 / 64 |
| `LAKEHOUSE_APPS_MAX_RUNNING` | 10 | 20 (default) | 20 |
| Quota `max_concurrent_queries`, per person (Operations, Quotas) | 4 | 6 | 8 |
| Rate limits (Operations: per minute and person; `auth` per client address) | defaults | `auth` 600 behind one office address | `auth` 3000 |
| Diagnostics `max_storage_mb` / `activity_days` | 512 / 30 | 2048 / 14 | 8192 / 7 |
| `audit_retention_days` and automatic audit purge | 365, purge on | 365, purge on | 365, purge on, export before purge |

Rules of thumb from the measurements:

* **Memory**: the DuckDB limit should cover the largest window, sort or column rewrite you expect: about 4 GB at 10M rows, about 8 GB at 50M rows (1.8 GB for one window, 1.8 GB for a column rename), so about 16 GB at 100M rows by extrapolation (not measured). Add 1.2 GB for the API process and 3 GB for the control plane at a sign-in burst.
* **Disk**: about 70 bytes a row as Delta, plus spill equal to your biggest sort, plus an export spool about the size of the CSV, plus 2 to 3 times an uploaded file during ingestion, plus audit and diagnostics (see retention).
* **Cores**: DuckDB scales with them (50M rows group-by 0.5 s on 10 cores; more cores should help roughly in proportion, unproven). The API process does not.
* **People**: one API process on this machine saturates at about 25 people acting every 2 seconds (50 every 4 s, 120 every 10 s) with the seeded 3,000-object, 114,000-grant workspace, and now stays at that rate (it used to fall to a third of it). A faster core helps linearly; more cores help only through more processes or DuckDB.

Unproven, plainly: everything on a server bigger or different from the Mac above (every number here is one 10-core Apple M1 Max with other work running, one run per level), `LAKEHOUSE_WORKERS` above 4, the 1,000-person level (not run in the second round: neither N=1 nor N=4), the notification streams of hundreds of open tabs (`--streams` was not run after the fixes), network or shared disks, write-ahead-log mode on a network file system (do not use one), 100M-row tables, the growth and purge times of the SQLite stores at millions of rows, and a per-person rate limit that is exact across processes (it is counted per process). Measured and no longer open: the cause of the fall in throughput past saturation, and the sign-in memory bound.
