---
title: Run it and read the logs
section: Run and schedule
summary: Start a run, follow its tasks on the run page and find the logs, results and dbt details.
minutes: 9
quiz:
  - question: "Where do you read what a SQL task printed?"
    choices:
      - "In the Catalog"
      - "In the task output panel on the run page, which streams the log while the task runs"
      - "Only in the server terminal"
      - "On the Alerts page"
    answer: [1]
    explanation: "The run page shows a task table and, for the selected task, its live log. SQL tasks log the statement and the first rows of the result."
  - question: "A dbt task finished. Where do you see the status of each model it built?"
    choices:
      - "In query history only"
      - "On the Compute page"
      - "In the dbt results section of the task, with a link to open the run in the dbt page"
      - "Nowhere"
    answer: [2]
    explanation: "dbt tasks create a dbt run. The task output shows its node results and links to the dbt Runs tab."
  - question: "The job already has an active run and its Max concurrent runs is 1. You click Run now again. What happens?"
    choices:
      - "The first run is cancelled"
      - "The job is deleted"
      - "A second run starts in parallel"
      - "The app tells you the job already has an active run"
    answer: [3]
    explanation: "The concurrency limit protects the warehouse. A scheduled run that hits the limit is recorded as skipped."
---
## Start a run

1. Open the job and click **Run now**, or click **Run now** in the jobs list.
2. The app opens the **run page** for the new run, `Run #N`, with a status badge.

If the job already has as many active runs as its **Max concurrent runs**, the app reports that instead of starting another one.

## The run page

- A **graph** of the tasks, colored by status. Click a box to select that task.
- A **table** with one row per task: key, type, status, attempt, start time, duration and any error.
- The **task output** for the selected task.
- Buttons: **Cancel run** while the run is active, **Repair run** after a failure or cancellation, and **Delete**.

Tasks run in dependency order. While `check_source` runs, the other two are pending. When it succeeds `build_marts` starts, and so on.

## Reading a SQL task log

The log of a SQL task starts with the engine and the statement. When the statement returns rows, it prints how many and a table of the first rows with the time it took:

```
Running on engine 'duckdb':
select count(*) as completed_orders ...

1 rows returned in 0.02s
completed_orders  revenue
----------------  -------
25                2372.61
```

You can compare with a direct query:

```sql run
select count(*) as completed_orders, round(sum(amount), 2) as revenue
from raw_orders
where status = 'completed'
```

## Reading a dbt task

A dbt task streams the dbt output as a log. When it finishes, the panel shows a **dbt results** section: the command, how many nodes ran and a table of results. **Open in dbt** takes you to the run on the dbt page, where the same run is listed with the origin `job`.

Models built by the task appear with their latest status in the dbt project tree, and you can check that the marts exist:

```sql run
select table_name, table_type
from information_schema.tables
where table_schema = 'main' and table_name in ('customer_orders', 'revenue_by_region')
order by table_name
```

## All runs

The **Runs** tab of the Jobs & Pipelines page lists runs from every job. Filter by name, type, status, start and end dates or run ID. A chart above the table shows run counts over time.

A successful job run unlocks the **Job Runner** achievement, and a successful pipeline run unlocks **Pipeline Starter**.
