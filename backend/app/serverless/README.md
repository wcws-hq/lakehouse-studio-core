# Serverless compute

Databricks-style serverless compute for jobs, dbt, SQL and SQL warehouses. A **pool** is a named template: where to run, how big, how long to stay warm, how much it may spend. Work sent to a pool starts a worker when none is warm (cold start), reuses a warm one, and lets the pool scale to zero after the idle time. Cloud pools are launched with [SkyPilot](https://docs.skypilot.co) over the cloud connections already stored under Compute > Cloud connections.

UI: `/compute/serverless` (pools) and `/compute/serverless/<id>` (clusters, runs with live logs, lifecycle events, SkyPilot tools). API: `/api/serverless`. A job task, a SQL warehouse and the pool page's "Run something" all go through one function, `service.run_on_pool`.

## What a pool can be

| Pool type | Compute | How it is driven |
| --- | --- | --- |
| `local` | A detached worker process on this machine, with its own venv image (dbt-duckdb, duckdb, your extra packages) and its own DuckDB file | `local.py` + `worker/local_worker.py`. No cloud account. Real cold start, warm reuse, idle scale to zero |
| `aws`, `gcp`, `azure` | A SkyPilot cluster (one VM per worker) from an AWS, Google Cloud or Azure connection | `skypilot.py`: `sky launch`, `sky exec`, `sky start`, `sky stop`, `sky down`, `sky cancel` |
| `digitalocean` | A SkyPilot cluster on DigitalOcean | Same. The SkyPilot installed here has no `pydo` (`skypilot[do]`), so `sky check` reports DigitalOcean as unavailable until it is installed |
| `host` | One existing SSH host that is a Lakehouse worker | `host.py` over `app.cloud.ssh`. Not SkyPilot, see below |
| Hetzner, Linode, Vultr | Not offered | SkyPilot has no cloud for them. Launch an instance under Instances and use it as a `host` pool |

SkyPilot SSH node pools are not used: `sky ssh up` deploys a k3s Kubernetes cluster onto the machines with sudo, which cannot be verified here and would change them. Hosts go through the existing SSH layer (pinned host keys, bastions, reconnect) and the same task runner as every other backend.

SkyPilot managed jobs and pools are not used either. They put an always-on controller VM in the account; `launch` + `exec` on a warm cluster with SkyPilot's own autostop gives the same scale-to-zero without one.

### Pool settings

| Setting | Applies to | Meaning |
| --- | --- | --- |
| `idle_minutes` | all | Idle time before the cluster scales down. Local pools accept 0.1 to 1440 (decimals); cloud pools whole minutes, at least 1 (SkyPilot's autostop granularity) |
| `idle_action` | all | `stop` keeps the disk (a later start is a warm start), `down` deletes the cluster. Spot forces `down` |
| `max_workers` | all (host: 1) | Clusters running at the same time. Further runs queue (30 minute limit) |
| `max_daily_spend` | all | USD per UTC day; see Cost guard |
| `region`, `cpus`, `memory`, `accelerators`, `instance_type`, `disk_gb`, `image`, `spot`, `setup` | cloud | Passed to SkyPilot as `resources` and `setup` |
| `hourly_cost` | local | USD per hour counted for budgeting; a local worker costs nothing unless you say it does |
| `packages`, `python` | local, cloud | Extra pip requirements and the Python version of the worker venv. `dbt-duckdb` and `duckdb` are always installed |

`setup` is a shell script run once on a new cluster. Anyone with `engines.manage` can set it, which is the same trust the SSH shell task needs.

## Lifecycle

States of a cluster follow SkyPilot's: `INIT` (starting), `UP`, `STOPPED` (disk kept), plus `DOWN` (deleted) and `FAILED`. A pool shows `SCALED_TO_ZERO` when nothing is `UP` or `INIT`.

1. **Cold start**: a run finds no warm cluster and fewer than `max_workers` live ones. The cost guard is checked, a cluster row is created, the backend provisions it (local: build or reuse the venv image, spawn the worker; cloud: `sky launch` with the pool's resources and setup; the autostop `-i <idle> [--down]` is set at launch). Events: `cluster.cold_start`, `cluster.ready`.
2. **Warm reuse**: a free `UP` cluster takes the run (`cluster.warm_reuse`). A `STOPPED` cluster is restarted instead of creating another (`cluster.restart`; local: new process, same directory and database; cloud: `sky start`).
3. **Run**: the task bundle is built (`bundle.py`), executed by the shared `worker/runner.py` and its output is streamed line by line into the run log and into the job task log. Results come back through three line markers (SQL result, small output files, task values), so every backend uses the same protocol over plain stdout.
4. **Idle**: the idle clock restarts when a run ends. Local: the worker process itself exits after the idle time (`stopped` or `down`). Cloud: SkyPilot's autostop on the cluster. Host: the monitor closes the SSH session. The monitor records what happened as `cluster.idle_stop` or `cluster.idle_down` and closes billing.
5. **Manual**: Start, Stop and Delete (`down`) on the pool page; stopping a cluster that is running tasks needs "force", which cancels them first.

Cancelling a job run cancels its serverless run: local workers kill the task's process group, SkyPilot clusters get `sky cancel <cluster> <job id>`, hosts get the SSH cancel (Ctrl-C, then channel close).

### Cost guard

Per pool, `max_daily_spend` in USD per UTC day. Spend is billed uptime (from the start of a launch to stop or down) times the cluster's hourly price (SkyPilot's catalog price at launch, or `hourly_cost` for local pools). The guard

- refuses a cold start or restart when the day's spend plus the cost of sitting through one idle period would pass the limit, and refuses every run once the limit is spent: the run ends as `refused`, the job task fails with the reason, `guard.refused` is an event;
- stops idle clusters of a pool whose limit is spent (`guard.stopped`). A cluster that is running a task is stopped after the task ends, so one run can overshoot the limit.

It counts instance hours only, like the price estimates in Cloud connections: no disks, traffic or IP charges, and prices are list prices. It is a guard rail, not a billing system.

## SkyPilot integration

- **Isolation.** Every cloud connection gets its own environment under `data_dir("serverless","sky",<connection id>)`: `HOME` points there, so SkyPilot's state (`~/.sky`), its SSH keys and its credential files never touch the real home, and each environment has its own API server on a port from 46600-46899 (`SKYPILOT_API_SERVER_LOCAL_PORT`, allocated once and stored). Servers nobody used for 10 minutes are stopped; clusters keep autostopping on their own. The environment's `~/.sky/config.yaml` allows only that connection's cloud.
- **Credentials** are generated from the encrypted connection by `credentials.credentials()` for the duration of each SkyPilot call and removed afterwards (mode 600 files, mode 700 directories, refcounted per connection). AWS: `~/.aws/credentials` and `config` (region, and `endpoint_url` when the connection has one); AWS connections that use a named profile are refused because the profile lives outside this app. Google: the service account key as application default credentials plus `gcloud auth activate-service-account` when `gcloud` is installed. Azure: `az login --service-principal` into an isolated `AZURE_CONFIG_DIR` (the client secret is briefly visible in the process list of that `az` call). DigitalOcean: `doctl/config.yaml`. SkyPilot copies credentials to a cluster so that its autostop can work; that is SkyPilot's design.
- **Estimates** come from SkyPilot's price catalog through `worker/skybridge.py` (run in SkyPilot's own Python), without credentials or a server. `GET /pools/<id>/estimate`.
- **Previews.** `GET /pools/<id>/task-yaml` shows the exact provision and run task YAML. `POST /pools/<id>/check` runs `sky check` for the pool's cloud with the connection's credentials. `POST /pools/<id>/plan` runs `sky launch --dryrun` and returns the optimizer's plan.
- **The worker image** on a cluster is a venv at `~/lakehouse-venv` created by the provision task's `setup` with uv (installed with pip when missing) and the pool's packages. Task runs use `sky exec` with the bundle as `workdir`.
- The sky binary is `LAKEHOUSE_SKY_BIN`, else `sky` on PATH, else `~/.local/bin/sky`. SkyPilot is a uv tool and is driven only as a subprocess and through its own Python; it is not importable in the backend venv.

## Where things live

| Path | Role |
| --- | --- |
| `app/stores/serverless.py` | SQLite `data_dir("serverless")/serverless.sqlite`: pools, clusters, billed segments, events, runs, SkyPilot environment ports |
| `app/serverless/service.py` | Orchestration: acquire or start a cluster, run, cost guard, manual lifecycle, monitor |
| `app/serverless/base.py` | Backend contract, pool defaults, cloud mapping |
| `app/serverless/local.py`, `worker/local_worker.py` | Local backend and the worker process |
| `app/serverless/skypilot.py`, `credentials.py`, `worker/skybridge.py` | SkyPilot backend |
| `app/serverless/host.py` | SSH host backend |
| `app/serverless/bundle.py`, `worker/runner.py` | Task bundle and the runner that executes it on every backend |
| `app/serverless/tasks.py` | Job task integration: validation, execution, audit |
| `app/serverless/engine.py` | Engines `serverless:<pool>` for SQL warehouses and the SQL editor |
| `app/routers/serverless.py` | HTTP surface, `engines.manage` for changes |
| `app/serverless/verify/` | Runnable proofs described below |

Integration points in existing code: `app/job_tasks.py` (`run_on: {"serverless": <pool id>}` dispatch), `app/routers/jobs.py` (validation, `serverless_pools` in `/api/jobs/meta`, the `job.run_on` compute policy), the Compute field of a job task (`components/jobs/RunOn.tsx`), and the engine registry for warehouses.

### Jobs, SQL warehouses

A job task (dbt, SQL, shell, Python) picks "Serverless: <pool>" in its Compute field; the stored form is `run_on: {"serverless": "<pool id>", "dbt_target": null}`. dbt and SQL tasks build into the worker's own DuckDB database, which stays with the cluster until it is deleted (stopping keeps it). The task log shows the cold start or warm reuse, the worker and the task output; the pool page lists the run with its log and collected output files (`run_results.json` for dbt). `job.serverless_run` audit entries carry identifiers and the outcome, never commands, code or output.

A SQL warehouse can use the engine `serverless:<pool name>`: starting or resuming the warehouse starts the pool's cluster, a query is a `sql` run on the worker, stopping the warehouse stops the cluster. A pool that a warehouse uses cannot be renamed or deleted. Catalog browsing needs a warm cluster; it never starts one.

## Operating notes

- **Worker images** are a rebuildable cache in `~/.cache/lakehouse-studio/serverless-images` (`LAKEHOUSE_SERVERLESS_IMAGES`, `XDG_CACHE_HOME`), not in the data directory: a venv holds thousands of `*.py` files, and under `uvicorn --reload` that would restart the API while it builds. For the same reason the shipped runner and Python task script have no `.py` suffix.
- **Several API processes** can share one database (a dev reload overlapping its predecessor, multiple workers). Cluster holds and run ownership are stored with the owning process id, the monitor is elected with a file lock (`monitor.lock`), and only runs of dead processes are marked "Interrupted by server restart". A uvicorn reload does kill in-flight runs of the old process; local workers and SkyPilot clusters survive it.
- Authentication: every endpoint uses the existing principal dependency; changes need `engines.manage`; job runs execute as the job's run-as user.
- Deleting a cloud connection that a pool uses is not blocked by the Cloud connections page; the pool then shows `connection_missing` and its launches fail with that reason.

## What was verified

Run from `backend/` against an API started without `--reload` (`LAKEHOUSE_API=http://127.0.0.1:<port> .venv/bin/python -m app.serverless.verify.<name>`). Both scripts remove everything they create. Another API process starting up marks running job runs of the jobs store as interrupted (not pid-aware, outside this slice), which fails a script's job run; start the API for these scripts without `--reload` and rerun if that happens.

| Script | Against | Result |
| --- | --- | --- |
| `local_flow` | The running API, a real local worker, moto for AWS | 66 checks, all passed |
| `host_flow` | The running API and a real `sshd` as the current user (reuses `app.cloud.verify.worker_check`) | 10 checks, all passed |

`local_flow` covers: a job with dbt, SQL, shell and Python tasks cold starting a worker and streaming its log; warm reuse; output file collection and download; scale to zero after the idle time (worker process gone, billing stopped); warm restart with the database intact; manual stop, start and down; `idle_action: down` deleting the cluster; failing dbt and SQL tasks; cancel killing the task's process; `max_workers` queueing; the cost guard refusing, allowing, stopping and refusing again; a SQL warehouse on a pool (resume on demand, stop stops the cluster, rename and delete refused); validation errors.

Its SkyPilot section (needs `sky` and moto) creates a real AWS connection pointing at a local moto server and checks, with SkyPilot 0.14: the estimate from SkyPilot's catalog; the generated task YAML; `sky check` enabling AWS from credentials generated from the stored connection; `sky launch --dryrun` finishing with the optimizer plan (`c6i`/`m6i` class instance, price, "Dryrun finished"); no credential file left on disk after any call; the generated `~/.sky/config.yaml`; the real `~/.sky` untouched; a real `sky launch` against moto failing with SkyPilot's reason (moto cannot boot an SSH-reachable VM), logged, with the half-created cluster removed and billing closed.

Also exercised by hand: estimates and task YAML for Google Cloud, Azure and DigitalOcean pools (SkyPilot catalog prices); the pool, run and warehouse pages in a headless Chrome.

## Not verified (needs real accounts or software that is not here)

- **A real cloud launch.** No AWS, Google, Azure or DigitalOcean account was used. Unproven: that provisioning succeeds, the setup script (`uv` installation, venv, dbt-duckdb) on the cloud image, `sky exec` with a workdir and its log format (the runner output is read after stripping Ray's `(task, pid=N)` prefix, which the code expects but could not observe), `sky cancel`, SkyPilot's autostop actually stopping or deleting the cluster, `sky start` of a stopped cluster, the state refresh of real clusters, and the prices matching a bill. The moto run proves everything up to the point where a VM would have to boot.
- **Google Cloud**: `sky check gcp` here stops at "Missing `gcloud` cli dependency" (gcloud is not installed on this machine), so Google credentials, the `workspaces.default.gcp.project_id` config and `gcloud auth activate-service-account` were not exercised end to end. The config file is accepted by SkyPilot's schema (the `gcloud` message replaced a schema error).
- **Azure**: the sign-in path runs `az login --service-principal` with the real Azure CLI from the SkyPilot tool; against made-up tenant values it fails with Azure's own message, which the API returns. A working service principal was not available.
- **DigitalOcean**: SkyPilot here lacks `pydo`; `sky check` reports the import failure. Estimates and YAML work (catalog only).
- **Spot** instances and accelerators were checked only as estimates and YAML.
- `idle_action: stop` on a cloud pool relies on SkyPilot stop support per cloud; spot pools are forced to `down`.
