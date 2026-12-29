---
title: Inspect a table
section: Explore
summary: Read a table's columns, sample data, details, lineage and quality checks from its page.
minutes: 9
quiz:
  - question: "Where do you find a table's column names and types?"
    choices:
      - "On the Overview tab"
      - "On the Alerts page"
      - "On the Compute page"
      - "In the dashboard editor only"
    answer: [0]
    explanation: "The Overview tab lists every column with its type and any comment. DESCRIBE in SQL shows the same."
  - question: "Which tab shows the dbt tests that apply to a table and whether they passed?"
    choices:
      - "Sample Data"
      - "Quality"
      - "Permissions"
      - "Details"
    answer: [1]
    explanation: "Quality lists the dbt tests attached to the table with their last status. It needs a dbt build or test run to have results."
  - question: "You want to query the table you are looking at. What is the quickest way?"
    choices:
      - "Create a job"
      - "Create a dashboard"
      - "Open in SQL Editor on the table page"
      - "Download the file"
    answer: [2]
    explanation: "Open in SQL Editor opens a new query with a select * from the table, ready to run."
---
Open **Catalog**, expand `warehouse`, then `main`, and click `raw_orders`. A table page has the object name, a favorite star, **Open in SQL Editor** and a **Create** menu, followed by tabs.

## The tabs

| Tab | What it shows |
| --- | --- |
| **Overview** | Comment, columns with types, owner, type, data source, tags and the dbt resource behind the table |
| **Sample Data** | The first rows of the table |
| **Details** | Row and column counts, size, created and modified times, the full name and the DDL |
| **Permissions** | Owner and grants, covered in the next lesson |
| **History** | Operations recorded for this object, such as dbt runs |
| **Lineage** | What the table is built from and what is built from it |
| **Insights** | Usage in this workspace and a profile of each column |
| **Quality** | dbt tests that apply to the table and their latest results |

## The same facts in SQL

The catalog is a friendly view of what the database knows. Columns and types:

```sql run
select column_name, data_type
from information_schema.columns
where table_schema = 'main' and table_name = 'raw_orders'
order by ordinal_position
```

A column profile like the **Insights** tab is one statement in DuckDB:

```sql run
summarize select status, amount from raw_orders
```

And a few of the **Details** numbers:

```sql run
select count(*) as row_count, count(distinct status) as distinct_statuses, min(amount) as min_amount, max(amount) as max_amount
from raw_orders
```

## Lineage and quality

Open `customer_orders` instead. It is built by a dbt model, so more tabs have content:

- **Overview** shows the dbt resource, for example `model (table)`.
- **Lineage** shows the upstream tables, `stg_orders` and `stg_customers`, and the downstream table `revenue_by_region`.
- **Quality** lists the tests on the table's columns, such as `unique` and `not_null` on `customer_id`. Run `dbt test` or `dbt build` on the dbt page to fill in the results.

To read the data right away, click **Open in SQL Editor**.

## Check the facts you rely on

Before you trust a table, look at its keys and its shape. Does `customer_orders` have one row per customer?

```sql run
select count(*) as rows, count(distinct customer_id) as customers
from customer_orders
```
