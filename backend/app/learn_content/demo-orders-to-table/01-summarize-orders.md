---
title: Summarize completed orders
section: Prepare
summary: Join orders to customers and add up completed orders per region.
minutes: 3
---
`raw_orders` has one row per order with a `status`. Only completed orders count as revenue. `raw_customers` knows each customer's region.

```sql run
select status, count(*) as orders
from raw_orders
group by status
order by orders desc
```

Join the two tables on `customer_id` and add up the completed orders per region:

```sql run
select c.region, count(*) as orders, round(sum(o.amount), 2) as revenue
from raw_orders as o
join raw_customers as c using (customer_id)
where o.status = 'completed'
group by c.region
order by revenue desc
```
