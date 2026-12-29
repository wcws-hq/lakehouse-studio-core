---
title: How dashboards work
section: Data and basics
summary: Learn the building blocks, datasets and widgets, and the difference between a draft and a published dashboard.
minutes: 6
quiz:
  - question: "What is a dataset in a dashboard?"
    choices:
      - "A named SQL query that widgets draw their data from"
      - "A chart type"
      - "A user group"
      - "A table copied into the dashboard"
    answer: [0]
    explanation: "A dataset is a SQL query. Visualizations and dropdown filters read the result of a dataset, so the data always comes from the warehouse."
  - question: "Which widget types can a dashboard contain? Select all that apply."
    choices:
      - "Visualization"
      - "Text"
      - "Filter"
      - "Notebook cell"
    answer: [0, 1, 2]
    explanation: "A dashboard canvas holds visualizations, markdown text widgets and filters. Notebook cells belong to notebooks."
  - question: "You edit a published dashboard. When do viewers of the published version see your change?"
    choices:
      - "Immediately, every edit is live"
      - "After you click Publish changes"
      - "Never, published dashboards are read only forever"
      - "At midnight"
    answer: [1]
    explanation: "The draft is what you edit. The published version is a snapshot that only changes when you publish again."
---
A **dashboard** turns SQL results into charts, numbers and tables on one page. In Lakehouse Studio a dashboard has two parts:

- **Datasets** are SQL queries. Each one has a name and a statement, and it runs against the warehouse.
- **Widgets** sit on a grid canvas and show data. There are three kinds: **visualizations** (bar, line, pie, counter and table), **text** (markdown notes and headings) and **filters** (inputs that feed values into dataset SQL).

Every dashboard also has a **draft** and a **published** version. You edit the draft. Publishing takes a snapshot of it. People who open the published dashboard see that snapshot until you publish again.

## The dashboards page

Click **Dashboards** in the sidebar. The page has:

- A search box and three filter chips: **Modified this week**, **Favorited** and **Published**.
- A table with each dashboard's name, state (Draft or Published), owner and dates. Click a column heading to sort.
- A menu on every row: **Edit draft**, **View published**, add to favorites, **Duplicate** and **Delete**.
- A **Create dashboard** button in the top right.

## Create your first dashboard

1. Click **Create dashboard**. A new draft opens with a name like `New dashboard 2026-10-14 10:30:00`.
2. Rename it by clicking the name in the top bar, typing a new name and pressing Enter. A good name for this course is `Sales overview`.
3. Notice the three controls in the header: the **Canvas** and **Data** switch, **Refresh** and **Publish**.

Creating a dashboard unlocks the **Dashboard Builder** achievement.

## The plan for this course

You will build a small sales dashboard from the sample warehouse:

1. A dataset for revenue per franchise, one for orders by status and one for revenue per day.
2. A bar chart, a pie chart, a line chart and a counter.
3. A filter and a text note.
4. Publish it.

Data comes from the same tables you queried in the SQL course. A quick look at one of them:

```sql run
select franchise, product, quantity, unit_price
from sales_transactions
order by franchise, product
```

Changes in the editor are saved automatically as you work. The header shows the save state.
