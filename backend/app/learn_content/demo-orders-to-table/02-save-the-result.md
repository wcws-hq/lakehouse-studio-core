---
title: Save it as a table
section: Publish
summary: Store the result with CREATE TABLE AS so anyone can query it.
minutes: 3
---
`create table ... as select ...` stores a result as a table. To keep the sample warehouse tidy, runnable blocks write only to the scratch schema `learn`.

```sql run
create schema if not exists learn;
create or replace table learn.region_revenue as
select c.region, count(*) as orders, round(sum(o.amount), 2) as revenue
from raw_orders as o
join raw_customers as c using (customer_id)
where o.status = 'completed'
group by c.region
```

`create or replace` makes the statement repeatable: running it again rebuilds the table. Open the **Catalog**, expand `warehouse`, then `learn`, and you will find `region_revenue`.
