# Data quality

The **Data Quality** page (navigation, Data Engineering group) helps you find out early when a table stops being what its readers expect. It has six tabs: **Checks**, **Contracts**, **Anomalies**, **Sensitive data**, **Erasure** and **Delta maintenance**. Everything runs through the governed SQL engine, so row filters and column masks apply to whoever runs a check, and stored results hold counts and aggregates, never cell values (the one exception is a data profile, which keeps the count of each value of a column whose values repeat, such as a status or a country; see Data profiling).

dbt tests are separate: they live in your dbt project and show up on the Quality tab of a table in the [catalog](/help/catalog).

## Checks (expectation suites)

A **suite** is a named set of expectations for one table, evaluated with [Great Expectations](https://greatexpectations.io/). Create one for a table, add expectations, and run it on demand, on a schedule, or as a task in a [job](/help/jobs).

**Expectation types**

| Type | Judges |
| --- | --- |
| `not_null`, `unique` | Each row (a column is needed). |
| `between`, `in_set`, `regex`, `length_between`, `mean_between` | Values of one column against bounds, a list (up to 200 values), a pattern (up to 300 characters, RE2 syntax: no lookahead, lookbehind or backreferences; it passes when the value contains a match) or a length. |
| `row_count_between` | The table as a whole. |
| `freshness` | How recent the newest timestamp is. |
| `custom_sql` | Your own SQL predicate (needs the `sql.execute` permission to add or change). |

Each expectation has a **severity** (error or warning), an optional description, and, for row level checks, `mostly` (the share of rows that must pass). Row level checks run on one governed sample of the table (100,000 rows by default, at most 500,000, set per suite with *sample rows*). Table level checks are measured on the whole table with aggregate SQL.

The page can **propose expectations** from a profile of the table (counts, distinct values, ranges, patterns and short value lists) so you can tick the ones that describe your data. Proposals are shown to you only. Nothing is stored until you save a suite.

**Runs and schedules.** Set a cron expression and a time zone, pause the schedule, and choose whether a failure sends a notification (`quality.failed`, shown in the bell and delivered through the channels you chose under Settings, User, Notifications). A run executes as you when you start it, as the suite's owner when it is scheduled, and as the run-as account in a job. A run shows the result per expectation, trends over time and a **failure drill-down** with the rows that break a row level expectation.

**As a job task.** The **quality** task type runs a suite as a gate. The task fails when the suite fails, so tasks that depend on it are skipped. You can choose whether warnings count. See [Jobs](/help/jobs).

Permissions: reading needs `catalog.read` and at least BROWSE on the table; a person with BROWSE only sees each check's verdict, never the counts or the parameters (allowed values, patterns, SQL), which need SELECT and no row filter or column mask on the table. Creating a suite needs `catalog.write` and MODIFY on the table. Changing or deleting one is for its owner, an administrator or someone who manages the table (a scheduled suite runs as its owner, and a SQL check can read any table). Running needs `catalog.write` and SELECT.

**Whole table only.** What a run stores is shown to everyone who may read the table, so it must be measured on the whole table. A run by, or as, an account that a row filter or column mask applies to on that table is refused; a scheduled run records an error run that says why, and a job's quality task fails with the same reason. A job that runs as an account that may not read the table fails without naming the suite or the table.

## Contracts

A **data contract** describes what a table promises its readers: ordered columns (name, type, nullable), expectations, a freshness SLA and an owner. There is one contract per table, with a status of draft, active or deprecated.

* **Versions.** Every content change is an immutable version with a semantic version number. Removing a column or an expectation, a non-widening type change, flipping nullability and removing or loosening the freshness SLA is a *major* change. Adding a column or an expectation, a widening type change and tightening the SLA is *minor*. Descriptions, owner, status, schedule, consumers and notes are *patch*.
* **Drift.** A check compares the live table with the contract and classifies each difference. A removed column, a missing table, a nullability change, a non-widening type change, an exceeded freshness SLA or a failing `error` expectation is *breaking*. A widening type change, a new column or a failing `warn` expectation is *drift*. A column order change is *info*.
* **Consumers.** The contract lists the assets that read the table, found through lineage up to three steps downstream.
* **Schedule.** Contracts are checked on a schedule (daily at 06:00 by default) as the table's owner. A broken contract raises the `contract.broken` notification to the table's owner. A check that could not run (the table was dropped, a data policy limits the owner) is recorded as a breaking result with the reason. Creating, changing or deleting a contract needs MANAGE on the table; allowed values and SQL of its checks are shown only to people who can read the table. A manual or CI check by an account a row filter or column mask applies to is refused.
* **Propose.** The page can draft a contract from the live table.
* **CI check.** `POST /api/contracts/check` takes a proposed schema and expectations and reports how they differ from the contract, with a fail-on level of *breaking*, *drift* or *any*, so a deployment pipeline can stop before it breaks readers. Call it with an API token.

## Anomalies

An **anomaly monitor** collects metrics of a table on a schedule and flags points that look unusual. Metrics are `row_count`, `size_bytes`, `file_count`, `freshness_seconds`, and per column `null_rate`, `distinct`, `min`, `max` and `mean`. All statistics come from one aggregate statement through the governed engine. File counts and the last commit time are read from Delta metadata. Databricks asks for MANAGE to turn monitoring on, so creating a monitor needs `catalog.write` and MANAGE on the table; its owner, an administrator or anyone who manages the table can change it. There is one monitor per table. A collection runs as the monitor's owner, also for "collect now", and is refused while a row filter or column mask applies to that owner (the series is shown to everyone who may read the table, so it must be measured on the whole table); the monitor then shows the reason.

Scoring uses [PyOD](https://pyod.readthedocs.io/). Only the newest point is judged, against the metric's trusted history: points that were flagged never train the model, so one spike cannot poison it, and a new level that lasts long enough becomes the baseline. You can **acknowledge** an anomaly, **mute** a metric for some hours or until you lift it (anomalies are still recorded but raise no notification), collect now, and look at the series. A detection raises the `anomaly.detected` notification to the owner.

Numbers derived from table data (observed and expected values, the series) are shown only to people with SELECT on the table and no row filter or column mask on it; everyone who may browse the table sees that an anomaly exists. This follows Databricks, where the health of a table needs SELECT or BROWSE and the quality details need SELECT.

## Data profiling

A **data profile** measures every column of a table each time it runs, so you can see what the data looks like and how it changes between runs. It is the **Profile** tab of a table in the [catalog](/help/catalog), next to Insights and Quality. Databricks calls it data profiling and keeps its output in a profile metrics table and a drift metrics table; here both live in the application and are shown on the tab.

* **Snapshot** measures the whole table at the time of the run. **Time series** measures the last complete window of a date or timestamp column (5 or 30 minutes, 1 hour, 1 day, 1 week, 1 month or 1 year, in UTC), so a daily profile measures yesterday. Times without a time zone are read as UTC. Databricks computes every window of the last 30 days on the first refresh and can slice by expressions; this measures one window per run and does not slice, use a baseline table, take custom metrics or profile inference tables.
* **What a run measures**, per column: the number of non-null values, null count and share, distinct count, and for numbers the minimum, maximum, mean, standard deviation and a histogram of 10 bins; for dates the minimum and maximum. A column whose values repeat (at most 50 distinct values, each used twice or more on average) also keeps the count of each value, and the tab shows the top 5. A column of identifiers, where every value is different, keeps no value.
* **Limits of a run.** A table or window larger than the *most rows to read* setting (1,000 to 500,000, default 100,000) is sampled (a random sample on DuckDB, the first rows on the other engines), and the run says that it sampled and how many rows it read. Every statement of a run shares a budget of 10 minutes: a statement that is still running when it ends is interrupted and the run is recorded as failed, so one slow table cannot hold the scheduler. One run of a table at a time (a second click while one runs answers 409).
* **Schedule.** Optional, with the same cron syntax as jobs and a time zone. A schedule must leave at least 5 minutes between runs (see Scheduling below). A slot runs once however many times it fires, and a slot that was missed because the server was down is skipped.
* **Drift** is the difference between a run and the successful run before it with the same type, timestamp column and window size: the change in row count, null share, mean and distinct count of each column, the population stability index (PSI) and the Jensen-Shannon distance of its values. A column with few distinct values is compared value by value; a number is compared on its histogram, spread onto 10 equal bins over the two ranges, so that value is approximate. PSI under 0.1 is stable, 0.1 to 0.2 a moderate change and 0.2 or more a significant change, the bands Databricks documents. The first run of a kind has nothing to compare with.

**Permissions.** Setting up, running or deleting a profile needs `catalog.write` and MANAGE on the table. Reading the settings and the figures needs SELECT, and the figures are withheld from a person a row filter or column mask applies to: they describe the whole table. Everyone who may browse the table sees that a profile exists and how its last run ended, nothing more. Deleting a profile removes its settings, runs, measurements and drift; the table is not touched. Renaming a table keeps its profile, dropping it removes it.

**Whole table only.** A run, scheduled or started with Run now, is made as the table's owner, so the history is never fed by two different views of the table. A row filter that applies to that account refuses the run (a scheduled run records a *refused* run that says why), because the counts would be those of the rows that account may see. A column a mask applies to that account is recorded as *masked* with no figure, and every other column and the row count are still the whole table's. A column tagged `pii.*` keeps its counts and no value, range or histogram. A view over a table a policy limits for that account is refused too. Stored values are never more than a count of a value that repeats, a range, a mean or a histogram.

## Sensitive data and erasure

**Sensitive data** scans text columns for personal data with [Presidio](https://microsoft.github.io/presidio/) and records, per column, the entity types found, how many sampled values contained them and the confidence. The sampled text and the detected text are never stored, logged or returned. A scan runs as the person who started it (or the table owner for scheduled rescans) and needs SELECT; it is refused while a row filter or column mask applies to that account, because a scan of a masked view would be stored as what the table holds. Everyone who may browse the table sees which columns are classified; the counts and confidences need SELECT and no policy. A schedule runs as the table's owner, so setting one needs MANAGE on the table. **Apply** writes `pii.<entity>` tags on the columns you accept (keeping their existing tags) and needs what the catalog's own tag route needs: APPLY TAG or MANAGE on the table. Databricks names its classification tags `class.<name>` (for example `class.email_address`); the tags here are `pii.<entity>`.

**Erasure** forgets a data subject: it finds rows that hold an identifier (an email address, a customer number) in the columns you mapped, shows how many rows match, deletes or nulls them, and stores a **certificate**.

* The identifier is only ever sent in the body of a request. It is never put in a URL, a log line, an audit row, a notification, an error message or a stored record. Statements are shown with the placeholder `<identifier>`, and the certificate keeps a salted digest, not the text.
* Plans and previews (counts only) need `catalog.write` and MODIFY on the table. Executing needs the **`pii.erase`** permission, the confirmation text `ERASE` and a reason. It is audited. Repeating an erasure that already removed every matching row changes nothing and issues no second certificate.
* A table that a row filter or column mask applies to you on is refused, because the counts would be the counts of what you may see rather than what the table holds.
* You can **verify** an identifier against the certificates (the answer says how many certificates it compared; give a certificate id to check an older one beyond the newest 200) and download certificates. A certificate, its download and its purge are shown only for tables you may browse; a certificate whose tables you cannot see does not exist for you. Delta tables are changed through Delta commits, so older table versions still hold the identifier. **Purge** on a certificate runs `VACUUM` with retention 0 on every Delta table the certificate erased from, so those versions go away too. It ends time travel and restore for those tables and can break a read or write running at that moment, so it asks for its own confirmation text.

## Delta maintenance

**Delta maintenance** keeps one policy per Delta table for scheduled `OPTIMIZE`, `VACUUM` and checkpoints, with manual runs and a history of runs. It works on DuckDB and Unity Catalog tables.

Safety rules:

* The `VACUUM` retention can never be below 168 hours (the Delta default).
* A `VACUUM` that deletes needs a successful dry run of the same table with the same retention, finished after the policy was last changed and within a number of days that you set. Without that evidence a scheduled run is itself a dry run and deletes nothing, and a manual real run is refused. You can switch *dry run first* off per policy.
* One run per table at a time. A run that finds the table busy is recorded as skipped.
* Results hold counts and byte totals only, never file names or values.

## EXPLAIN plans

The plan viewer shows the `EXPLAIN` plan, or the profile of a run, of one read-only query as a single tree. The statement that is explained is the one that your data policies produce, so filters and masks appear in the plan the way they would at run time. It is read-only, takes the warehouse lock and timeouts like any other statement, and stores nothing.

## Scheduling and notifications

One scheduler thread drives every scheduled data quality task: suites, anomaly collection, rescans of sensitive data, Delta maintenance and data profiles. It runs each task as the owner of the object, on a small worker pool, using the same cron syntax as jobs. A schedule that is switched on must leave at least 5 minutes between two runs; a schedule that is paused, switched off or belongs to a contract that is not active is only checked for syntax, so an older schedule can always be switched off. Profile runs share a 10 minute budget and are interrupted when it ends. Events:

| Event | Sent when |
| --- | --- |
| `quality.failed` | A suite on a table you own fails. |
| `contract.broken` | A table you own no longer matches its contract. |
| `anomaly.detected` | A monitored metric of a table you own moves outside its usual range. |

Choose how each event reaches you under Settings, User, Notifications.

## Availability

Data quality is new and its pages were still being finished when this page was written. The checks, contracts, anomaly monitors, data profiles, sensitive data scans, erasure, maintenance policies and the plan viewer are served by the API (`/api/quality`, `/api/contracts`, `/api/anomalies`, `/api/profiling`, `/api/pii`, `/api/maintenance`, `/api/explain`). If a tab described here is missing in your installation, that part of the interface has not been added yet.
