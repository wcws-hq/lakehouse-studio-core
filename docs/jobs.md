# Jobs

**Jobs & Pipelines** (navigation, top group) runs work on a schedule or on demand. A job is a graph of tasks, and each execution is a **run**. **Runs** (Data Engineering group) lists runs of all jobs.

## The jobs list

The list shows each job with its recent runs, trigger and owner. Press `/` to jump to the filter box. You can filter by name or ID, by type (All, Jobs, Pipelines), by scope (Owned by me, Accessible by me, Favorites), by tag and by *Run as*. An **ETL pipeline** is a job with exactly one dbt task. The **Create** menu starts a Job, an ETL pipeline or an ingestion pipeline (see Data Ingestion).

## Tasks

A job has one or more tasks. Pick the type when you add a task:

| Type | What it does |
| --- | --- |
| Notebook | Runs a notebook of the workspace. |
| Python script | Runs a Python script. An uncaught exception or `sys.exit` with a non-zero code fails the task; `sys.exit(0)` ends it normally. |
| SQL query | Runs a SQL statement on an engine or warehouse. |
| Shell command | Runs a command on a host that you registered, over SSH. |
| dbt | Runs dbt commands on the project, see [dbt](/help/dbt). |
| Run Job | Starts another job of the workspace. |
| If/else condition | Evaluates a condition so downstream tasks follow the true or false branch. |
| Dashboard | Refreshes a published dashboard and notifies its subscribers. Email subscribers get a PDF snapshot of the dashboard (`attach_pdf`, on by default, and `pdf_pages`), see [Dashboard PDF snapshots](/help/dashboard-pdf). |
| For each | Runs one nested task once per input of a list, a few at a time. See [For each](#for-each). |

Each task has a key, an optional description, the tasks it **depends on**, a **retry policy** (see Retries below), a **timeout** in seconds (0 means none, not every type can be time limited) and a **Run if** rule that says when it runs relative to its upstream tasks: all succeeded, at least one succeeded, none failed, all done, at least one failed or all failed. Tasks are laid out on a canvas. Tasks can pass **task values** to later tasks (up to 48 KiB each), and the job can have **parameters** with default values that you override when you start a run.

### Dynamic values

Write `{{...}}` in a task's settings (SQL text, Python code, command, notebook parameters, if/else operands) and the run fills it in, as in Databricks:

| Reference | Value |
| --- | --- |
| `{{job.id}}`, `{{job.name}}`, `{{job.run_id}}` | The job and the run. |
| `{{job.repair_count}}` | How many times the run was repaired. |
| `{{job.parameters.<name>}}` | A job parameter, with the override of this run. |
| `{{job.start_time.<arg>}}`, `{{job.trigger.time.<arg>}}` | The UTC start time of the run, or the time the trigger fired rounded down to the minute. `<arg>` is `iso_date`, `iso_datetime`, `iso_weekday`, `is_weekday`, `year`, `month`, `day`, `hour`, `minute`, `second` or `timestamp_ms`. |
| `{{job.trigger.type}}` | `one_time` (Run now), `periodic` (schedule), `file_arrival`, `continuous` or `run_job_task`. |
| `{{task.name}}` | The key of the running task. |
| `{{tasks.<key>.values.<name>}}` | A task value set by an upstream task. |
| `{{tasks.<key>.result_state}}` | How an upstream task ended: `success`, `failed`, `excluded`, `canceled` or `upstream_failed`. |

A reference to a task value or result of a task that does not run before this one is refused when you save. `{{secrets/...}}` references work too, see [Secrets](/help/secrets). Databricks also has `{{tasks.<key>.output...}}`, `{{workspace.*}}` and the table, model and backfill references; those are not offered here.

An **if/else** task compares with `==` and `!=` as text (`12.0 == 12` is false) and with `>`, `>=`, `<` and `<=` as numbers, as Databricks does.

Jobs that contain dbt, Python, notebook or shell tasks need the `code.execute` permission to create, change or run, because the code runs on the server. A job with only SQL tasks needs `sql.execute`. A notebook task whose notebook has a `%sh` cell (or runs one with `%run`) also needs `shell.execute` for the account the job **runs as**: saving the job, changing its Run as account and running it are all refused with a message that names the permission, and a `%sh` added to the notebook later fails the next run the same way. Admin and Owner hold `shell.execute`; Editor does not.

## For each

A **For each** task loops a nested task over a list, as in Databricks. Add it from the task menu: it appears on the canvas as a box with the nested task inside it. Click the box to set its **Inputs** and **Concurrency** (how many iterations run at the same time, 1 to 100, default 1), click the inner task to choose what runs for every input. The nested task can be any task type except another For each or an if/else. Downstream tasks depend on the For each task, never on the nested task.

* **Inputs** is a JSON array as text (`["a", "b"]`, or objects such as `[{"table": "sales"}, {"table": "orders"}]`), or one reference to an array: `{{tasks.<key>.values.<name>}}` from an upstream task, or a job parameter `{{job.parameters.<name>}}`. The text is at most 5,000 characters, and a task value it points to at most 48 KB. A list longer than 1,000 is refused.
* In the nested task's settings, `{{input}}` is the whole value of the iteration (objects and lists as JSON text) and `{{input.<key>}}` is one field of an object (`{{input.a.b}}` goes deeper, a number picks from a list). A value that holds `{{` is refused at run time: an input is data, so it can never be read as a reference or name a secret.
* Each iteration is a task run of its own, with its retries, timeout, log and task values. The run detail shows the For each task with a table of its iterations (input, status, duration, attempt, error), a filter for failed ones, and each iteration's log.
* A later task reads what the iterations set with `{{tasks.<nested key>.values.<name>}}`: one JSON array with an entry per iteration in input order, `null` where an iteration did not set the value. Task values are kept as text, so `7` reads back as a number and text that is not JSON as a string.
* The task succeeds when every iteration succeeded. One failing iteration fails it after the others finished. **Repair** runs only the iterations that did not succeed. Cancel stops the running iterations and the ones still waiting.
* The retries of a For each task are those of its nested task. The task's own timeout stops the whole loop.

## Retries

A task that fails can run again. The **Retries** section of the task panel offers *Job default* (the task takes the job's default policy) or *Custom*:

| Setting | Meaning |
| --- | --- |
| Retries | Extra attempts after the first, 0 to 9. |
| Initial delay | Seconds to wait before the first retry, 0 to 3600. The default for a job task is 0: retry at once, as Databricks does when no interval is set. |
| Backoff | The delay is multiplied by this factor for each further retry: 1 keeps it fixed, 2 doubles it. |
| Maximum delay | No wait is longer than this, up to 3600 seconds (1 hour). |
| Jitter | On by default for a delay of more than 0. Each wait is randomly 25% shorter or longer than its nominal value (never above the maximum delay), so tasks that failed together do not retry together. |
| Retry on | *Every error* (default for a job task, as in Databricks) or *Temporary errors only*. |
| Retry on timeout | Whether an attempt that hit the task's timeout is tried again. Off by default, as in Databricks. |

The panel sums it up in words, for example *Retries up to 3 times, waiting 30s, 60s, 120s with jitter.*

With *Temporary errors only*, the errors that count as temporary are network failures and timeouts, HTTP 5xx and 429 answers, a busy warehouse lock, a warehouse or serverless worker that is starting and similar. Validation, permission, data policy (governance), syntax and schema errors are never retried when *Temporary errors only* is chosen, because trying again cannot change the answer. The error is recognised from its type and text, so an error nobody recognised is not retried either: choose *Every error* for tasks such as shell commands whose failures carry no such hint. A run that someone cancels is never retried, and a Cancel during a wait between attempts ends it at once.

The timeout of a task applies to each attempt on its own, and it also stops a running DuckDB statement. Cancel run interrupts a running statement the same way. *Advanced settings, Default retry policy* sets the retries and delays that tasks without their own setting take (a run keeps the policy the job had when it started). Tasks created before retry policies existed kept their retry count and retry at once on every error, as before.

The task's run detail lists every attempt with its start and end time, the wait before it, and its error. While a task waits for its next attempt the page shows when it will start.

Scheduled dashboard refreshes and scheduled queries are jobs, so their task or the job default sets their retries. Ingestion pipelines have their own policy of the same shape, see [Data ingestion](/help/ingestion#retries). Data quality suites, Delta maintenance and SQL alerts are not retried: their next scheduled run is the second chance.

## Triggers

Open **Schedules & Triggers** in the job's side panel. A job has at most one of these triggers:

* **Scheduled**: an interval picker (hourly, daily, weekly) or a cron expression, in a time zone you choose. The dialog shows the next run times. Schedules can be paused. The expression is either five-field Unix cron (`minute hour day-of-month month day-of-week`) or the six or seven field Quartz syntax Databricks uses (`second minute hour day-of-month month day-of-week [year]`, day-of-week 1 to 7 with 1 = Sunday, a `?` in one of the two day fields, and `L`, `W`, `#` such as `0 15 10 ? * 6L` for the last Friday). A schedule cannot fire more often than every 10 seconds. A local time that does not exist on a daylight saving change is skipped, and a time that happens twice fires once. A run that is late because the server was restarting still fires within 15 minutes; after that the slot is skipped and the next one is used.
* **File arrival**: watches a directory on this server. A run starts when new or changed files appear. Whoever saves the trigger must be able to read the folder: a volume needs READ VOLUME, any other server folder needs the code.execute permission, and the workspace's own storage cannot be watched. Files that exist when you save do not count. Use *Test trigger* to check the path. There is a minimum time between triggers and an optional wait.
* **Continuous**: a continuous job always has one active run. A new one starts when the previous ends, with a back-off after failures.

A **Git push trigger** starts the job when someone pushes to a branch of a Git folder. It needs a webhook on that Git folder, see the Webhooks tab of the Git folder.

Schedules, file arrival and Git triggers keep working while an environment is running. By default the launcher starts each environment with *Run schedulers continuously* on, because nothing fires in an environment that is stopped. See [Environments](/help/environments).

## Runs

Open a job and use the **Runs** tab, or open **Runs** in the navigation. Run detail shows each task with its status, duration, output and logs. From there you can:

* **Cancel** a running run. A task that is waiting between two attempts stops at once.
* **Repair** a failed run: only the tasks that did not succeed run again, and the finished ones keep their results. Repaired tasks start again at attempt 1.
* Start a new run with **Run now**, or with **Run now with different settings** to change parameters. A request can carry an `idempotency_token` (up to 64 characters): sending it again returns the run it started and starts nothing.

The run history keeps finished runs for 60 days, as Databricks does; older runs are removed once an hour.

A task log is kept up to 5 million characters; after that the log ends with a note that it was truncated. The log pane shows the most recent 500,000 characters of a long log, and **Copy log** copies what it shows.

*Maximum concurrent runs* (Advanced settings, 1 to 10, default 1) limits parallel runs. A run that starts while the limit is reached is skipped and recorded as skipped. *Timeout* (Advanced settings) stops a run that is still going after that many seconds and fails it as timed out; 0 means no limit.

## Notifications

Under **Job notifications** you add destinations and choose the events: **Start**, **Success** and **Failure**. Destinations (email, chat webhooks and many other services) are configured under Settings, Notifications. Every delivery attempt is kept in the delivery log. Events such as `job.failed` also reach people through the channels they chose under Settings, User, Notifications.

## Who runs what

A job **runs as** one account. By default that is whoever started the run: a run you start with Run now runs as you, and runs that nobody started (schedules, file arrival, Git triggers) run as the job's owner. Set **Run as** on the job (the pencil next to it in the job details) to a user or a **service principal** and every run of the job acts as that account, whoever starts it and also for schedules and triggers, as in Databricks. Its SQL, Python, notebook and nested job tasks then act as that account, so its table grants, data policies, secrets and object access lists decide what the run can touch, and the audit trail names it. The run detail shows *Run as* and, when it is someone else, *Started by*.

Who may set it, as in Databricks: you need Can manage on the job, and the account must be yourself, a service principal you hold **Can use** on (the Service Principal User role, granted by an administrator under Settings, Identity and access, Service principals, *Who can run jobs as this*) or, for a workspace administrator, anyone. The account must be able to run what the job holds, and its rights are checked again when each run starts: a run fails with a message naming the account when it has since lost them or been deactivated, and it never falls back to the person who started it. With the permission of the Run as account, a person who may only run the job can use data they cannot read themselves, so give Can manage run on such a job with care.

Without Run as, the person who started a run still brings their limits: a run started with a token that cannot write SQL cannot change tables either (dbt commands use the dbt command line, which data policies do not cover, see [Governance](/help/governance)). With sign-in on, if the owner's account is later disabled, a run that nobody started fails with that message instead of running as someone else.

## Who can see and change a job

Every job has an access list (**Manage access** in the job's menu) with the Databricks levels **Can view**, **Can manage run** and **Can manage**; the creator is the **owner** (Is owner). A job nobody has shared is the owner's: in the default private workspace mode only its owner and administrators see it, its runs, logs and output, and nobody else finds it in a list, in Discover or in the Jobs API (a person who may not see a job gets "not found", as for one that does not exist). If a workspace administrator has set the workspace setting **Who sees workspace items** to open, everyone whose role allows it sees the job read only (Can view): its name, schedule and the status, timings and errors of its runs, and nothing to run, cancel or open. Once someone is added to the list, only the people and groups on it, the owner and administrators can reach the job. A deny rule on the job beats every grant. A job that existed before this rule is private to its owner from the first request after the upgrade; share it again with the people who must run it.

People with Can view or Can manage run, who cannot manage the job, get a **redacted copy** instead of an error, because task settings and parameter values can hold credentials and task output can hold query results:

* The job (`GET /api/jobs/{id}`, and each job in the list) comes back with empty task settings and blank parameter defaults. `can_manage` is `false`.
* A run (`GET /api/jobs/runs/{id}`, each run in `GET /api/jobs/runs`, and the run that **Run now** starts) comes back with `redacted: true`, empty task settings, no task output and blank parameter values. Names, schedules, statuses, timings, attempts and error messages stay visible.
* Task logs, and the output of tasks, are for people with Can manage run or more (Databricks: logs of a job run need CAN MANAGE RUN). Can view sees status, timings, attempts and error messages only.
* The web app shows the notice "Some values are hidden because you can view this job but not manage it. Ask an owner or admin for Manage access." on the job and on the run.

Only the owner, administrators and people with Can manage can edit or delete a job, delete its runs and test its notifications. People with Can manage run can also run, cancel and repair, and the person who started a run can cancel it. A workspace administrator can **hand a job to someone else** (`POST /api/jobs/{id}/owner`): the new owner must be an active person who may run what the job holds, and scheduled and triggered runs then act as them. Stars (favorites) belong to each person. A read-only role (Viewer) sees the lists, and Create, Run now, Clone and Delete are disabled. See the [security guide](/help/security-guide).

## Saving without changes, and the history of a job

Saving a job whose settings have not changed does nothing: no write, no new "last changed" time, no `job.update` row in the audit log and no change to when a schedule fires next (a due run is not pushed back). This holds in the web app, in the Jobs API (`update`, `reset`) and for dashboard schedules. Moving a task on the canvas is still saved, but it is not a change of the job.

Every real change is kept as a version you can query in SQL, on the DuckDB engine, as in Databricks:

* `system.lakeflow.jobs` has one row per version of a job: name, description, creator, Run as, tags, trigger (`CRON`, `CONTINUOUS` or `FILE_ARRIVAL`, as `trigger` and `triggers`), `paused`, `timeout_seconds`, `create_time`, `change_time` and `delete_time`. A change of the settings, of any task, of the owner or of Run as is a new row.
* `system.lakeflow.job_tasks` has one row per version of a task: `task_key`, `depends_on_keys`, `timeout_seconds`, `change_time`, `delete_time`, and `task_type`. A task that did not change adds no row.
* A deleted job, and a removed task, is a new row with `delete_time` set. Take the newest row per job (or per job and task) by `change_time`, then drop the rows with a `delete_time`, to get what exists now.

```sql
SELECT job_id, name, change_time
FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY workspace_id, job_id ORDER BY change_time DESC) AS rn FROM system.lakeflow.jobs)
WHERE rn = 1 AND delete_time IS NULL;
```

Anyone who can read the catalog can query the tables and sees the jobs they may see (Can view for `jobs`, Can manage for `job_tasks`); the rows of a deleted job are for its last owner and administrators. Rows are kept for 365 days, and the newest row of every job and task is kept longer. See [SQL editor](/help/sql-editor).

## Compute for tasks

Tasks run on the workspace's own process unless you choose another place under *Run on*: a registered host, or a serverless pool. Compute policies can restrict the hosts that tasks may use, see [Governance](/help/governance).

## Schedule a query

You can also create a job from the SQL editor: the **Schedule** button builds a job with one SQL task from the current query. See [SQL editor](/help/sql-editor).


## Libraries for Python and notebook tasks

A Python or notebook task that runs on this server can list `libraries` (the Databricks shape) that are installed before the task's Python starts:

```json
{"task_key": "etl", "type": "python", "config": {"code": "...", "libraries": [
  {"pypi": {"package": "requests==2.32.3"}},
  {"requirements": "/Workspace/Shared/etl/requirements.txt"},
  {"whl": "/Workspace/Shared/etl/etl_tools-1.0-py3-none-any.whl"}]}}
```

In the Databricks Jobs API the field sits next to the task body (`"libraries": [...]` beside `notebook_task`). In the task editor it is the Libraries box: one library per line (a package, `-r <workspace path>`, or the path of a wheel). The workspace files are read as the account the job runs as. The install is logged at the top of the task log; a second run with the same libraries reuses the cached environment and runs no pip. If the install fails the task fails at once with the reason ("Libraries could not be installed: ..."), and the script or notebook never runs. The administrator's package policy is checked when you save the job and again when it runs. `jar`, `egg`, `maven` and `cran` libraries, and libraries on tasks that run on a remote host or serverless pool, are refused. A job notebook's own `%pip` cells work too (see Notebooks).
