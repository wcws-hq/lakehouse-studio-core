---
title: Find your data
section: Explore
summary: Browse catalogs, schemas and tables, and use search, favorites and recents to get back to what you use.
minutes: 7
quiz:
  - question: "In the catalog, what is the order of the hierarchy?"
    choices:
      - "Catalog, table, schema"
      - "Table, schema, catalog"
      - "Catalog, schema, table"
      - "Schema, catalog, table"
    answer: [2]
    explanation: "A catalog contains schemas and a schema contains tables and views. Full names read catalog.schema.table."
  - question: "You open a table and want it one click away next time. What do you do?"
    choices:
      - "Copy its name into a notebook"
      - "Create a dashboard"
      - "Drop and recreate it"
      - "Click the star next to its name to add it to Favorites"
    answer: [3]
    explanation: "The star adds the object to the Favorites tab on the catalog landing page."
  - question: "Which tabs does the catalog landing page offer? Select all that apply."
    choices:
      - "Suggested"
      - "Favorites"
      - "Recents"
      - "Billing"
    answer: [0, 1, 2]
    explanation: "The landing page lists Suggested objects, your Favorites and your Recents, with a filter box."
---
The **Catalog** is where you discover data. It organises everything in the warehouse as **catalogs**, **schemas** and **tables**, with views alongside the tables.

## Open the catalog

Click **Catalog** in the sidebar. The page has two parts:

- A **tree** on the left. Expand a catalog to see its schemas and a schema to see its tables. Type in **Type to search** to filter the tree. The refresh button reloads it, and the **+** menu creates a schema or table.
- The main area. With nothing selected it shows the landing page with three tabs: **Suggested**, **Favorites** and **Recents**, and a **Filter** box. Click an object name to open it.

Every object page starts with a breadcrumb, `Catalog Explorer > warehouse > main > ...`, so you can step back up.

## The sample warehouse

The tables you used in the SQL course live in the catalog `warehouse`, schema `main`. Ask the database the same question the tree answers:

```sql run
select table_schema, count(*) as objects
from information_schema.tables
where table_catalog = current_database() and table_schema not in ('information_schema', 'pg_catalog')
group by table_schema
order by table_schema
```

```sql run
select table_name, table_type
from information_schema.tables
where table_catalog = current_database() and table_schema = 'main'
order by table_name
```

Tables hold data. Views, such as the dbt staging models, store only a query.

## Favorites and recents

- Click the **star** next to an object name to favorite it. It appears on the **Favorites** tab.
- Every object you open is added to **Recents** with the time you last opened it.
- **Suggested** lists objects the catalog thinks are worth a look, with the reason.

Opening an object in the catalog unlocks the **Catalog Explorer** achievement.

## Try it

1. Open the catalog and expand `warehouse`, then `main`.
2. Click `sales_transactions`, then star it.
3. Go back to **Catalog** and check both **Recents** and **Favorites**.
