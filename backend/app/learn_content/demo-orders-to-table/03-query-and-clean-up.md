---
title: Query it and clean up
section: Publish
summary: Read your new table, then drop it.
minutes: 2
---
Your table behaves like any other table:

```sql run
select region, orders, revenue
from learn.region_revenue
order by revenue desc
```

When you are done, drop the practice table.

```sql run
drop table if exists learn.region_revenue
```
