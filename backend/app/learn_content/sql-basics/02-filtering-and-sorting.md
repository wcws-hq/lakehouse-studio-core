---
title: Filtering and sorting
section: Query basics
summary: Use WHERE, IN, LIKE, DISTINCT, ORDER BY and LIMIT to find the rows you care about in raw_orders.
minutes: 10
quiz:
  - question: "Which condition keeps only the orders whose status is pending or cancelled?"
    choices:
      - "where status in ('pending', 'cancelled')"
      - "where status between 'pending' and 'cancelled'"
      - "where status is 'pending' or 'cancelled'"
      - "where status = 'pending' and status = 'cancelled'"
    answer: [0]
    explanation: "IN checks a value against a list. The AND version can never be true because a row has only one status, and the last version is not valid SQL."
  - question: "How do you sort orders from the largest amount to the smallest?"
    choices:
      - "sort by amount desc"
      - "order by amount desc"
      - "group by amount desc"
      - "order by amount asc"
    answer: [1]
    explanation: "ORDER BY sorts the result and DESC reverses the default ascending order. SORT BY is not SQL and GROUP BY is for aggregation."
  - question: "Which of these can appear in a WHERE clause? Select all that apply."
    choices:
      - "A comparison such as amount >= 100"
      - "A pattern test such as full_name like 'A%'"
      - "A null test such as first_order_at is null"
      - "A grouping such as group by region"
    answer: [0, 1, 2]
    explanation: "WHERE filters rows with conditions: comparisons, LIKE and IS NULL all work. GROUP BY is a separate clause that comes after WHERE."
---
The `raw_orders` table holds the storefront orders. Each one has a `status` of `completed`, `pending` or `cancelled`. In this lesson you narrow it down.

## Filter with WHERE

```sql run
select order_id, customer_id, status, amount
from raw_orders
where status = 'completed'
limit 10
```

Combine conditions with `and` and `or`. Use parentheses when you mix them.

```sql run
select order_id, customer_id, amount
from raw_orders
where status = 'completed' and amount >= 100
```

## Match several values with IN

`in` is a short way to write several `or` conditions on one column.

```sql run
select order_id, status, amount
from raw_orders
where status in ('pending', 'cancelled')
order by order_id
```

## Filter by date

Timestamps compare with date literals. Casting a timestamp to `date` ignores the time of day.

```sql run
select order_id, ordered_at, amount
from raw_orders
where cast(ordered_at as date) between date '2026-10-05' and date '2026-10-07'
order by ordered_at
```

## Match text patterns

`like` uses `%` for any run of characters. Here are the customers whose region starts with `s` or `n`.

```sql run
select customer_id, full_name, region
from raw_customers
where region like 's%' or region like 'n%'
order by region, full_name
```

## Find missing values

`null` means unknown, so `= null` never matches. Use `is null`. The `customer_orders` table keeps customers who have no completed order, with empty order dates.

```sql run
select customer_id, customer_name, completed_orders
from customer_orders
where first_order_at is null
```

## Sort and limit

`order by` accepts several columns. Add `desc` for largest first. `limit` keeps the first rows after sorting, which is how you ask for a top 5.

```sql run
select order_id, customer_id, amount
from raw_orders
where status = 'completed'
order by amount desc, order_id
limit 5
```

## Distinct values

`distinct` removes duplicate rows. It is a quick way to learn what values a column holds.

```sql run
select distinct status
from raw_orders
order by status
```

## Recap

- `where` filters rows before anything else happens.
- `in`, `between`, `like` and `is null` cover most filters.
- `order by` sorts, `limit` trims.
