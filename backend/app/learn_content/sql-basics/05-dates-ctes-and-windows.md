---
title: Dates, CTEs and window functions
section: Combine and analyze
summary: Group orders by day, structure queries with WITH and calculate running totals and rankings.
minutes: 14
quiz:
  - question: "What does a CTE (a WITH clause) give you?"
    choices:
      - "A named subquery you can reference later in the same statement"
      - "A faster execution plan"
      - "A way to change data"
      - "A permanent table stored in the warehouse"
    answer: [0]
    explanation: "A common table expression names an intermediate result for the rest of the statement. It is not stored and it does not change speed by itself, it makes queries readable."
  - question: "Which expression gives each customer's orders a rank by amount, restarting at 1 for every customer?"
    choices:
      - "rank() over (order by amount desc)"
      - "row_number() over (partition by customer_id order by amount desc)"
      - "count(*) group by customer_id"
      - "row_number() group by customer_id order by amount"
    answer: [1]
    explanation: "partition by restarts the numbering for each customer and order by decides the ranking inside the partition."
  - question: "What is the difference between a window function and GROUP BY?"
    choices:
      - "GROUP BY keeps every row, window functions collapse them"
      - "There is no difference"
      - "Window functions keep every input row, GROUP BY collapses rows into one per group"
      - "Window functions are slower and give the same result"
    answer: [2]
    explanation: "A window function adds a calculated column next to each row. GROUP BY returns one row per group."
---
## Group by day

`ordered_at` is a timestamp. Cast it to `date` to bucket orders per day.

```sql run
select cast(ordered_at as date) as day, count(*) as orders, round(sum(amount), 2) as revenue
from raw_orders
where status = 'completed'
group by day
order by day
```

`date_trunc` rounds a timestamp down to a unit such as `'day'`, `'week'` or `'month'`, and `dayname` extracts the weekday:

```sql run
select dayname(ordered_at) as weekday, count(*) as orders
from raw_orders
group by weekday
order by min(ordered_at)
```

## Structure a query with WITH

A common table expression names a step so the final query stays short. Build the daily revenue first, then look at it:

```sql run
with daily as (
  select cast(ordered_at as date) as day, round(sum(amount), 2) as revenue
  from raw_orders
  where status = 'completed'
  group by day
)
select day, revenue
from daily
where revenue > 200
order by revenue desc
```

You can chain several CTEs, separated by commas. Each one can use the ones before it. The dbt models in this workspace use the same pattern.

## Running totals with a window function

A window function calculates a value across related rows but keeps every row. `over (order by day)` makes the sum cumulative.

```sql run
with daily as (
  select cast(ordered_at as date) as day, round(sum(amount), 2) as revenue
  from raw_orders
  where status = 'completed'
  group by day
)
select day, revenue, round(sum(revenue) over (order by day), 2) as running_revenue
from daily
order by day
```

## Rank rows inside groups

`partition by` restarts the calculation for every group. This finds the largest completed order of each customer:

```sql run
with ranked as (
  select order_id, customer_id, amount,
         row_number() over (partition by customer_id order by amount desc) as rank_in_customer
  from raw_orders
  where status = 'completed'
)
select order_id, customer_id, amount
from ranked
where rank_in_customer = 1
order by customer_id
```

Window functions cannot be used directly in `where`, which is why the ranking sits in a CTE and the filter comes after it.

## Rank customers inside a region

```sql run
select customer_name, region, lifetime_value,
       rank() over (partition by region order by lifetime_value desc) as region_rank
from customer_orders
order by region, region_rank
```

## Recap

- Cast or truncate timestamps to group by day, week or month.
- `with` names intermediate steps.
- `over (partition by ... order by ...)` ranks and accumulates without collapsing rows.
