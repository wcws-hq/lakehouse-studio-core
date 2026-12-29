---
title: Create a job
section: Create jobs
summary: Build a three task job with a SQL check, a dbt build and a summary query, wired together with dependencies.
minutes: 12
quiz:
  - question: "What is a task key?"
    choices:
      - "The SQL statement of the task"
      - "A schedule"
      - "A password for the task"
      - "A unique name inside the job, made of letters, digits, underscore, dash or dot, that other tasks use to depend on it"
    answer: [3]
    explanation: "Task keys identify tasks within a job. They must be unique and match 1 to 100 characters from letters, digits, _, - and ."
  - question: "Task B depends on task A. What does that guarantee?"
    choices:
      - "B starts only after A succeeded, and is skipped if A failed"
      - "A and B run at the same time"
      - "B runs before A"
      - "A is retried forever"
    answer: [0]
    explanation: "Dependencies set the order. If an upstream task fails the downstream tasks do not run and are marked as skipped."
  - question: "The editor refuses to save a job. Which of these would cause that? Select all that apply."
    choices:
      - "A SQL task with an empty statement"
      - "Two tasks with the same task key"
      - "A task that depends on itself or creates a cycle"
      - "A job with a description"
    answer: [0, 1, 2]
    explanation: "Empty statements, duplicate task keys and dependency cycles are rejected. A description is optional."
---
You will build a job called `Refresh sales data` with three tasks:

1. `check_source`: a SQL task that counts the completed orders.
2. `build_marts`: a dbt task that builds the mart models. It depends on `check_source`.
3. `summarize`: a SQL task that reads the result. It depends on `build_marts`.

## Open the editor

1. Click **Jobs & Pipelines** in the sidebar, then **Create** in the top right and choose **Job**. You can also click the **Job** card under **Create new**.
2. Type the name `Refresh sales data` in the box at the top.
3. The page opens with one task already there: a dbt `build` task called `dbt_task`. You will use it as the middle task.

## Task 2 first: the dbt task

1. With `dbt_task` selected, change **Task key** to `build_marts`.
2. Leave **Command** on `dbt build`.
3. In **Select** enter `tag:marts`. The project tags its mart models with `marts`, so this builds `customer_orders` and `revenue_by_region` and runs their tests.

**Full refresh**, **Vars** and **Threads** are optional and work like the dbt Run dialog.

## Task 1: a SQL check

1. Click **Add task** and choose **SQL statement**. A task called `sql_task` appears.
2. Change its **Task key** to `check_source`.
3. Leave **Engine** on **Default engine** and set the **SQL statement** to:

```sql run
select count(*) as completed_orders, round(sum(amount), 2) as revenue
from raw_orders
where status = 'completed'
```

4. Select `build_marts` again and, under **Depends on**, choose `check_source`.

## Task 3: a SQL summary

1. Click **Add task**, choose **SQL statement** and set the key to `summarize`.
2. Under **Depends on** choose `build_marts`.
3. Use this statement:

```sql run
select region, customers, completed_orders, revenue
from revenue_by_region
order by revenue desc
```

The graph above the settings now shows three connected boxes: `check_source`, `build_marts` and `summarize`. Click a box to edit that task.

## Job settings

Below the tasks the form has:

- **Description** for notes.
- **Max concurrent runs** (1 to 10): how many runs of this job can be active at once. A run that would exceed the limit is skipped.
- **Tags** for finding the job later.
- **Schedule & trigger**: Manual or Scheduled. Leave it Manual for now.

## Save

Click **Create**. The app validates the job and opens its page. If something is wrong, such as an empty SQL statement, a message explains what to fix.

## What the job page shows

The job page has three tabs: **Tasks** (the editor again, with **Save changes** and **Discard**), **Runs** and **Settings**. The header has **Run now** and **Delete**.
