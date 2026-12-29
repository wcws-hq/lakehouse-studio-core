---
title: Explore lineage
section: Run and explore
summary: Follow data from raw tables to reports on the Lineage page and use it to judge the impact of a change.
minutes: 8
quiz:
  - question: "How does dbt know that customer_orders depends on stg_orders?"
    choices:
      - "From the ref('stg_orders') call in the model's SQL"
      - "From the file name"
      - "From the order of the files in the folder"
      - "From a manual list in the Lineage page"
    answer: [0]
    explanation: "Every ref and source call becomes an edge in the graph, which the Lineage page draws."
  - question: "raw_orders changes shape. Which of these are downstream of it and might break? Select all that apply."
    choices:
      - "stg_orders"
      - "customer_orders"
      - "revenue_by_region"
      - "sales_by_franchise"
    answer: [0, 1, 2]
    explanation: "raw_orders feeds stg_orders, which feeds customer_orders and then revenue_by_region. sales_by_franchise is built from the sales_transactions seed and is not affected."
  - question: "What does the Re-parse project button do on the Lineage page?"
    choices:
      - "Drops all tables"
      - "Re-reads the dbt project files and rebuilds the graph"
      - "Re-runs every model"
      - "Deletes the manifest"
    answer: [1]
    explanation: "It parses the project again so the graph reflects changes you made to models, sources or tests."
---
**Lineage** shows how data flows: which tables feed which models. dbt knows this because every `ref()` and `source()` call is a dependency.

## Open the Lineage page

1. Click **Lineage** in the sidebar.
2. The graph shows the whole project: sources, seeds, models and tests. The header counts the nodes and edges and shows when the dbt manifest was generated.
3. Scroll to zoom and drag to pan.
4. Use the **Show** chips to hide a node type, such as tests, so the model graph is easier to read.
5. Type in **Find a node** to jump to a resource by name.

Click any node to open its panel: the SQL code, its description and columns, and the lists of what is upstream and downstream of it.

## Read the graph in this project

Two chains run through the project:

```
raw_orders -> stg_orders -> customer_orders -> revenue_by_region
raw_customers -> stg_customers -> customer_orders
sales_transactions -> sales_by_franchise
```

Each arrow exists in the SQL. You can check the middle step yourself: `customer_orders` is built from completed rows in `stg_orders` joined to `stg_customers`.

```sql run
select c.customer_id, c.customer_name, count(o.order_id) as completed_orders
from stg_customers as c
left join stg_orders as o on o.customer_id = c.customer_id and o.status = 'completed'
group by c.customer_id, c.customer_name
order by c.customer_id
```

The result matches the `completed_orders` column of the mart:

```sql run
select customer_id, customer_name, completed_orders
from customer_orders
order by customer_id
```

## Impact analysis

Before you change a source or a model, open it on the graph and look at everything downstream. If you rename a column in `raw_orders`, `stg_orders` must change, and so must everything after it. If you change `sales_transactions`, only `sales_by_franchise` is affected. This takes seconds and saves broken reports.

Upstream tells you where a number comes from. When `revenue_by_region` looks wrong, follow its edges backwards to find the model that introduced the problem.

## Lineage in the catalog

Open **Catalog**, pick a table and click its **Lineage** tab for the same information next to the table's columns. The **Quality** tab shows the dbt tests that apply to it.

## Keep the graph current

The graph comes from the dbt manifest. After you edit the project files, click **Re-parse project** on the Lineage page to rebuild it.

## You finished the dbt course

You can now read a dbt project, run it from the app, understand tests and docs and trace lineage. Continue with **Build your first dashboard** to turn these tables into charts.
