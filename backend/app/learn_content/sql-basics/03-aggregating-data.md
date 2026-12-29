---
title: Aggregating data
section: Query basics
summary: Summarise rows with COUNT, SUM and AVG, group them with GROUP BY and filter the groups with HAVING.
minutes: 12
quiz:
  - question: "You want the number of orders per status. Which query does that?"
    choices:
      - "select status from raw_orders count by status"
      - "select status, count(*) from raw_orders"
      - "select status, count(*) from raw_orders group by status"
      - "select count(status) from raw_orders where status"
    answer: [2]
    explanation: "Every selected column that is not inside an aggregate function must appear in GROUP BY. The first query mixes a plain column with an aggregate and fails."
  - question: "What is the difference between WHERE and HAVING?"
    choices:
      - "WHERE filters groups, HAVING filters rows"
      - "They are the same and can be swapped freely"
      - "HAVING only works together with ORDER BY"
      - "WHERE filters rows before grouping, HAVING filters groups after aggregation"
    answer: [3]
    explanation: "WHERE runs first and cannot see aggregates such as count(*). HAVING runs after GROUP BY and can filter on them."
  - question: "A column has 10 rows and 3 of them are null. What does count(column) return, compared with count(*)?"
    choices:
      - "count(column) is 7 and count(*) is 10"
      - "count(column) is 10 and count(*) is 7"
      - "Both are 7"
      - "count(column) is 10 and count(*) is 10"
    answer: [0]
    explanation: "count(*) counts rows. count(column) counts only the rows where that column is not null."
---
Aggregate functions collapse many rows into one value. The common ones are `count`, `sum`, `avg`, `min` and `max`.

## Summarise a whole table

```sql run
select
  count(*) as orders,
  round(sum(amount), 2) as total_amount,
  round(avg(amount), 2) as average_amount,
  min(amount) as smallest,
  max(amount) as largest
from raw_orders
```

With no `group by` you get exactly one row.

## Group the rows

`group by` makes one result row per distinct value, and the aggregates are calculated inside each group.

```sql run
select status, count(*) as orders, round(sum(amount), 2) as total_amount
from raw_orders
group by status
order by total_amount desc
```

The rule to remember: every column in `select` is either in `group by` or inside an aggregate.

## Revenue per franchise

The `sales_by_franchise` table in this workspace is built by a dbt model that runs exactly this query on `sales_transactions`. Run the query yourself:

```sql run
select franchise, sum(quantity * unit_price) as revenue
from sales_transactions
group by franchise
order by franchise
```

and compare it with the stored result:

```sql run
select franchise, revenue
from sales_by_franchise
order by franchise
```

The numbers match. The dbt course later in this series shows how that table is produced.

## Count distinct values

```sql run
select count(*) as orders, count(distinct customer_id) as customers_who_ordered
from raw_orders
```

## Filter groups with HAVING

`where` removes rows before grouping. `having` removes groups after the aggregates exist. This finds customers with at least four orders:

```sql run
select customer_id, count(*) as orders
from raw_orders
group by customer_id
having count(*) >= 4
order by orders desc, customer_id
```

You can use both. This counts only completed orders and then keeps customers with at least three of them:

```sql run
select customer_id, count(*) as completed_orders, round(sum(amount), 2) as spent
from raw_orders
where status = 'completed'
group by customer_id
having count(*) >= 3
order by spent desc
```

## Nulls and counting

`count(*)` counts rows. `count(column)` skips nulls. In `customer_orders` the column `first_order_at` is empty for customers without a completed order:

```sql run
select count(*) as customers, count(first_order_at) as customers_with_an_order
from customer_orders
```

## Recap

- Aggregates turn rows into numbers, `group by` decides how rows are bundled.
- `where` filters rows, `having` filters groups.
- `count(*)` and `count(column)` differ when nulls are present.
