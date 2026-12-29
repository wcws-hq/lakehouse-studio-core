---
title: Look at the data
section: Explore
summary: Count the rows of sales_transactions and read a sample.
minutes: 2
---
The table `sales_transactions` holds one row per sold product line: the franchise that sold it, the product, the quantity and the unit price. Start by counting what is there.

```sql run
select count(*) as lines, count(distinct franchise) as franchises, count(distinct product) as products
from sales_transactions
```

Now read a few rows. Revenue is not a column, it is `quantity * unit_price`, so you will calculate it in the next steps.

```sql run
select id, franchise, product, quantity, unit_price
from sales_transactions
order by id
limit 10
```
