---
title: Document and govern data
section: Govern and create
summary: Add comments and tags, set an owner and grant privileges so others can find and trust your tables.
minutes: 8
quiz:
  - question: "Why add a comment and tags to a table?"
    choices:
      - "To make queries run faster"
      - "To change the data"
      - "They are required by SQL"
      - "So people understand what the table is for and can find it"
    answer: [3]
    explanation: "Comments and tags are metadata. They make data discoverable and explain how to use it, they do not change the data or its speed."
  - question: "A grant lets a principal use an object. What does a principal represent?"
    choices:
      - "A user, group or service principal"
      - "A column"
      - "A SQL warehouse"
      - "A dashboard"
    answer: [0]
    explanation: "Grants are given to a principal such as a user, a group or a service principal."
  - question: "Where are the owner and the grants of a table shown?"
    choices:
      - "On the Jobs page"
      - "On the Permissions tab of the table"
      - "On the Lineage page"
      - "In the SQL Editor settings"
    answer: [1]
    explanation: "The Permissions tab shows the owner with the Owner role, the grants, and has a Grant button."
---
A table is only useful if people know what it contains and are allowed to use it. The catalog stores that information next to the table.

## Comments

1. Open a table and look at the **Comment** section of the **Overview** tab.
2. Click **Add comment**, or the pencil icon next to an existing comment, type the text and save it with the check mark or `Cmd+Enter`.
3. Each column in the table below has its own **Add comment** field too.

Write for a new teammate. A good table comment says what one row means, where the data comes from and how fresh it is. Check what one row of the table means before you describe it:

```sql run
select customer_id, count(*) as orders
from raw_orders
group by customer_id
order by orders desc
limit 3
```

Here a row of `raw_orders` is one order, and `customer_id` repeats. That belongs in the comment.

## Tags

**Tags** are key and value pairs such as `domain: sales` or `pii: false`. On the table or schema **Overview** tab click **Add tags**, enter a key and an optional value and confirm. Remove a tag with the small x on its chip.

Use a few consistent keys. Tags are useful as filters and as simple data classification.

## Owner

Every object has an owner. On the **Overview** tab of a table, the **About this table** section shows the owner, and the pencil icon next to it lets you change it. On a schema page the **Owner** is editable in the details panel. The **Permissions** tab lists the owner with the **Owner** role.

## Permissions

1. Open the **Permissions** tab of a table.
2. The owner is listed with the **Owner** role. Grants are listed below with the privilege and whether it was inherited from the schema or catalog.
3. Click **Grant**, enter a **Principal** such as `analysts`, tick the privileges and confirm.
4. Remove a direct grant with **Revoke**. Inherited grants must be revoked on the object they come from.

If there are no grants yet only the owner has access.

## Favorites

Star the objects you use daily. Favorites are personal, and a good first step towards a tidy workspace.

## Recap

- Comments and tags explain data, grants control who may use it.
- Check the data before you write the comment, so the description is accurate.
