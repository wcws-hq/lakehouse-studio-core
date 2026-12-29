---
title: Run dbt from the app
section: Run and explore
summary: Use the Run dbt dialog, node selectors and the Runs tab to build, test and inspect your project.
minutes: 12
quiz:
  - question: "What does dbt build do?"
    choices:
      - "Runs seeds, models and tests together in dependency order, stopping downstream work when something upstream fails"
      - "Only compiles SQL without running it"
      - "Deletes all tables and rebuilds them"
      - "Only loads seeds"
    answer: [0]
    explanation: "build combines seed, run and test in one pass, so a failing test on a staging model prevents the marts that depend on it from being built from bad data."
  - question: "Which selector runs the model customer_orders and everything it depends on?"
    choices:
      - "customer_orders+"
      - "+customer_orders"
      - "tag:customer_orders"
      - "@customer_orders"
    answer: [1]
    explanation: "A plus sign before the name adds its parents (upstream). A plus after the name adds its children (downstream)."
  - question: "You want to see the SQL dbt generates for stg_orders with min_order_amount set to 20, without changing any table. Which command do you use?"
    choices:
      - "dbt run with no selection"
      - "dbt source freshness"
      - "dbt compile with select stg_orders and vars {min_order_amount: 20}"
      - "dbt seed with full refresh"
    answer: [2]
    explanation: "compile renders the Jinja into SQL without executing the models. The result is available in the run log."
  - question: "Where do you watch the live output of a dbt run and the status of each node?"
    choices:
      - "On the Alerts page"
      - "On the Compute page"
      - "In Query History"
      - "On the Runs tab of the dbt page"
    answer: [3]
    explanation: "The Runs tab shows each run with a streaming Log tab and a Nodes tab listing every resource with its status."
---
You do not need a terminal. The **dbt Project** page can run every dbt command and streams the output while it runs.

## Start a run

1. Open **dbt Project** and click **Run dbt...** in the top right.
2. Choose a **Command**: `build`, `run`, `test`, `seed`, `compile`, `source freshness`, `docs generate` or `parse`.
3. Optionally narrow the run with **Select** and **Exclude**.
4. The grey box under the form shows the exact command line that will run.
5. Click **Run**. The page switches to the **Runs** tab.

You can also start a run from a single resource: open a model on the **Project** tab and use its **Run...**, **Build...** or **Test...** buttons. They fill in the selector for you.

## Node selection

The **Select** field uses dbt's selector syntax:

| Selector | Runs |
| --- | --- |
| `customer_orders` | Only that model |
| `+customer_orders` | The model and everything it depends on (upstream) |
| `customer_orders+` | The model and everything built from it (downstream) |
| `tag:staging` | Every resource with the tag `staging` |
| `source:raw.orders` | The source `raw.orders`, useful for freshness |

In a resource dialog, the **Include upstream** and **Include downstream** checkboxes add the plus signs for you.

## Other options

- **Full refresh** rebuilds incremental models and reloads seeds from scratch. This project has no incremental models, so it matters most for `seed`.
- **Vars** is a YAML or JSON mapping that overrides project variables, for example `{min_order_amount: 20}`.
- **Threads** sets how many models dbt builds in parallel.

## Try a safe experiment with compile

The variable `min_order_amount` drops small orders in `stg_orders`. See how many rows that would affect:

```sql run
select
  count(*) filter (where amount >= 20) as kept_orders,
  count(*) filter (where amount < 20) as dropped_orders
from raw_orders
```

To see the SQL dbt would generate, without changing any table:

1. Click **Run dbt...**.
2. Set Command to `compile`, Select to `stg_orders` and Vars to `{min_order_amount: 20}`.
3. Click **Run** and read the log. The command line ends with `--vars`, and the log finishes with the generated SQL, where the variable has become a literal:

```
Compiled node 'stg_orders' is:
select
    order_id,
    customer_id,
    status,
    round(cast(amount as decimal(18, 2)), 2) as amount,
    ordered_at
from "warehouse"."main"."raw_orders"
where amount >= 20
```

`compile` never changes the warehouse. A normal `run` with different vars would rebuild the models with the new filter, so run it again without vars if you try that.

## Read the results

The **Runs** tab lists every run. Open one to see:

- **Log**: the dbt output, streaming while the run is active, with a **Cancel run** button.
- **Nodes**: every resource that ran, with its status, time, rows and message.

Models you built show a green dot in the project tree, and a resource's **Run history** tab lists all of its past runs.

Running `dbt build` once also unlocks the **dbt Runner** achievement.

## Run dbt on a schedule

A **job** can run a dbt command as a task, on a schedule. That is covered in the next course, Run your first job.
