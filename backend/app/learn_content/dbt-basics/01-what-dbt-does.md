---
title: What dbt does here
section: Build models
summary: See how the lakehouse dbt project turns raw CSV data into reporting tables and where each piece lives.
minutes: 9
quiz:
  - question: "What is dbt's job?"
    choices:
      - "It transforms data already in the warehouse by running SELECT statements you write"
      - "It draws dashboards"
      - "It schedules cron jobs"
      - "It loads data from source systems into the warehouse"
    answer: [0]
    explanation: "dbt is the T in ELT. You write SELECT statements and dbt turns them into tables and views, in dependency order, with tests and documentation."
  - question: "Which folder of the project holds the CSV files that become tables?"
    choices:
      - "macros"
      - "seeds"
      - "tests"
      - "models"
    answer: [1]
    explanation: "Seeds are small CSV files that dbt loads into the warehouse with dbt seed. Here that is raw_customers, raw_orders and sales_transactions."
  - question: "In this project the staging models are configured as views and the marts as tables. Where is that set?"
    choices:
      - "In the Catalog"
      - "It cannot be changed"
      - "In dbt_project.yml, per folder"
      - "In the SQL Editor"
    answer: [2]
    explanation: "dbt_project.yml sets +materialized for the staging and marts folders. A single model can override it with its own config."
---
**dbt** transforms data that is already in your warehouse. You write plain `select` statements, called **models**, and dbt creates the tables and views, runs them in the right order and checks the results with tests.

This workspace includes a real dbt project in `backend/dbt_project`. Its project name is `lakehouse`, it uses the DuckDB adapter and it writes into the same `warehouse.main` schema you queried in the SQL course.

## The layers

```
seeds (CSV files)  ->  sources  ->  staging models (views)  ->  marts (tables)
raw_customers          raw.customers   stg_customers              customer_orders
raw_orders             raw.orders      stg_orders                 revenue_by_region
sales_transactions                                                sales_by_franchise
```

- **Seeds** are CSV files in `seeds/`. `dbt seed` loads them as tables. They stand in for the data an ingestion job would land.
- **Sources** declare tables dbt did not build, in `models/sources.yml`.
- **Staging models** clean and rename raw data. They are views.
- **Marts** are the tables people query, such as `customer_orders` and `revenue_by_region`.

## What is in the project folder

| Path | Purpose |
| --- | --- |
| `dbt_project.yml` | Project name, folder paths, the variable `min_order_amount` and default materializations |
| `profiles.yml` | Which adapter and database file dbt connects to |
| `seeds/` | CSV files loaded as tables |
| `models/` | The SQL models and the YAML files that describe and test them |
| `macros/` | Reusable SQL snippets, such as `money` |
| `tests/` | Custom tests written as SQL |

## Look at the result in the warehouse

Everything dbt built is a normal table or view. The type column tells them apart: the staging models are views and the rest are tables.

```sql run
select table_name, table_type
from information_schema.tables
where table_schema = 'main'
order by table_type, table_name
```

The mart tables are plain SQL tables you can query:

```sql run
select region, customers, completed_orders, revenue
from revenue_by_region
order by revenue desc
```

## Open the dbt page

1. Click **dbt Project** in the sidebar.
2. The header shows the project name, the dbt version, the adapter and how many models, seeds, sources, tests and macros it contains.
3. The **Project** tab lists them in groups on the left. Click a resource to see its description, columns, code and run history.

You will use this page in the next lessons.
