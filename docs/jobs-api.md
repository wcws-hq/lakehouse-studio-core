# Jobs API (Databricks compatible)

`/api/2.1/jobs` is the Databricks Jobs API on top of the same jobs the web app shows. Scripts and tools that already talk to Databricks jobs (the Databricks SDKs and CLI, Terraform, Airflow operators) can point at this server with an API token. It sits next to `/api/jobs`, which stays as it is: one store, one set of rules, two ways in. A job made through one is the job you see in the other.

Authenticate with an API token (`Authorization: Bearer <token>`). The token scopes are `jobs.read` for the GET calls, `jobs.run` for `run-now`, `runs/cancel`, `runs/cancel-all` and `runs/repair`, and `jobs.manage` for `create`, `update`, `reset`, `delete`, `runs/submit` and `runs/delete`. A token without the scope gets 403.

## Endpoints

| Call | What it does |
| --- | --- |
| `POST /api/2.1/jobs/create` | Create a job from settings. Returns `{"job_id"}`. |
| `POST /api/2.1/jobs/update` | `new_settings` replaces the top-level fields it holds. Tasks are merged by `task_key` and parameters by `name`. `fields_to_remove` removes `description`, `schedule`, `trigger`, `continuous`, `tags`, `parameters`, `timeout_seconds`, `run_as`, the notifications, or one task as `tasks/<task_key>`. |
| `POST /api/2.1/jobs/reset` | Replace all settings. Settings without `run_as` put the job back to the default run identity. |
| `POST /api/2.1/jobs/delete` | Delete a job and its runs. 400 while a run is active or another job runs it as a task. |
| `GET /api/2.1/jobs/get?job_id=` | One job: `job_id`, `creator_user_name`, `run_as_user_name`, `created_time`, `settings`. |
| `GET /api/2.1/jobs/list` | `limit` (1 to 100, default 20), `page_token`, `name` (exact, ignoring case), `expand_tasks`. Returns `jobs`, `has_more`, `next_page_token`, `prev_page_token`. |
| `POST /api/2.1/jobs/run-now` | `job_id`, `job_parameters`, `idempotency_token`. Returns `{"run_id", "number_in_job"}`. |
| `POST /api/2.1/jobs/runs/submit` | Run tasks once without saving a job. |
| `GET /api/2.1/jobs/runs/get?run_id=` | One run with its tasks (the first 100, then `next_page_token`). |
| `GET /api/2.1/jobs/runs/list` | `job_id`, `active_only`, `completed_only`, `limit` (1 to 25, default 20), `page_token`, `run_type`, `expand_tasks`, `start_time_from`, `start_time_to`. |
| `GET /api/2.1/jobs/runs/get-output?run_id=` | The log and error of one task run, with the run as `metadata`. |
| `POST /api/2.1/jobs/runs/cancel` | Cancel an active run. A run that is not active is left alone and the call succeeds. |
| `POST /api/2.1/jobs/runs/cancel-all` | Cancel every active run of `job_id`. `all_queued_runs` alone does nothing here, runs are never queued. |
| `POST /api/2.1/jobs/runs/delete` | Delete a finished run. |
| `POST /api/2.1/jobs/runs/repair` | `rerun_tasks` or `rerun_all_failed_tasks`, `rerun_dependent_tasks`, `job_parameters`, `latest_repair_id`. Returns `{"repair_id"}`. |

A successful call that has nothing to return answers `{}`.

`update` and `reset` that leave the settings as they are change nothing: no write, no new `change_time` in `system.lakeflow.jobs`, no `job.update` audit row, and a schedule's next fire is not moved. Both still answer `{}`. Every real change is one new row in `system.lakeflow.jobs` and one for each task that changed in `system.lakeflow.job_tasks`; see [Jobs](/help/jobs).

## Errors

Every failure of this API is `{"error_code": "...", "message": "..."}` and nothing else, with the Databricks codes: `INVALID_PARAMETER_VALUE` (400), `MALFORMED_REQUEST` (400, the body is not a JSON object), `RESOURCE_DOES_NOT_EXIST` (404), `PERMISSION_DENIED` (403), `INVALID_STATE` (400, for example a run that is still active), `UNAUTHENTICATED` (401). One exception: a refusal from the gate that sits in front of every route (no sign-in, a read-only role, a token without the scope) carries `error_code` and `message` but also the `detail` field the rest of the server uses.

A field this API does not take is refused with a 400 that names it. Databricks fields that do not map say why and what to use instead. Nothing is silently ignored.

## Who may do what

The same levels as `/api/jobs`, with the Databricks names: CAN VIEW sees the job and the status, times and errors of its runs, CAN MANAGE RUN starts, cancels and repairs runs and reads task output and logs, CAN MANAGE (and the owner, and workspace administrators) changes and deletes the job. A job nobody shared is private to its owner and administrators (open workspace mode: CAN VIEW for everyone). A person who may not see a job or a run gets `RESOURCE_DOES_NOT_EXIST` (404), the answer for one that does not exist, and `jobs/list` and `runs/list` leave it out. These checks are made by the same functions the web app calls, so a person has the same rights through either door.

* Someone who may only view a job gets its task keys, dependencies and run conditions without the task settings (they can hold credentials). A run read with CAN VIEW shows states and times but no task settings and no output.
* `runs/get-output` needs CAN MANAGE RUN. Databricks lets anyone with job access read run output through the API. This server keeps it behind CAN MANAGE RUN because task output can hold query results.
* A Viewer role cannot change or start anything, whatever a job's list says.
* A run submitted with `runs/submit` is private to the person who submitted it and to workspace administrators. It has no job in the list, shows as `SUBMIT_RUN`, and is kept for 60 days like any run.

## Run as

`settings.run_as` takes `{"user_name": ...}` or `{"service_principal_name": ...}` (the application id of the service principal; its name works too). All runs of the job then act as that account, whoever pressed Run now and for schedules and triggers: table grants, data policies, object access lists and the audit trail see the Run as account. The caller needs CAN MANAGE on the job and may name only themselves, a service principal they hold CAN USE on (the Databricks Service Principal User role: grant it with `PUT /api/ml-permissions/service-principal/{principal id}`), or, for a workspace administrator, anyone. `group_name` is refused. The account must be able to run what the job holds.

`run_as_user_name` in a job is the Run as account (the application id for a service principal), or the owner when none is set. Without `run_as` a run acts as the person who started it, as in the web app (Databricks uses the creator). Setting `run_as` to the caller keeps the job on that person whoever starts it.

## Settings

| Settings field | Notes |
| --- | --- |
| `name`, `description`, `tags` (at most 25) | As Databricks. `name` is at most 200 characters here. |
| `max_concurrent_runs` | 1 to 10 (Databricks allows 1000 and 0). A run beyond the limit is recorded as skipped (`SKIPPED`, result `MAXIMUM_CONCURRENT_RUNS_REACHED`); Databricks skips such a run too, and does not answer with an error. |
| `timeout_seconds` | A run still going after this long is stopped and ends `TERMINATED` with `TIMEDOUT`. |
| `schedule` | `quartz_cron_expression`, `timezone_id`, `pause_status`. Quartz syntax, a Java time zone id. |
| `trigger.file_arrival` | `url` must be a folder on this server (an absolute path or `file:///path`), plus `min_time_between_triggers_seconds` and `wait_after_last_change_seconds`. `periodic` and `table_update` are refused. |
| `continuous` | `pause_status`. `task_retry_mode` must be `NEVER`. |
| `parameters` | `name` and `default`. |
| `webhook_notifications` | `on_start`, `on_success`, `on_failure`, each at most 3 `{"id": <notification destination id>}`. |
| `notification_settings` | `no_alert_for_skipped_runs`, `no_alert_for_canceled_runs`. `alert_on_last_attempt` is refused. |
| `email_notifications` | Empty lists only. Addresses are not stored on a job: create a notification destination for the address and use its id in `webhook_notifications`. |
| `queue` | Only `{"enabled": false}`. A run that finds the job full is skipped, never queued. |
| `run_as` | See above. |
| `format`, `edit_mode` | `format` is ignored, as Databricks ignores it. `edit_mode` must be `EDITABLE`. |

Refused with a message that names the field: `access_control_list` (use the job's permissions after creating it), `git_source` (a Git folder source is a field of a task), `health`, `job_clusters`, `environments`, `environment_variables`, `budget_policy_id`, `usage_policy_id`, `performance_target`, `deployment`.

## Tasks

Common fields: `task_key`, `description`, `depends_on` (with `outcome` for a condition task), `run_if`, `timeout_seconds`, `max_retries` (0 to 9, not -1), `min_retry_interval_millis`, `retry_on_timeout`. Exactly one task type key per task.

| Task type | Mapping |
| --- | --- |
| `notebook_task` | `notebook_path` (a workspace path such as `/Workspace/Users/me/etl`, as the web app shows it), `base_parameters`, `source` WORKSPACE only. A notebook you cannot see is reported as not found. |
| `sql_task` | `query.query_id` of a saved query (plus `parameters` as text values and an optional `warehouse_id` of a SQL warehouse of this server, which picks its engine), or `dashboard` (a dashboard refresh: `dashboard_id`, `subscriptions`, `custom_subject`). `file` and `alert` are refused. |
| `dbt_task` | `commands` with exactly one command line: `dbt <command> --select ... --exclude ... --full-refresh --vars ... --threads N`. The workspace's dbt project and profile are used, so `project_directory`, `schema`, `catalog`, `warehouse_id`, `profiles_directory` and `source` are refused. |
| `run_job_task` | `job_id`, `job_parameters`. |
| `condition_task` | `op` (`EQUAL_TO`, `NOT_EQUAL`, `GREATER_THAN`, `GREATER_THAN_OR_EQUAL`, `LESS_THAN`, `LESS_THAN_OR_EQUAL`), `left`, `right`. A downstream task names the branch with `depends_on: [{"task_key": "check", "outcome": "true"}]`. |
| `for_each_task` | `inputs` (a JSON array as text, or a reference such as `{{tasks.lookup.values.items}}`, at most 5,000 characters), `concurrency` (1 to 100, default 1), and `task`, the nested task (any type but another For each; it has its own `task_key` and no `depends_on`). Inside the nested task `{{input}}` is the iteration's value and `{{input.<key>}}` a field of it. |
| `lakehouse_task` | `{"type": ..., "config": {...}}` for what Databricks has no form for: `python`, `shell`, `quality`, `docintel`, a `sql` task with the statement written in it, a notebook or dbt task from a Git folder or a task with `run_on`. `config` is exactly what `/api/jobs` stores, so any job read here can be written back without losing a task. |

Refused with a message that names the field: `existing_cluster_id`, `new_cluster`, `job_cluster_key`, `libraries`, `environment_key`, `spark_jar_task`, `spark_python_task` (use a `lakehouse_task` of type `python`), `spark_submit_task`, `python_wheel_task`, `pipeline_task`, `clean_rooms_notebook_task`, `alert_task`, `power_bi_task`, `dashboard_task`, task level `email_notifications`, `webhook_notifications`, `notification_settings` and `health`, `disabled`.

`get` returns a task in its Databricks form when that holds everything the task has (a notebook by path, a saved query, a dbt command line, a nested job, a condition, a For each) and as `lakehouse_task` otherwise. A retry policy with backoff, jitter or "temporary errors only" travels in `lakehouse_retry` next to `max_retries`.

## For each

The For each task runs its nested task once per input, `concurrency` at a time. Each iteration is a task run of its own with its retries, timeout, log and task values. The run lists the For each task, not its iterations, with `for_each_task.stats.task_run_stats` (`total_iterations`, `succeeded_iterations`, `failed_iterations`, `active_iterations`, `scheduled_iterations`, `completed_iterations`). `runs/get` with the For each task's run id returns its iterations as `tasks`, each under the key of the nested task. A later task that reads `{{tasks.<nested key>.values.<name>}}` gets one JSON array with an entry per iteration in input order, `null` where an iteration did not set it, at most 49,344 characters. Task values are kept as text, so a number set by an iteration reads back as a JSON number and anything that is not JSON as a string. A repair runs only the iterations that did not succeed. The task succeeds when every iteration did.

An input is data: if it holds `{{` the iteration fails, so an input can never name a secret or another reference. At most 1,000 inputs.

## Runs

`state` has `life_cycle_state` (`PENDING`, `RUNNING`, `TERMINATING`, `TERMINATED`, `SKIPPED`), `result_state` (`SUCCESS`, `FAILED`, `TIMEDOUT`, `CANCELED`, `MAXIMUM_CONCURRENT_RUNS_REACHED`, and for tasks `EXCLUDED` and `UPSTREAM_FAILED`), `state_message` and `user_cancelled_or_timedout`. The newer `status` object is not returned. A run fails when any of its tasks fails; `SUCCESS_WITH_FAILURES` is never used.

* `run_type` is `JOB_RUN`, `WORKFLOW_RUN` (started by a run job task) or `SUBMIT_RUN`. `trigger` is `ONE_TIME`, `PERIODIC`, `FILE_ARRIVAL`, `CONTINUOUS` or `RUN_JOB_TASK`.
* Task runs have ids of their own, from 1,000,000,001 up, in `tasks[].run_id`. `runs/get` and `runs/get-output` take them (Databricks documents `runs/get-output` for a single task run). `runs/get-output` on a job run with several tasks is refused with a message that asks for a task run.
* `include_history` and `include_resolved_values` on `runs/get` are refused. `repair_history` is not kept: a run keeps its repair count.
* `runs/repair` needs `latest_repair_id` from the second repair of a run on (the `repair_id` of the previous one). `rerun_tasks` may name tasks that already succeeded.
* `idempotency_token` on `run-now` and `runs/submit` returns the run the first request started. The token is at most 64 characters.
* Listing pages use opaque tokens; an offset is also accepted.

## Not built

`only` and `performance_target` on `run-now`, the legacy parameter fields (`notebook_params` and the like: use `job_parameters`), queueing, Spark clusters and libraries, health rules, task level notifications, email addresses on jobs, table update and periodic triggers, `SUCCESS_WITH_FAILURES`, the `status` object, 1000 concurrent runs, API version 2.2 (the SDKs that default to 2.2 can be pointed at 2.1). The Clusters API is in the [Clusters API](/help/clusters-api) page.
