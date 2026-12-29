---
title: Read the order trends
summary: Calculate percentages with window functions, smooth a noisy daily series and compare groups fairly.
minutes: 12
quiz:
  - question: "Why use a moving average on daily revenue?"
    choices:
      - "It increases revenue"
      - "It removes cancelled orders"
      - "It sorts the days"
      - "It smooths day-to-day noise so the underlying trend is easier to see"
    answer: [3]
    explanation: "Single days jump around. Averaging the last few days shows the trend more clearly."
  - question: "In avg(revenue) over (order by day rows between 2 preceding and current row), how many days are averaged once there are enough rows?"
    choices:
      - "2"
      - "3"
      - "7"
      - "All days"
    answer: [1]
    explanation: "The frame is the two previous rows plus the current row, which is three rows. The first two days average fewer rows because there is nothing before them."
  - question: "Why compare cancellation rates (percentages) instead of cancelled order counts when comparing regions?"
    choices:
      - "Regions have different numbers of orders, so counts alone are not comparable"
      - "Percentages are always shorter"
      - "SQL cannot count cancelled orders"
      - "Counts are not allowed in a join"
    answer: [0]
    explanation: "A rate adjusts for volume. A region with more orders will have more cancellations even if customers cancel less often."
---
This tutorial asks four questions of `raw_orders`, each answered with one query.

## 1. What share of orders is in each status?

`count(*) / sum(count(*)) over ()` turns counts into percentages. The window function sees the grouped result, so it adds the counts of all statuses:

```sql run
select status, count(*) as orders,
       round(100.0 * count(*) / sum(count(*)) over (), 1) as pct_of_orders
from raw_orders
group by status
order by orders desc
```

## 2. What does completed revenue look like each day?

```sql run
select cast(ordered_at as date) as day, count(*) as orders, round(sum(amount), 2) as revenue
from raw_orders
where status = 'completed'
group by day
order by day
```

The numbers jump around from day to day.

## 3. What is the trend?

A moving average over the last three days smooths the series, and `lag` compares each day with the previous one:

```sql run
with daily as (
  select cast(ordered_at as date) as day, round(sum(amount), 2) as revenue
  from raw_orders
  where status = 'completed'
  group by day
)
select day, revenue,
       round(avg(revenue) over (order by day rows between 2 preceding and current row), 2) as moving_avg_3d,
       round(revenue - lag(revenue) over (order by day), 2) as change_vs_previous_day
from daily
order by day
```

The first row has no previous day, so `lag` returns null. That is correct, not an error.

## 4. Where do orders get cancelled most?

Compare rates, not counts. A `filter` clause counts only the rows that match a condition:

```sql run
select c.region,
       count(*) as orders,
       count(*) filter (where o.status = 'cancelled') as cancelled,
       round(100.0 * count(*) filter (where o.status = 'cancelled') / count(*), 1) as cancel_rate_pct
from raw_orders as o
join raw_customers as c using (customer_id)
group by c.region
order by cancel_rate_pct desc
```

## Bonus: which weekdays are busiest?

```sql run
select dayname(ordered_at) as weekday, count(*) as orders, round(sum(amount), 2) as revenue
from raw_orders
where status = 'completed'
group by weekday, isodow(ordered_at)
order by isodow(ordered_at)
```

## Next steps

Put these queries behind charts: a line chart for the moving average and a bar chart for the cancellation rate make a good dashboard. See **Build your first dashboard**.
