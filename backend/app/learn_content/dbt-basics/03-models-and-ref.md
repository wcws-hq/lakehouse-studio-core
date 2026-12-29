---
title: Models and ref()
section: Build models
summary: Write a model as a SELECT, connect models with ref(), and see how macros, variables and materializations work.
minutes: 12
quiz:
  - question: "What does ref('stg_orders') do inside a model?"
    choices:
      - "It documents stg_orders"
      - "It copies the table stg_orders"
      - "It points at the model stg_orders, tells dbt to build it first and resolves to its real table or view name"
      - "It deletes stg_orders"
    answer: [2]
    explanation: "ref both resolves the relation name and records a dependency. dbt uses these dependencies to build models in the right order and to draw the lineage graph."
  - question: "What is the difference between a view and a table materialization?"
    choices:
      - "A view is faster to read and always cached"
      - "A table cannot be queried by other models"
      - "They are identical in DuckDB"
      - "A view stores no data and runs its query each time it is read, a table stores the result"
    answer: [3]
    explanation: "Views are cheap to build and always current. Tables cost build time but read fast. That is why staging models are views and marts are tables here."
  - question: "Where is the variable min_order_amount declared and how is it used?"
    choices:
      - "In dbt_project.yml under vars, and read in a model with var('min_order_amount')"
      - "In the SQL Editor as a parameter"
      - "In sources.yml"
      - "It is hard coded in every model"
    answer: [0]
    explanation: "Project variables have defaults in dbt_project.yml and can be overridden at run time with --vars."
  - question: "Which of these belong in a model file? Select all that apply."
    choices:
      - "A select statement"
      - "ref() and source() calls"
      - "A create table statement"
    answer: [0, 1]
    explanation: "A model is just a select, optionally with ref and source. dbt writes the create table or create view for you based on the materialization."
---
A **model** is a `.sql` file containing one `select` statement. dbt wraps it in the `create view` or `create table` for you.

## A staging model

`models/staging/stg_orders.sql` cleans the raw orders:

```sql
select
    order_id,
    customer_id,
    status,
    {{ money('amount') }} as amount,
    ordered_at
from {{ source('raw', 'orders') }}
where amount >= {{ var('min_order_amount') }}
```

Three Jinja features appear here:

- `source('raw', 'orders')` points at the table declared in `sources.yml`.
- `money('amount')` is a **macro** from `macros/money.sql`. It rounds a column to cents with a fixed decimal type.
- `var('min_order_amount')` reads a project variable. Its default is `0` in `dbt_project.yml`, so nothing is dropped unless you pass another value.

dbt renders the Jinja into plain SQL before running it. You can see the rendered SQL in the warehouse, because staging models are views:

```sql run
select view_name, sql
from duckdb_views()
where schema_name = 'main' and internal = false
order by view_name
```

The macro turned the `amount` double into `DECIMAL(18,2)`:

```sql run
select table_name, column_name, data_type
from information_schema.columns
where table_schema = 'main' and column_name = 'amount' and table_name in ('raw_orders', 'stg_orders')
order by table_name
```

## ref() connects models

`models/marts/customer_orders.sql` builds on the staging models with `ref`:

```sql
with orders as (
    select * from {{ ref('stg_orders') }}
    where status = 'completed'
),
...
from {{ ref('stg_customers') }} as c
left join per_customer as p using (customer_id)
```

`ref('stg_orders')` does two jobs: it resolves to the real name of the view and it tells dbt that `customer_orders` depends on `stg_orders`. dbt builds models in dependency order and never has to be told the order.

```sql run
select customer_name, region, completed_orders, lifetime_value
from customer_orders
order by lifetime_value desc
limit 5
```

`revenue_by_region` then selects from `ref('customer_orders')`, and `sales_by_franchise` from `ref('sales_transactions')`, which is a seed. A seed is referenced with `ref`, a source with `source`.

## Materializations

How dbt stores a model is called its **materialization**. `dbt_project.yml` sets it per folder:

```yaml
models:
  lakehouse:
    +materialized: table
    staging:
      +materialized: view
    marts:
      +materialized: table
```

Views are always current and cost nothing to build. Tables are faster to read and are rebuilt when you run dbt.

## Try it in the app

1. Open **dbt Project** and select `stg_orders` in the **Models** group.
2. The **Overview** tab shows its description, columns, what it depends on and which models reference it.
3. The **Code** tab shows the model SQL, and the **Data** tab previews its rows.
