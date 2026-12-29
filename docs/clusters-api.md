# Clusters API

Lakehouse Studio implements a compatible subset of the Databricks workspace Clusters API (`/api/2.1/clusters`) over the compute it already has, so a script or a tool that lists, starts and terminates Databricks clusters can do the same here. It is a thin layer over Compute: every change calls the same functions as the Compute pages, so the same guards, compute policies, permissions and audit events apply. It has no lifecycle rules of its own.

It maps only where the mapping is honest. Lakehouse has no Spark clusters with nodes, workers and runtime versions, so a "cluster" here is a compute resource that can be started, restarted and terminated. A field Databricks has and Lakehouse cannot honor is refused with a `400` that names it, never ignored.

Base path: `/api/2.1/clusters` on the API address, the one `NEXT_PUBLIC_API_URL` names. Sign in with an API token (`Authorization: Bearer <token>`). The Databricks reference is the [Clusters API](https://docs.databricks.com/api/workspace/clusters).

## What a cluster is

| Cluster id | What it is | Start | Delete (terminate) | Create, edit |
| --- | --- | --- | --- | --- |
| `engine:<name>` | An engine with a lifecycle: `engine:chdb`, `engine:spark`, `engine:uc`, a managed `engine:postgres`, a Postgres on an SSH host (`engine:postgres:<host>`) and Managed PostgreSQL clones | Starts the engine | Stops the engine | Cannot be created. `engine:spark` takes `spark_conf` on edit |
| `serverless:<id>` | A serverless pool (Compute > Serverless). The id is the pool's id, for example `serverless:sp_1a2b3c4d` | Warms a worker for the pool | Scales the pool to zero: every worker is stopped (or deleted, for a pool whose idle action is delete) | Create makes a local pool and starts it. Edit renames it and changes its idle time |

DuckDB runs inside the API process and has no lifecycle, so it is not a cluster (`engine:duckdb` answers `404`). The engine a serverless pool offers to SQL, `serverless:<pool name>`, is the pool and is listed once, as `serverless:<id>`.

A pool is one cluster, not one cluster per worker: a pool can hold up to eight workers and they come and go with the work. Its state is the state of its workers taken together.

## Endpoints

| Call | What it does |
| --- | --- |
| `GET /list` | Every cluster: engines with a lifecycle, then pools. `page_size` (1 to 100, default 20) and `page_token`; the answer carries `next_page_token` and `prev_page_token` when there is more |
| `GET /get?cluster_id=` | One cluster |
| `POST /create` | `{"cluster_name", "autotermination_minutes"}`: creates a local serverless pool and starts it, then answers `{"cluster_id": "serverless:<id>"}` |
| `POST /edit` | `{"cluster_id", ...}`: for a pool `cluster_name` and `autotermination_minutes`; for `engine:spark` `spark_conf`; answers `{}` |
| `POST /start` | `{"cluster_id"}`: starts a TERMINATED cluster |
| `POST /restart` | `{"cluster_id"}`: stops and starts a RUNNING cluster |
| `POST /delete` | `{"cluster_id"}`: terminates a cluster. The cluster stays and can be started again |
| `POST /permanent-delete` | `{"cluster_id"}`: removes a serverless pool for good. An engine cannot be deleted (`400`) |
| `POST /events` | `{"cluster_id", "start_time", "end_time", "order", "event_types", "limit", "page_size", "page_token"}`: the events of a cluster |

Every write answers `200` with `{}`, except create. Databricks' other cluster calls (resize, pin and unpin, change owner, spark versions, node types, zones, list-node-types and the like) are not offered; they answer `404`.

## States

| State | Engine | Serverless pool |
| --- | --- | --- |
| `RUNNING` | The engine's health check says ready | At least one worker is up |
| `PENDING` | Not used: starting an engine takes one call | A worker is starting |
| `TERMINATING` | Not used | A worker is being stopped |
| `TERMINATED` | The engine is stopped | No worker is up (they are stopped or gone) |
| `ERROR` | The engine is unreachable or not available on this server (for example no Java for Spark). `state_message` says why | The newest worker failed to start. `state_message` says why. Starting the pool again tries again |
| `RESTARTING` | Not used: a restart is stop then start | Not used |

`state_message` is the engine's own status text, or the failure of a worker.

## What a cluster carries

| Field | When it is there |
| --- | --- |
| `cluster_id`, `cluster_name`, `state` | Always. For an engine the name is its label (for example `chDB (ClickHouse)`) and cannot be changed |
| `state_message` | Engines always; pools when a worker failed |
| `creator_user_name` | Pools: the person who created the pool. Engines belong to the installation and have none |
| `autotermination_minutes` | Pools: minutes idle before the pool scales to zero (the pool's idle time) |
| `start_time`, `terminated_time` | Pools: when a worker last came up, and (while TERMINATED) when the last one stopped, in epoch milliseconds. Engines do not record these; their events do |
| `spark_conf` | `engine:spark`: `spark.master`, `spark.driver.memory`, `spark.sql.shuffle.partitions` |
| `spark_version` | `engine:spark` while it runs: the Apache Spark version of the session (for example `3.5.1`). It is not a Databricks Runtime key |
| `node_type_id`, `driver_node_type_id` | A cloud pool that has an instance type set. Local pools and engines have none |

Nothing else is invented. There is no `num_workers`, `autoscale`, `default_tags`, `custom_tags`, `cluster_source`, `driver`, `executors`, `spark_context_id`, `data_security_mode` or `runtime_engine`, because Lakehouse has no setting behind them.

## Fields that are refused

Any field not in the table of the call is a `400` `INVALID_PARAMETER_VALUE` whose message names it, and nothing is created or changed. Create takes `cluster_name` (letters, digits, `.`, `_` and `-`, up to 63 characters, unique) and `autotermination_minutes` (a whole number of minutes from 1 to 1440). Edit takes `cluster_id` and, for a pool, the same two; for `engine:spark`, `spark_conf`.

| Databricks field | Why it is refused, and the Lakehouse equivalent |
| --- | --- |
| `num_workers`, `autoscale`, `is_single_node` | A cluster is one node. How many workers a pool may run is a setting of the pool in the web app |
| `spark_version`, `runtime_engine`, `use_ml_runtime`, `kind`, `docker_image` | No runtime versions. A pool runs a worker image with Python and DuckDB; the Spark engine runs the Spark installed on the server |
| `node_type_id`, `driver_node_type_id`, `driver_node_type_flexibility`, `worker_node_type_flexibility`, `enable_elastic_disk`, `enable_local_disk_encryption`, `remote_disk_throughput`, `total_initial_remote_disk_size` | No node types. A local pool runs on this machine; a cloud pool takes its instance type in the pool settings |
| `instance_pool_id`, `driver_instance_pool_id` | No instance pools: a serverless pool is the cluster |
| `aws_attributes`, `azure_attributes`, `gcp_attributes` | Placement and credentials belong to a pool's cloud connection. This API creates local pools only; make cloud pools in the web app |
| `spark_conf` on create, on a pool, on an engine other than Spark | Only `engine:spark` takes it, and only the three keys above. Another key is a `400` naming `spark_conf.<key>` |
| `autotermination_minutes` on an engine | Engines do not stop on their own; only pools scale to zero |
| `custom_tags` | Lakehouse compute carries no tags |
| `spark_env_vars`, `init_scripts`, `cluster_log_conf`, `ssh_public_keys`, `libraries` | No equivalent. A pool's setup commands and packages are pool settings in the web app; worker logs are on the pool page |
| `data_security_mode`, `single_user_name`, `policy_id`, `apply_policy_default_values` | Who may use compute is decided by roles and compute policies, not by cluster fields |
| `idempotency_token` | Pool names are unique, so repeating a create with the same `cluster_name` answers `RESOURCE_ALREADY_EXISTS` and makes no second cluster |
| `workload_type`, `clone_from` | No equivalent |
| `restart_user` (restart) | A cluster restarts as itself |
| `offset` (events) | Use `page_token` with `page_size` |

A body that is not a JSON object is `400` `MALFORMED_REQUEST`. A `cluster_id` that is missing or not text is `400` `INVALID_PARAMETER_VALUE`. A list or get parameter other than the documented ones is a `400` too.

## Who may call it

| Call | Needs |
| --- | --- |
| `GET /list`, `GET /get` | Any signed-in person. A token needs the `compute.read` scope |
| `POST /events` for a pool | `engines.manage` (the gate that guards every POST of this API; a pool's events name no one), token scope `compute.manage` (an event list is a POST, so the read-only gate and read-only tokens refuse it) |
| `POST /events` for an engine | `engines.manage` at the gate, then `audit.read` or `engines.manage` in the route, as on the Compute page (the events come from the audit log and say who did what), token scope `compute.manage` (an event list is a POST, so the read-only gate and read-only tokens refuse it) |
| `POST /create`, `/edit`, `/start`, `/restart`, `/delete`, `/permanent-delete` | `engines.manage` (the Owner and Admin roles hold it; Editor, Analyst and Viewer do not). A token needs the `compute.manage` scope |

A refused call answers `403` `PERMISSION_DENIED`. Compute policies apply as on the Compute pages: editing the Spark engine's settings is checked as `engine.configure`, and a policy that forbids it answers `403` naming the policy. The pool calls are not policy-governed on the Compute page either.

## Idempotent calls

Calling twice is safe, and the second call changes nothing and writes no audit row:

| Call | Repeated |
| --- | --- |
| `/start` on a RUNNING or PENDING cluster | `200 {}`. A cluster that is TERMINATING answers `400` `INVALID_STATE`: start it once it is TERMINATED |
| `/restart` on a cluster that is not RUNNING | `200 {}`, nothing happens (Databricks does the same) |
| `/delete` on a TERMINATED or TERMINATING cluster | `200 {}` |
| `/edit` with values the cluster already has | `200 {}` |
| `/create` with a name that exists | `400` `RESOURCE_ALREADY_EXISTS` |
| `/permanent-delete` of a pool that is gone | `404` `RESOURCE_DOES_NOT_EXIST` |

A call refused because of the cluster's state answers `400` `INVALID_STATE`: terminating or restarting a pool while a task runs on one of its workers (nothing is cancelled; cancel the run or wait), starting an engine that cannot start, or deleting a pool a SQL warehouse uses.

## Errors

Every error is exactly `{"error_code": "...", "message": "..."}`:

| `error_code` | Status | When |
| --- | --- | --- |
| `INVALID_PARAMETER_VALUE` | 400 | A field is missing, has the wrong type or value, is refused, or is unknown |
| `MALFORMED_REQUEST` | 400 | The body is not JSON, or not a JSON object |
| `INVALID_STATE` | 400 | The cluster's state does not allow the call (see above) |
| `RESOURCE_ALREADY_EXISTS` | 400 | A pool with that name exists |
| `PERMISSION_DENIED` | 403 | The role, the token's scope or a compute policy refuses |
| `RESOURCE_DOES_NOT_EXIST` | 404 | No such cluster, or the engine is not a cluster |
| `UNAUTHENTICATED` | 401 | No valid credential |
| `TEMPORARILY_UNAVAILABLE` | 503 | A worker backend could not be reached |

## Events

`POST /events` returns `{"events": [...], "next_page_token", "prev_page_token", "total_count"}`, newest first (`"order": "ASC"` for oldest first), filtered by `start_time`, `end_time` (epoch milliseconds) and `event_types`. `page_size` defaults to 50 and is at most 500. Each event has `cluster_id`, `timestamp` and `type`.

| Type | An engine | A pool |
| --- | --- | --- |
| `CREATING` | | The pool was created |
| `STARTING` | | A worker started (new or restarted) |
| `RUNNING` | It was started (`engine.start`) | A worker came up |
| `TERMINATING` | It was stopped (`engine.stop`) | A worker stopped or was deleted, by a call, by idle scale to zero, or because it failed (then `details.reason.parameters.message` says why) |
| `EDITED` | Its settings were saved (`engine.configure`) | The pool was changed |

Engine events come from the last 200 audit rows of the engine, with `details.user` naming who acted. A failed attempt and the other audit rows are left out. The other Databricks event types (resizing, init scripts, nodes, autoscaling, metastore) never occur.

## Examples

```bash
BASE=https://lakehouse.example.com/api/2.1/clusters
H='Authorization: Bearer '$TOKEN

# Everything that can be started, and one of them.
curl -s "$BASE/list" -H "$H"
curl -s "$BASE/get?cluster_id=engine:spark" -H "$H"

# A local serverless pool that scales to zero after 30 idle minutes; it starts at once.
curl -s -X POST "$BASE/create" -H "$H" -d '{"cluster_name":"etl","autotermination_minutes":30}'

# Spark settings, then scale the pool to zero and start it again.
curl -s -X POST "$BASE/edit" -H "$H" -d '{"cluster_id":"engine:spark","spark_conf":{"spark.sql.shuffle.partitions":"16"}}'
curl -s -X POST "$BASE/delete" -H "$H" -d '{"cluster_id":"serverless:sp_1a2b3c4d"}'
curl -s -X POST "$BASE/start" -H "$H" -d '{"cluster_id":"serverless:sp_1a2b3c4d"}'

# What happened to it.
curl -s -X POST "$BASE/events" -H "$H" -d '{"cluster_id":"serverless:sp_1a2b3c4d","order":"ASC"}'
```

## What differs from Databricks

| Topic | Databricks | Here |
| --- | --- | --- |
| Ids | `1234-567890-reef123` | `engine:<name>` and `serverless:<pool id>`, stable and unique across both kinds |
| What a cluster is | A Spark cluster with a driver and workers | An engine with a lifecycle, or a serverless pool (one cluster for all its workers) |
| Create | Creates and starts any cluster you describe | Creates a local serverless pool and starts it. Nothing else can be created; the first start builds the worker image and can take minutes, the state is PENDING until then |
| Edit | Replaces the whole specification; a running cluster restarts | A pool: only `cluster_name` and `autotermination_minutes` are sent and changed; a running worker keeps its old idle time until it restarts. `engine:spark`: only the `spark_conf` keys sent are changed, and a running Spark session restarts to apply them |
| Start, restart, delete | Asynchronous | Pool starts are asynchronous (PENDING, then RUNNING); engine calls and terminating a pool answer when done |
| Delete | Terminates, the cluster stays | The same. A pool whose workers are deleted instead of stopped (a spot or cloud pool with idle action delete) starts a new worker on the next start |
| Terminate while work runs | Cancels the work | Refused with `INVALID_STATE`; nothing is cancelled |
| List | Pinned clusters and those terminated in the last 30 days | Everything; there is no 30 day limit. `filter_by` and `sort_by` are not offered |
| Missing cluster | `400` with `INVALID_PARAMETER_VALUE` | `404` `RESOURCE_DOES_NOT_EXIST` |
| Cluster names | Not unique | Unique among pools (case ignored) |
| Tags, pinning, ownership, libraries, permissions | Offered | Not offered here. Who may use compute is decided by roles and compute policies |
| Audit | Cluster events in the audit log | The same actions as Compute: `engine.start`, `engine.stop`, `engine.configure`, `serverless.pool_create`, `serverless.pool_update`, `serverless.pool_start`, `serverless.cluster_stop`, `serverless.cluster_down`, `serverless.pool_delete`, and `permission.denied` for refusals |
