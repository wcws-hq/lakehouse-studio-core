---
title: Filters and text
section: Build the dashboard
summary: Make a dashboard interactive with parameters and filter widgets and explain it with markdown text.
minutes: 12
quiz:
  - question: "How does a dataset use the value of a filter?"
    choices:
      - "By writing :parameter_name in the dataset SQL, where parameter_name is the filter's Parameter name"
      - "Filters change charts automatically without any SQL"
      - "By copying the filter value into the title"
      - "By adding a second dataset"
    answer: [0]
    explanation: "A filter has a parameter name. Dataset SQL refers to it as :name and the dashboard replaces it with the escaped value before running the query."
  - question: "A dropdown filter has the default value All. What value does the SQL receive?"
    choices:
      - "The word All"
      - "An empty string"
      - "null"
      - "Zero"
    answer: [1]
    explanation: "Empty means All and is sent as an empty string. That is why the usual pattern is where (:region = '' or region = :region)."
  - question: "Which filter controls are available? Select all that apply."
    choices:
      - "Text input"
      - "Number input"
      - "Dropdown from a dataset"
      - "Date range slider"
    answer: [0, 1, 2]
    explanation: "A filter can be a text input, a number input or a dropdown whose options come from a dataset column."
---
## Parameters

A dataset can contain **parameters** written as `:name`. The value comes from a filter widget with the same parameter name, and it is inserted as a safe SQL literal. Strings are quoted and escaped, numbers stay numbers.

For a region filter the dataset might read:

```
select c.region, round(sum(o.amount), 2) as revenue
from raw_orders as o
join raw_customers as c using (customer_id)
where o.status = 'completed'
  and (:region = '' or c.region = :region)
group by c.region
order by revenue desc
```

The condition `(:region = '' or c.region = :region)` means: if the filter is empty show everything, otherwise show only that region. Here is what the database runs when the filter is `east`:

```sql run
select c.region, round(sum(o.amount), 2) as revenue
from raw_orders as o
join raw_customers as c using (customer_id)
where o.status = 'completed'
  and ('east' = '' or c.region = 'east')
group by c.region
order by revenue desc
```

and when the filter is empty (All):

```sql run
select c.region, round(sum(o.amount), 2) as revenue
from raw_orders as o
join raw_customers as c using (customer_id)
where o.status = 'completed'
  and ('' = '' or c.region = '')
group by c.region
order by revenue desc
```

If a dataset uses a parameter that no filter provides, the query fails with a message that the parameter has no value, so add the filter first.

## Add a filter

1. On the **Canvas** tab click **Add a filter**.
2. Set the **Label** people will see, for example `Region`.
3. Set the **Parameter name** to `region`. The panel shows the exact marker to use in SQL, `:region`.
4. Choose the **Control**: **Text input**, **Number input** or **Dropdown from a dataset**.
5. For a dropdown, pick an **Options dataset** and an **Options field**. A small dataset works well for this:

```sql run
select distinct region
from raw_customers
order by region
```

6. Set a **Default value**. For a dropdown, leave it empty to start on All.

Number filters send a number, and an empty number filter sends null. Use `(:min_amount is null or amount >= :min_amount)` for those.

Update the revenue dataset on the **Data** tab to use `:region` and the widgets that read it react as soon as you change the filter.

## Add text

Click **Add text** and write markdown in the settings panel: headings, bold text, lists and links. Text widgets give the dashboard context, such as what the numbers mean and where the data comes from.

```
## Sales overview
Revenue counts **completed** orders only. Data: `raw_orders` and `raw_customers`.
```

Text and filter widgets have no title bar in the published view, so they blend into the page.
