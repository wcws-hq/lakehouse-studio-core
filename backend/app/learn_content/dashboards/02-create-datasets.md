---
title: Create datasets
section: Data and basics
summary: Add SQL datasets on the Data tab, run them and shape results so they are ready for charts.
minutes: 10
quiz:
  - question: "Where do you add and edit the datasets of a dashboard?"
    choices:
      - "On the Queries page"
      - "In the Jobs page"
      - "On the Data tab of the dashboard editor"
      - "In the Catalog"
    answer: [2]
    explanation: "The editor has a Canvas tab for widgets and a Data tab for datasets."
  - question: "Which result shape works best for a bar chart of revenue per franchise?"
    choices:
      - "One row with a column per franchise"
      - "A single text column"
      - "One row per sales transaction with all columns"
      - "One row per franchise with a franchise column and a numeric revenue column"
    answer: [3]
    explanation: "A chart needs a category column for the X axis and a numeric column for Y. One row per category is the simplest shape."
  - question: "Why should the SQL of a dataset usually aggregate in the query?"
    choices:
      - "Aggregating in SQL keeps the result small, and a dataset returns at most 10,000 rows"
      - "Charts cannot display more than five rows"
      - "SQL aggregation is required by the editor"
      - "It makes the dashboard publish faster"
    answer: [0]
    explanation: "Datasets are limited to 10,000 rows. Aggregating in the warehouse is faster and avoids the limit."
---
A **dataset** is a named SQL query. Every chart on the dashboard reads from one.

## Add a dataset

1. Open your dashboard and click the **Data** tab in the header.
2. Click **Add** above the dataset list. A dataset named `Dataset 1` appears.
3. Rename it in the name box, for example `Revenue by franchise`.
4. Write the SQL in the editor.
5. Click **Run**, or press `Cmd+Enter` (`Ctrl+Enter`, or `Shift+Enter`). The result table appears underneath with the run time.

The SQL runs on the default engine, so you can use short table names like `sales_transactions`.

## Dataset 1: Revenue by franchise

Name the dataset `Revenue by franchise`. One row per franchise, a text column and a number column. This is the shape bar and pie charts like best.

```sql run
select franchise, sum(quantity * unit_price) as revenue
from sales_transactions
group by franchise
order by revenue desc
```

## Dataset 2: Orders by status

Name it `Orders by status`.

```sql run
select status, count(*) as orders
from raw_orders
group by status
order by orders desc
```

## Dataset 3: Revenue per day

Name it `Revenue per day`. A date column for the X axis of a line chart and a number for Y.

```sql run
select cast(ordered_at as date) as day, round(sum(amount), 2) as revenue
from raw_orders
where status = 'completed'
group by day
order by day
```

## Dataset 4: Total revenue

Name it `Total revenue`. A counter widget needs a single value:

```sql run
select round(sum(amount), 2) as total_revenue
from raw_orders
where status = 'completed'
```

## Tips

- Aggregate in SQL. A dataset returns at most 10,000 rows, and a chart of thousands of points is not readable anyway.
- Give columns clear names with `as`. They become the field names you pick in the widget settings and the labels on the chart.
- Delete a dataset with the trash icon next to **Run**. Widgets that used it lose their data source, so check the Canvas afterwards.
- Run a dataset on the Data tab to check that the SQL works. A widget lists the fields of its dataset's result, so a dataset that fails has no fields to pick.

Add the four datasets to your dashboard now. In the next lesson you will turn them into charts.
