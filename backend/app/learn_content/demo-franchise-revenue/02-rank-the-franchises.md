---
title: Rank the franchises
section: Analyze
summary: Add up revenue per franchise and sort the biggest first.
minutes: 3
---
Group the lines by franchise and add up `quantity * unit_price`. Sorting by revenue puts the best franchise on top.

```sql run
select franchise, count(*) as lines, round(sum(quantity * unit_price), 2) as revenue
from sales_transactions
group by franchise
order by revenue desc
```

The sample warehouse also keeps this result as the table `sales_by_franchise`. You can check that both agree:

```sql run
select franchise, revenue
from sales_by_franchise
order by revenue desc
```
