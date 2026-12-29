---
title: Jobs and pipelines
section: Create jobs
summary: Understand tasks, dependencies and runs, and tour the Jobs & Pipelines page.
minutes: 6
quiz:
  - question: "Which task types can a job contain?"
    choices:
      - "dbt command and SQL statement"
      - "Python script and shell command"
      - "Notebook and dashboard refresh"
      - "Only SQL statement"
    answer: [0]
    explanation: "A task is either a dbt command (build, run, test, seed and so on) or a SQL statement run on one of the configured engines."
  - question: "What is an ETL pipeline in this app?"
    choices:
      - "A job with many parallel Python tasks"
      - "A job made of exactly one dbt task, usually run on a schedule"
      - "A saved query"
      - "A dashboard dataset"
    answer: [1]
    explanation: "A pipeline is a single dbt task, which is why the editor does not offer to add more tasks."
  - question: "What happens when you click Run now on a job?"
    choices:
      - "The schedule is paused"
      - "Nothing, jobs only run on a schedule"
      - "A new run starts, with one task run per task, and you can follow it on its run page"
      - "The job is deleted"
    answer: [2]
    explanation: "Run now creates a run, the run executes the tasks in dependency order and records a status and log for each task."
---
A **job** is a set of **tasks** that run in order. Each task is one of two types:

- **dbt command**: run `build`, `run`, `test`, `seed`, `compile`, `source freshness`, `docs generate` or `parse`, optionally on a selection of models.
- **SQL statement**: run a SQL statement on an engine such as DuckDB.

Tasks can **depend on** other tasks. A task starts only after everything it depends on succeeded, so you can build a chain such as *check the source, build the models, summarise the result*.

Each time a job starts it creates a **run**. A run has a status and one **task run** per task, each with its own status, duration and log.

An **ETL pipeline** is a job with exactly one dbt task. Use it for the common case of running your dbt project on a schedule.

## The Jobs & Pipelines page

Click **Jobs & Pipelines** in the sidebar.

- At the top, **Create new** offers an **ETL pipeline** card and a **Job** card.
- A filter box finds jobs by name or ID. Buttons narrow the list to **Jobs** or **Pipelines**, to jobs **Owned by me**, to **Favorites**, and by tag or run as.
- The table shows each job's name, type, tags, who it runs as, its trigger (Manual or Scheduled with the cron expression) and small colored squares for its last five runs. Hover a square for the run's status and age.
- **Run now** starts a run from the list. **Delete** removes the job and its run history.
- The **Runs** tab shows the runs of every job with a chart, filters for status, dates and run ID.

## Statuses you will see

| Status | Meaning |
| --- | --- |
| Pending | Created, not started |
| Running | A task is executing |
| Succeeded | Every task succeeded |
| Failed | A task failed after its retries |
| Canceled | Someone clicked Cancel run |
| Skipped | Not run, because an upstream task failed or the job hit its concurrent run limit |

In the next lessons you will build a three task job, run it and schedule it.
