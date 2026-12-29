---
title: Tests and documentation
section: Test and document
summary: Protect your data with generic and singular tests, and document models in YAML and doc blocks.
minutes: 12
quiz:
  - question: "How does dbt decide that a test passed?"
    choices:
      - "A person approves it"
      - "The test query returns zero rows"
      - "The test query returns at least one row"
      - "The test query takes under a second"
    answer: [1]
    explanation: "A dbt test selects the rows that break the rule. No rows means no violations, so the test passes."
  - question: "Which generic test checks that every stg_orders.customer_id exists in stg_customers?"
    choices:
      - "not_null"
      - "accepted_values"
      - "relationships"
      - "unique"
    answer: [2]
    explanation: "relationships checks referential integrity between a column and a column in another model."
  - question: "Where does the singular test assert_no_negative_amounts live?"
    choices:
      - "In the macros folder"
      - "In the seeds folder"
      - "In schema.yml next to the model"
      - "In the tests folder as a SQL file"
    answer: [3]
    explanation: "A singular test is a SQL file in the tests folder that selects the rows that should not exist."
  - question: "Which are generic tests that ship with dbt? Select all that apply."
    choices:
      - "unique"
      - "not_null"
      - "accepted_values"
      - "assert_no_negative_amounts"
    answer: [0, 1, 2]
    explanation: "unique, not_null, accepted_values and relationships are built in. assert_no_negative_amounts is a singular test written for this project."
---
## Generic tests

You attach **generic tests** to columns in a YAML file. From `models/staging/_staging.yml`:

```yaml
- name: stg_orders
  columns:
    - name: order_id
      tests: [unique, not_null]
    - name: status
      tests:
        - accepted_values:
            arguments:
              values: [completed, pending, cancelled]
    - name: customer_id
      tests:
        - relationships:
            arguments:
              to: ref('stg_customers')
              field: customer_id
```

dbt ships four of them: `unique`, `not_null`, `accepted_values` and `relationships`.

## A test is a query for bad rows

Every test is a `select` that returns the rows that break the rule. **No rows means the test passes.** You can run the same checks yourself. Each query below should return no rows.

Duplicate order ids (`unique`):

```sql run
select order_id, count(*) as copies
from stg_orders
group by order_id
having count(*) > 1
```

Statuses outside the allowed list (`accepted_values`):

```sql run
select order_id, status
from stg_orders
where status is null or status not in ('completed', 'pending', 'cancelled')
```

Orders for customers that do not exist (`relationships`):

```sql run
select o.order_id, o.customer_id
from stg_orders as o
left join stg_customers as c on c.customer_id = o.customer_id
where c.customer_id is null
```

## Singular tests

A **singular test** is a SQL file in the `tests/` folder. This project has `tests/assert_no_negative_amounts.sql`:

```sql run
select order_id, amount
from stg_orders
where amount < 0
```

Use a singular test for a rule that does not fit a generic test.

## Where to see test results

- On **dbt Project**, the **Tests** group lists every test. Open one to see what it applies to and its severity.
- When you run `dbt test` or `dbt build` the results are saved. The **Catalog** shows them on the **Quality** tab of each table.
- A resource row in the project tree gets a colored dot for its last result.

## Document your models

Descriptions live in the same YAML files as tests. Longer text goes into a **doc block** in `models/docs.md`:

```
{% docs customer_orders %}
One row per customer with their completed order history.
{% enddocs %}
```

and the YAML references it with `description: '{{ doc("customer_orders") }}'`.

In the app, open the **Docs** tab on the dbt page. It shows the documentation coverage (how many columns have a description), the list of resources and the doc blocks. Click **Generate docs** to run `dbt docs generate`, which also adds the column types from the warehouse.

## Recap

- Generic tests go in YAML, singular tests go in `tests/`.
- A test returns the bad rows, so empty means pass.
- Descriptions and doc blocks turn the project into browsable documentation.
