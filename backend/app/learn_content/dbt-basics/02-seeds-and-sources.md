---
title: Seeds and sources
section: Build models
summary: Load CSV files with dbt seed, declare them as sources and check how fresh they are.
minutes: 10
quiz:
  - question: "Which command loads the CSV files in the seeds folder into the warehouse?"
    choices:
      - "dbt test"
      - "dbt compile"
      - "dbt run"
      - "dbt seed"
    answer: [3]
    explanation: "dbt seed reads each CSV and creates a table from it. dbt run builds models."
  - question: "In stg_customers the model reads from `{{ source('raw', 'customers') }}`. What table does that resolve to?"
    choices:
      - "main.raw_customers, because sources.yml sets identifier: raw_customers"
      - "A model named customers"
      - "The seed sales_transactions"
      - "raw.customers in a schema called raw"
    answer: [0]
    explanation: "The source is named raw with a table named customers. The identifier setting maps it to the real table raw_customers in schema main."
  - question: "What does source freshness measure?"
    choices:
      - "How fast a query on the source runs"
      - "How old the newest record in the source is, using the loaded_at_field column"
      - "How many rows were added today"
      - "Whether the source has tests"
    answer: [1]
    explanation: "dbt takes max(loaded_at_field) and compares it with now. If the age passes warn_after or error_after the source is marked warn or error."
---
## Seeds

A seed is a CSV file in the `seeds/` folder. This project has three:

- `raw_customers.csv`
- `raw_orders.csv`
- `sales_transactions.csv`

Running `dbt seed` creates a table for each file. The project also sets column types, so dates become real timestamps instead of text, in `dbt_project.yml`:

```yaml
seeds:
  lakehouse:
    raw_orders:
      +column_types:
        ordered_at: timestamp
        amount: double
```

You can check the result in the warehouse:

```sql run
select column_name, data_type
from information_schema.columns
where table_schema = 'main' and table_name = 'raw_orders'
order by ordinal_position
```

```sql run
select * from raw_customers order by customer_id limit 5
```

Seeds suit small reference data. Large data belongs in a real ingestion job.

## Sources

A **source** tells dbt about a table it did not build. The file `models/sources.yml` declares a source called `raw` with two tables:

```yaml
sources:
  - name: raw
    schema: main
    tables:
      - name: customers
        identifier: raw_customers
        loaded_at_field: signed_up_at
      - name: orders
        identifier: raw_orders
        loaded_at_field: ordered_at
```

Models refer to it with `source('raw', 'orders')`. That gives dbt the dependency for the lineage graph, and if the physical table is renamed you only change `identifier` in one place.

## Freshness

The `loaded_at_field` and a `freshness` block let dbt check how old the newest record is. In this project `raw.orders` warns after 3 days and errors after 30 days. `raw.customers` warns after 120 days and errors after 400.

To see what dbt measures, compute it yourself:

```sql run
select 'orders' as source, max(ordered_at) as latest_record, date_diff('day', max(ordered_at), now()::timestamp) as age_days
from raw_orders
union all
select 'customers', max(signed_up_at), date_diff('day', max(signed_up_at), now()::timestamp)
from raw_customers
```

In the app:

1. Open **dbt Project** and click the **Source freshness** tab.
2. Click **Check freshness**. The table lists each source with its loaded at field, thresholds, latest record, age and status.

You can also open a source on the **Project** tab and press **Check freshness...** to check just that one.
