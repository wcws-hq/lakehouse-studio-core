---
title: Process a whole folder with SQL
section: In SQL
summary: Call ai_extract, ai_classify and ai_decide from a query, read the JSON they return, and see what a failed document looks like and what a statement costs.
minutes: 12
quiz:
  - question: "One document in a folder cannot be read. What does a query that calls ai_extract over the folder do?"
    choices:
      - "The whole query fails with that document's error"
      - "The row gets an error field with a code such as not_found and every other row is answered"
      - "The row is silently left out of the result"
      - "The query waits until the document is fixed"
    answer: [1]
    explanation: "Errors are values. A failed row carries {\"error\": {\"code\", \"message\"}} and the successful rows carry \"error\": null, so you can filter with j->>'$.error' IS NULL."
  - question: "You run the same extraction query over the same files a second time. What is the cost?"
    choices:
      - "The same as the first time"
      - "Nothing is reused, because SQL results are never stored"
      - "Parses and results are cached by content, so the second run reports cache hits instead of new model calls"
      - "Twice as much, because the query runs once for the preview and once for the result"
    answer: [2]
    explanation: "Parses are cached by the file's bytes and the parser version, and extraction and classification results by the content, the exact schema or taxonomy version, the options and the model. Identical rows in one statement are computed once."
  - question: "What does ai_decide do with the actions of a policy?"
    choices:
      - "It executes them, so a query can route documents"
      - "Nothing: it only reports the outcome and the actions the policy would take, so a query can be repeated safely"
      - "It executes only the actions that write to a table"
      - "It sends them to a webhook"
    answer: [1]
    explanation: "ai_decide is always a dry run. To act on a decision, process the documents through a project or a job."
---
Everything in the earlier lessons is also available as SQL functions, so one statement can process a whole volume folder. This lesson uses text you type in, because the practice warehouse has no volume; the folder form is shown in plain blocks that you run in your own workspace.

## A folder in one statement

A volume path is the document, so a table of paths becomes a table of results. Run this in the SQL editor against your own volume:

```sql
with r as materialized (
  select file as path, ai_extract(file, 'invoice') as j
  from glob('/Volumes/main/docs/inbox/*.pdf') t(file)
)
select path,
       j->>'$.values.invoice_number' as invoice_number,
       (j->>'$.values.total.amount')::double as total,
       j->>'$.error.code' as error_code
from r;
```

`invoice` is the name of a stored schema. Documents are processed in parallel, and a document that was already parsed or extracted with the same schema version is answered from the cache.

## Many rows at once

The same call works over any column of text. Three small invoices go through one statement here, with the rules engine so that no model is involved:

```sql run
with docs(id, body) as (
  values
    (1, 'Invoice number: INV-1001
Total due: 120.00 EUR'),
    (2, 'Invoice number: INV-1002
Total due: 99.50 EUR'),
    (3, 'A letter that is not an invoice')
), r as materialized (
  select id, ai_extract(body,
    '{"name": "invoice", "fields": [
        {"name": "invoice_number", "type": "string", "rules": [{"kind": "anchor", "labels": ["Invoice number"], "take": "token"}]},
        {"name": "total", "type": "currency", "rules": [{"kind": "anchor", "labels": ["Total due"], "take": "amount"}]}
    ]}',
    '{"engine": "rules", "input": "text"}') as j
  from docs
)
select id,
       j->>'$.values.invoice_number' as invoice_number,
       j->>'$.fields.total.normalized_value' as total,
       j->>'$.fields.total.status' as total_status
from r
order by id
```

Row 3 is not an error: its fields are `missing`. A field that is not in the document says so instead of guessing.

## Errors are values

When a document itself cannot be processed, the query still finishes. Point the function at a volume path that does not exist:

```sql run
select ai_extract('main.nothing.here/missing.pdf',
  '{"name": "s", "fields": [{"name": "total", "type": "currency"}]}',
  '{"engine": "rules", "input": "path"}')->>'$.error.code' as error_code
```

The code is `not_found`. Filter with `j->>'$.error' is null` to keep the good rows, and group by `j->>'$.error.code'` to see what went wrong across a folder.

## Decide in SQL

`ai_decide` takes the result of an extraction or classification, or facts you write, and a policy. It reports the outcome and the actions without doing any of them:

```sql run
select ai_decide(
  '{"label": "invoice", "fields": {"total": 1500}}',
  '{"name": "p", "rules": [
      {"id": "large", "when": "to_number(field(\"total\", 0)) > 1000",
       "then": [{"type": "flag_review", "params": {"reason": "Large invoice"}}]}
  ]}') as decision
```

The outcome is `review` and the rule that fired is listed with the values it read.

## What a statement costs

Every statement that calls a function records its calls, cache hits, pages parsed, tokens and errors on its row in Query History. The editor shows the same summary under the result. In **Query history** the **Uses AI** filter lists only these statements. The workspace limits on tokens and pages per day apply, and an administrator can cap the calls of one statement in Settings, Compute, Document Intelligence in SQL.

## Where the functions run

They run on the DuckDB engine. On PostgreSQL, Spark and the other engines a call with constant arguments is computed first and pasted in; a call over a column is refused with a message that says to copy the paths into a DuckDB table. See the SQL functions page of the Help center for the options of every function.
