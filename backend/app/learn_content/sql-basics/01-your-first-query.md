---
title: Your first query
section: Query basics
summary: Open the SQL Editor, see which tables the sample warehouse holds and read your first rows.
minutes: 8
quiz:
  - question: "Which statement lists the column names and types of the table sales_transactions?"
    choices:
      - "list columns sales_transactions"
      - "describe sales_transactions"
      - "select columns from sales_transactions"
      - "show types sales_transactions"
    answer: [1]
    explanation: "DESCRIBE returns one row per column with its name and data type. The other statements are not valid DuckDB SQL."
  - question: "In the full name warehouse.main.sales_transactions, which part is the schema?"
    choices:
      - "There is no schema in the name"
      - "warehouse"
      - "main"
      - "sales_transactions"
    answer: [2]
    explanation: "Names read catalog.schema.table. Here the catalog is warehouse, the schema is main and the table is sales_transactions."
  - question: "In `select product, quantity * unit_price as line_total from sales_transactions`, what is line_total?"
    choices:
      - "A function you must define first"
      - "A column stored in the table"
      - "A new table"
      - "An alias for a value calculated in this result only"
    answer: [3]
    explanation: "The AS keyword names a calculated column. It exists only in the result of this query and changes nothing in the table."
---
Lakehouse Studio comes with a small **sample warehouse** so you can practise on real tables. It lives in the DuckDB engine: the catalog is called `warehouse` and the tables are in the schema `main`. In this course you will use these tables:

| Table | What it holds |
| --- | --- |
| `sales_transactions` | Point of sale lines per franchise: `id`, `franchise`, `product`, `quantity`, `unit_price` |
| `sales_by_franchise` | Revenue per franchise: `franchise`, `revenue` |
| `raw_customers` | Storefront customers: `customer_id`, `full_name`, `region`, `signed_up_at` |
| `raw_orders` | Storefront orders: `order_id`, `customer_id`, `status`, `amount`, `ordered_at` |
| `customer_orders` | One row per customer with completed order totals |
| `revenue_by_region` | Completed order revenue per sales region |

## Open the SQL Editor

1. Click **SQL Editor** in the sidebar.
2. Type a statement in the editor.
3. Click **Run all (1000)** or press `Cmd+Enter` (`Ctrl+Enter` on Windows and Linux).
4. The result appears in the panel under the editor.

Every `Run` button in this lesson sends the statement to the same engine, so you can try things right here first.

## See what is in the warehouse

```sql run
show tables
```

The same list is available as data, which you can filter and sort like any other table:

```sql run
select table_name, table_type
from information_schema.tables
where table_schema = 'main'
order by table_name
```

## Read rows

`select *` returns every column of every row. The full name `warehouse.main.sales_transactions` always works. The short name `sales_transactions` works too, because the editor starts in `warehouse.main`.

```sql run
select * from warehouse.main.sales_transactions
```

## Choose columns and limit rows

List only the columns you need, and use `limit` to keep results small while you explore.

```sql run
select franchise, product, quantity
from sales_transactions
limit 3
```

## Calculate a column

Expressions can use the columns of the same row. `as` gives the result column a name.

```sql run
select product, quantity * unit_price as line_total
from sales_transactions
```

## Check column types

```sql run
describe sales_transactions
```

## Where your queries go

Every statement you run is recorded on the **Query History** page, including the ones you ran from this lesson. Open it from the sidebar to see the statement text, how long it took and whether it finished or failed. Running your first query also unlocks the **Query Runner** achievement.

Answer the quiz below to finish the lesson.
