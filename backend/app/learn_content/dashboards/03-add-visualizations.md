---
title: Add visualizations
section: Build the dashboard
summary: Place bar, line, pie, counter and table widgets on the canvas and configure their fields and aggregation.
minutes: 12
quiz:
  - question: "Which chart type shows one single number, such as total revenue?"
    choices:
      - "Line"
      - "Counter"
      - "Pie"
      - "Bar"
    answer: [1]
    explanation: "A counter widget shows one value from the chosen field. With Aggregation set to None it shows the first row."
  - question: "A dataset has several rows per franchise and you set Aggregation to Sum with X axis franchise. What does the chart show?"
    choices:
      - "Only the first franchise"
      - "One bar per row"
      - "One bar per franchise with the Y values added up"
      - "An error"
    answer: [2]
    explanation: "When an aggregation is chosen the widget groups rows by the X field and combines the Y values. None uses the rows as they are."
  - question: "How do you add a second series, for example revenue and orders, to a line chart?"
    choices:
      - "Duplicate the dataset"
      - "It is not possible"
      - "Create two dashboards"
      - "Tick more than one field under Y axis in the widget settings"
    answer: [3]
    explanation: "Bar and line charts accept several Y fields. Pie and counter use one value field."
  - question: "Which chart types can be configured with a category on the X axis? Select all that apply."
    choices:
      - "Bar"
      - "Line"
      - "Pie, as the category"
      - "Counter"
    answer: [0, 1, 2]
    explanation: "Bar, line and pie group by a category field. A counter shows one value and a table shows every column."
---
## Add a widget

1. Switch to the **Canvas** tab.
2. At the bottom of the canvas, click **Add a visualization**. The button is disabled until the dashboard has at least one dataset.
3. A new widget appears and its settings panel opens on the right.

Drag a widget by its title bar to move it, and drag its corner to resize it. The grid snaps to a column layout and every move is saved automatically.

## The settings panel

| Setting | What it does |
| --- | --- |
| **Title** | Heading shown on the widget |
| **Dataset** | Which dataset feeds the widget |
| **Visualization type** | Bar, Line, Pie, Counter or Table |
| **X axis** (**Category** for pie) | The field that groups the data |
| **Y axis** (**Value** for pie) | The numeric field or fields. Bar and line allow several |
| **Aggregation** | None, Sum, Average, Count, Min or Max |

**Aggregation** needs a closer look. With **None** the widget draws the rows as the dataset returned them, which is right when the SQL already aggregated. With **Sum**, **Average** and the others the widget groups the rows by the X field and combines the Y values itself. For a counter, **None** shows the first row and the other options combine all rows.

## Build the four widgets

Using the datasets from the last lesson:

1. **Total revenue**: type **Counter**, dataset `Total revenue`, field `total_revenue`, aggregation **None**.
2. **Revenue by franchise**: type **Bar**, dataset `Revenue by franchise`, X axis `franchise`, Y axis `revenue`.
3. **Orders by status**: type **Pie**, dataset `Orders by status`, category `status`, value `orders`.
4. **Daily revenue**: type **Line**, dataset `Revenue per day`, X axis `day`, Y axis `revenue`.

The field menus list the columns of the dataset's result. They fill in a moment after you pick the dataset, because the dashboard runs it for you. If they stay empty, open the **Data** tab and check that the dataset runs without an error.

You can let the widget aggregate instead of the SQL. For example, a dataset with one row per order can feed a bar chart if you pick `status` as X, `amount` as Y and **Sum**:

```sql run
select status, amount
from raw_orders
order by order_id
```

That is flexible, but aggregating in SQL is faster because less data travels to the browser:

```sql run
select status, round(sum(amount), 2) as amount
from raw_orders
group by status
order by status
```

## Table widgets

Choose **Table** to show every column of a dataset in a scrollable grid. It is useful for details next to a chart:

```sql run
select c.customer_name, c.region, c.completed_orders, c.lifetime_value
from customer_orders as c
order by c.lifetime_value desc
limit 10
```

## Remove or change a widget

Select a widget to edit it. The pencil icon on its title bar opens the settings and the trash icon deletes it. The **Delete widget** button at the bottom of the settings panel does the same.
