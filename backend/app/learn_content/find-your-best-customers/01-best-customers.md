---
title: Find your best customers
summary: Build the query step by step, from a simple count to ranked customer tiers, running every step as you go.
minutes: 12
quiz:
  - question: "In the tutorial query, why is the order status filtered to completed before summing amounts?"
    choices:
      - "completed is the default status"
      - "Cancelled and pending orders are not revenue yet, so they must not count toward spend"
      - "SQL cannot sum cancelled rows"
      - "It makes the join faster than any other filter"
    answer: [1]
    explanation: "Revenue definitions matter. Counting cancelled or pending orders would overstate what each customer really spent."
  - question: "What does sum(spent) over () do in the share-of-revenue step?"
    choices:
      - "It removes the customer column"
      - "It sorts by spent"
      - "It adds up spent across all result rows while keeping every row, so each customer can be divided by the total"
      - "It groups the rows into one row"
    answer: [2]
    explanation: "An empty OVER () makes the window the whole result. The total appears on every row without collapsing them."
  - question: "Which expression assigns the tier label gold, silver or bronze?"
    choices:
      - "A GROUP BY"
      - "A LIMIT clause"
      - "A cross join"
      - "A CASE expression with WHEN conditions"
    answer: [3]
    explanation: "CASE WHEN ... THEN ... ELSE ... END picks a value per row based on conditions."
---
In this tutorial you build one analysis in five small steps. Run each block, read the result, then move on. Everything uses `raw_orders` and `raw_customers` from the sample warehouse.

## Step 1: who ordered at all?

Not every customer has placed an order. Count the ones that did:

```sql run
select count(distinct customer_id) as customers_who_ordered
from raw_orders
```

Compare this with the number of rows in `raw_customers`. Any difference is customers who never ordered, which the left join lesson showed how to list.

## Step 2: how much did each customer spend?

Join orders to customers and add up completed orders:

```sql run
select c.customer_id, c.full_name, c.region, count(*) as orders, round(sum(o.amount), 2) as spent
from raw_orders as o
join raw_customers as c using (customer_id)
where o.status = 'completed'
group by c.customer_id, c.full_name, c.region
order by spent desc
```

## Step 3: put it in a CTE

A CTE names this result so later steps can build on it. Add a rank:

```sql run
with spend as (
  select c.customer_id, c.full_name, c.region, count(*) as orders, round(sum(o.amount), 2) as spent
  from raw_orders as o
  join raw_customers as c using (customer_id)
  where o.status = 'completed'
  group by c.customer_id, c.full_name, c.region
)
select full_name, region, orders, spent, rank() over (order by spent desc) as spend_rank
from spend
order by spend_rank
```

## Step 4: share of total revenue

`sum(spent) over ()` gives the grand total next to every row. A second CTE keeps each window function in its own step, because window functions cannot be nested:

```sql run
with spend as (
  select c.customer_id, c.full_name, c.region, count(*) as orders, round(sum(o.amount), 2) as spent
  from raw_orders as o
  join raw_customers as c using (customer_id)
  where o.status = 'completed'
  group by c.customer_id, c.full_name, c.region
),
shares as (
  select full_name, region, spent, 100 * spent / sum(spent) over () as pct
  from spend
)
select full_name, region, spent,
       round(pct, 1) as pct_of_revenue,
       round(sum(pct) over (order by spent desc), 1) as cumulative_pct
from shares
order by spent desc
```

The last column is a running total of the share. It shows how concentrated revenue is: how many customers make up half of it.

## Step 5: tiers

Use `case` to label customers and summarise each tier:

```sql run
with spend as (
  select c.customer_id, round(sum(o.amount), 2) as spent
  from raw_orders as o
  join raw_customers as c using (customer_id)
  where o.status = 'completed'
  group by c.customer_id
),
tiers as (
  select spent,
         case when spent >= 300 then 'gold' when spent >= 150 then 'silver' else 'bronze' end as tier
  from spend
)
select tier, count(*) as customers, round(sum(spent), 2) as revenue
from tiers
group by tier
order by revenue desc
```

## What to do next

- Turn the final query into a dashboard dataset and chart it with a bar chart. The **Build your first dashboard** course shows how.
- Save the query on the **Queries** page so you can reuse it.
- Compare your numbers with the dbt mart `customer_orders`, which holds `lifetime_value` per customer.
