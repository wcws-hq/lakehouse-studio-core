---
title: Find the top products
section: Analyze
summary: Rank products by revenue and show each product's share of the total.
minutes: 3
---
Group by product, then use a window function to divide each product's revenue by the total of all products. `sum(...) over ()` adds up every row of the result without collapsing it.

```sql run
with by_product as (
  select product, sum(quantity * unit_price) as revenue
  from sales_transactions
  group by product
)
select product,
       round(revenue, 2) as revenue,
       round(100 * revenue / sum(revenue) over (), 1) as pct_of_total
from by_product
order by revenue desc
```

You now have the answer for the team: the franchise ranking from the previous step and the product ranking from this one. To keep it, save the query from the **SQL Editor** or put it on a dashboard.
