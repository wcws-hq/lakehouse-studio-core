---
title: Save your results
section: Share your work
summary: Save a query, check it in Query History and turn a result into a table in the scratch schema learn.
minutes: 10
quiz:
  - question: "Where do you find a query you saved from the SQL Editor?"
    choices:
      - "On the Alerts page"
      - "On the SQL Warehouses page"
      - "Nowhere, saved queries are not kept"
      - "On the Queries page"
    answer: [3]
    explanation: "Saved queries are listed on the Queries page, where you can search, favorite and reopen them."
  - question: "Which statement stores the result of a query as a table?"
    choices:
      - "create table franchise_summary as select ..."
      - "save table franchise_summary from select ..."
      - "insert table franchise_summary"
      - "select into table franchise_summary"
    answer: [0]
    explanation: "CREATE TABLE AS SELECT, often written CTAS, creates a table from a query result."
  - question: "Why does the lesson create the table with create or replace?"
    choices:
      - "To copy the table to another engine"
      - "So the statement can be run again without an error about an existing table"
      - "Because tables cannot be created any other way"
      - "To make the table temporary"
    answer: [1]
    explanation: "Without OR REPLACE a second run fails because the table already exists. With it the statement is safe to repeat."
  - question: "After you save a query, which new action becomes available in the SQL Editor?"
    choices:
      - "Repair run"
      - "Drop schema"
      - "Create alert"
      - "Publish dashboard"
    answer: [2]
    explanation: "An alert watches the result of a saved query, so Create alert stays disabled until the query is saved."
---
Good queries are worth keeping. In this lesson you save one, find it in the history and turn a result into a table.

## Save a query

1. Write a query in the **SQL Editor**.
2. Click **Save** (or press `Cmd+S`) and give it a name.
3. Open **Queries** in the sidebar. Your query is listed there. You can search it, mark it as a favorite and reopen it any time.

A saved query also unlocks the **Query Author** achievement, and once it is saved the editor enables **Create alert** so you can watch its result over time.

## Check the history

Open **Query History** in the sidebar. Each statement shows when it ran, how long it took, how many rows it returned and whether it finished or failed. Click a statement to reopen it in the SQL Editor. Failed statements show their error message under the query text, which makes the page a good place to learn from mistakes.

## Create a table from a result

`create table ... as select ...` stores a result as a new table. To keep the sample warehouse tidy, the blocks below write only to a scratch schema called `learn`. Running the first block creates the schema and the table:

```sql run
create schema if not exists learn;
create or replace table learn.franchise_summary as
select franchise, count(*) as lines, sum(quantity * unit_price) as revenue
from warehouse.main.sales_transactions
group by franchise
```

Query your new table like any other:

```sql run
select franchise, lines, revenue
from learn.franchise_summary
order by revenue desc
```

`create or replace` makes the statement repeatable: running it again rebuilds the table instead of failing.

## Find it in the catalog

1. Open **Catalog** in the sidebar.
2. Expand the catalog `warehouse`, then the schema `learn`.
3. Click `franchise_summary`. The **Overview** tab lists its columns and **Sample Data** shows the rows.

Creating a table unlocks the **Table Maker** achievement. It counts the distinct tables you created with `CREATE TABLE` or `CREATE TABLE AS` in the SQL Editor or an SQL warehouse, plus tables made with the Catalog's Create table dialog.

## Clean up

When you are done you can drop the practice table. Tables you create stay counted even after you drop them.

```sql run
drop table if exists learn.franchise_summary
```

## What you learned in this course

You can now explore tables, filter and sort, aggregate, join, work with dates and window functions, and save what you build. Next, learn how the tables behind these queries are produced in the **dbt basics** course.
