---
title: Failures, retries and repair
section: Recover
summary: Handle a failing task with retries, read the error and use Repair run to continue without redoing finished work.
minutes: 10
quiz:
  - question: "Task C depends on task B, and B fails. What status does C get?"
    choices:
      - "Skipped, because an upstream task did not succeed"
      - "Pending forever"
      - "Succeeded"
      - "Failed"
    answer: [0]
    explanation: "A task whose dependency did not succeed is not run. It is marked Skipped with a message naming the upstream task."
  - question: "What does Repair run do?"
    choices:
      - "Starts a brand new run of every task"
      - "Re-runs only the tasks that did not succeed and keeps the results of the ones that did"
      - "Deletes the failed run"
      - "Edits the SQL for you"
    answer: [1]
    explanation: "Repair reuses the same run. Succeeded tasks stay as they are, which saves time on expensive early steps."
  - question: "A SQL task sometimes fails because the warehouse is briefly busy. What setting helps?"
    choices:
      - "Tags"
      - "Pause schedule"
      - "Retries on the task"
      - "Max concurrent runs of 10"
    answer: [2]
    explanation: "A task can retry up to 9 times, waiting longer between attempts if you ask for it. Each attempt is listed in the run detail, and the task fails only after the last attempt fails."
---
Things go wrong: a typo in SQL, a missing table, a test that fails. This lesson shows how a run reports it and how to recover.

## Make a task fail on purpose

The statement below has a typo. It is shown as a plain block rather than a runnable one, because it is meant to fail:

```
select count(*) from raw_ordrs
```

1. Open the job from the last lessons and select the `summarize` task.
2. Replace its statement with the one above and click **Save changes**.
3. Click **Run now**.

## Read the failure

On the run page:

- `check_source` and `build_marts` show **Succeeded**.
- `summarize` shows **Failed**, and its row shows the error in red, for example that the table `raw_ordrs` does not exist.
- The run status is **Failed**, with a message that names the failing task.
- The task log contains `Error:` with the full database message.

If a task in the middle fails, every task that depends on it is marked **Skipped** and its message says which upstream task did not succeed.

## Retries

Each task has a **Retries** section: use the job's default, or choose a custom number of retries (0 to 9), how long to wait before the first retry, how fast the wait grows, and whether to add a little random jitter. With retries the task runs again after a failure, and the run detail lists every attempt with its error and the wait before it. The run only fails once the last attempt fails. By default only temporary errors are retried, such as a briefly busy warehouse or a network timeout. A typo, a missing table or a permission error is not retried, because trying again cannot fix it. Choose *Every error* if you want all failures retried.

## Fix the problem and repair

1. Open the job, change the statement back to the correct query and click **Save changes**:

```sql run
select region, customers, completed_orders, revenue
from revenue_by_region
order by revenue desc
```

2. Open the failed run from the **Runs** tab and click **Repair run**.

Repair re-runs only what did not succeed, using the current job definition. The earlier `check_source` and `build_marts` results are kept, so the expensive dbt build does not run again. The same run page updates and ends as **Succeeded**.

## Cancel and delete

- **Cancel run** is available while a run is active. A running dbt command is stopped, and pending tasks are marked as cancelled.
- **Delete** removes a finished run and its logs. An active run must be cancelled first.
- A job cannot be deleted while one of its runs is active.

## Where to look when a run fails

1. The red error text on the failed task row.
2. The log of that task.
3. For a dbt task, the **dbt results** table and **Open in dbt** for the full run and node messages.
4. **Query History** for SQL tasks you can reproduce by hand.

## You finished the jobs course

You can create jobs from SQL and dbt tasks, run and schedule them and recover from failures. Continue with **Explore the catalog** to see the tables your jobs produce.
