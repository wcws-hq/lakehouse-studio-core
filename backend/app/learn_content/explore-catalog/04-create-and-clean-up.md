---
title: Create and clean up
section: Govern and create
summary: Create a schema and a table from the catalog or with SQL, query them and drop them again.
minutes: 9
quiz:
  - question: "How do you create a new schema from the catalog?"
    choices:
      - "Edit the dbt project"
      - "It cannot be done in the catalog"
      - "Use the + menu above the tree, or Create on a catalog page, and choose Schema"
      - "Rename an existing table"
    answer: [2]
    explanation: "The Create menu offers Schema and Table. The dialog asks for the catalog and the new name."
  - question: "What is the difference between creating a table with the dialog and with CREATE TABLE AS?"
    choices:
      - "They are identical"
      - "The dialog creates a view"
      - "CREATE TABLE AS cannot be used in the editor"
      - "The dialog creates an empty table from column definitions, CREATE TABLE AS fills it from a query"
    answer: [3]
    explanation: "The Create table dialog takes a name and columns with types, so the table starts empty. CTAS creates and loads a table from a query result."
  - question: "You drop a table that dbt manages. What happens the next time dbt builds that model?"
    choices:
      - "dbt recreates it"
      - "dbt refuses to run"
      - "The project is deleted"
      - "Nothing, it is gone for good"
    answer: [0]
    explanation: "The model definition is in the project, so dbt recreates the table on the next build. The catalog warns about this in the drop dialog."
---
You can create objects from the catalog UI or with SQL. This lesson does both, always in a scratch schema called `learn` so the sample warehouse stays clean.

## Create a schema from the UI

1. Click the **+** (Create) button above the tree and choose **Schema**. On a catalog page you can also use **Create**, then **Schema in this catalog**.
2. Pick the catalog `warehouse`, enter a **Schema name** and click **Create**.

The page of the new schema opens. It shows **Overview**, **Details** and **Permissions** tabs.

## Create a table from the UI

1. On a schema page choose **Create**, then **Table in this schema**.
2. Enter a **Table name**, then define columns: a name and a type for each one. Click **Add column** for more.
3. Click **Create**.

The table starts empty. Types are database type names, for example `INTEGER`, `VARCHAR`, `DECIMAL(10,2)` or `TIMESTAMP`.

## Create a view with SQL

SQL is quicker when the data already exists. This view ranks customers by lifetime value. It goes in the scratch schema `learn`:

```sql run
create schema if not exists learn;
create or replace view learn.top_customers as
select customer_id, customer_name, region, lifetime_value
from warehouse.main.customer_orders
order by lifetime_value desc
limit 5
```

Query it like a table:

```sql run
select customer_name, region, lifetime_value
from learn.top_customers
order by lifetime_value desc
```

A view stores only the query, so it always shows the current data of `customer_orders`. Click the **refresh** button above the catalog tree to see `learn` appear, and open `top_customers` to see its columns and sample data.

## Drop objects

You can drop an object from the catalog: open it, use the three dots menu in the page header and choose **Drop table** or **Drop view** (a schema has **Drop schema**). The dialog explains what will be deleted. For an object managed by dbt it warns that dbt recreates it the next time it builds. To drop your practice view with SQL:

```sql run
drop view if exists learn.top_customers
```

## Recap

- The Create menu builds schemas and empty tables, SQL builds tables and views from queries.
- Practise in a scratch schema.
- Dropping is permanent, except for objects that dbt rebuilds.

## You finished the catalog course

You can now find data, inspect it, document it and create your own objects. Open the **Tutorials** tab on the Learn page for short, hands-on exercises.
