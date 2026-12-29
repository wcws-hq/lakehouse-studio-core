---
title: Joining tables
section: Combine and analyze
summary: Combine raw_orders with raw_customers using inner and left joins and check your result against a dbt model.
minutes: 12
quiz:
  - question: "You want every customer in the result, including customers with no orders. Which join do you use?"
    choices:
      - "raw_customers inner join raw_orders"
      - "raw_customers left join raw_orders"
      - "raw_orders left join raw_customers"
      - "raw_customers cross join raw_orders"
    answer: [1]
    explanation: "A left join keeps every row of the table on its left side. Put raw_customers on the left to keep all customers. An inner join drops customers without orders."
  - question: "What happens if you join two tables and forget the join condition?"
    choices:
      - "The result is empty"
      - "The database returns an error"
      - "Every row of one table is paired with every row of the other"
      - "Only matching rows are returned"
    answer: [2]
    explanation: "Without a condition the result is a cross join: 12 customers and 40 orders would give 480 rows. This is a common source of inflated totals."
  - question: "In `from raw_orders o join raw_customers c on c.customer_id = o.customer_id`, what are o and c?"
    choices:
      - "Column names"
      - "Join types"
      - "New tables created by the query"
      - "Table aliases that shorten column references"
    answer: [3]
    explanation: "An alias gives a table a short name for this query only, so you can write o.amount and c.full_name."
---
Orders live in `raw_orders` and customers in `raw_customers`. They share the column `customer_id`, which is how you connect them.

## Inner join

An inner join returns a row only when both sides match.

```sql run
select o.order_id, c.full_name, c.region, o.status, o.amount
from raw_orders as o
join raw_customers as c on c.customer_id = o.customer_id
order by o.order_id
limit 10
```

`o` and `c` are aliases. When the join column has the same name on both sides you can write `using (customer_id)` instead of the `on` condition.

## Left join

A left join keeps all rows from the left table and fills the right side with nulls when nothing matches. Use it to find customers who never ordered:

```sql run
select c.customer_id, c.full_name, count(o.order_id) as orders
from raw_customers as c
left join raw_orders as o on o.customer_id = c.customer_id
group by c.customer_id, c.full_name
order by orders, c.customer_id
```

Count a column of the right table (`o.order_id`), not `count(*)`. For a customer without orders `count(*)` would still return 1 because the left row exists.

## Join and aggregate

Revenue of completed orders per region needs the order amount and the customer region:

```sql run
select c.region, count(*) as completed_orders, round(sum(o.amount), 2) as revenue
from raw_orders as o
join raw_customers as c using (customer_id)
where o.status = 'completed'
group by c.region
order by revenue desc
```

## Check it against a dbt model

The `revenue_by_region` table is produced by the dbt project in this workspace. Its revenue column should equal the query above.

```sql run
select region, customers, completed_orders, revenue
from revenue_by_region
order by revenue desc
```

## What a missing join condition does

A join without a condition pairs every row with every row. Count them:

```sql run
select count(*) as rows_returned
from raw_customers
cross join raw_orders
```

That is the number of customers multiplied by the number of orders. If a total in a report looks far too large, a missing or too loose join condition is the first thing to check.

## Recap

- `join ... on` matches rows from two tables.
- Use `left join` when you must keep every row of the first table.
- Always check row counts after a join.
