---
title: Extract fields with a schema
section: Extract and decide
summary: Describe the fields you want, extract them with rules that need no model, and read the value, the confidence and the citation of each.
minutes: 12
quiz:
  - question: "What does a schema field with an anchor rule do?"
    choices:
      - "It makes the field required"
      - "It finds a label in the text, such as Total due, and takes what follows it"
      - "It renames the column in a table"
      - "It sends the document to a model"
    answer: [1]
    explanation: "An anchor rule looks for one of its labels (case-insensitive) and takes the text after it as a token, a number, a date or an amount."
  - question: "You change a schema by removing a field that people use. Which version change does the system suggest?"
    choices:
      - "Patch, because only one line changed"
      - "Minor"
      - "Major, because the change can break results that people rely on"
      - "None, versions are never suggested"
    answer: [2]
    explanation: "Removing or retyping a field, or making a field required, can alter or break existing results, so it is a major change. A new optional field is minor and wording is patch."
  - question: "The extracted total has confidence 0.35 although it looks right. What is the most likely reason?"
    choices:
      - "The schema has too many fields"
      - "The quote for the value could not be found in the parsed text, or a validator failed"
      - "The document is in English"
      - "The project has no taxonomy"
    answer: [1]
    explanation: "A value that is not grounded in the text is capped at 0.40, and one that fails a validator at 0.30. Open the field's citation to see which it is."
---
A **schema** lists what to extract. Each field has a name, a type (`string`, `number`, `integer`, `boolean`, `date`, `enum`, `currency`, `array`, `object`), whether it is required, a description, and optionally validators and rules.

## A schema in a query

This schema has three fields. Each has an `anchor` rule: find the label, take what follows. The engine is `rules`, so no model is involved and the result is the same every time.

```sql run
select ai_extract(
  'Invoice number: INV-2041
Invoice date: 2026-03-14
Vendor: Acme GmbH
Total due: 1,344.70 EUR',
  '{"name": "invoice", "fields": [
      {"name": "invoice_number", "type": "string", "required": true, "rules": [{"kind": "anchor", "labels": ["Invoice number"], "take": "token"}]},
      {"name": "invoice_date", "type": "date", "rules": [{"kind": "anchor", "labels": ["Invoice date"], "take": "date"}]},
      {"name": "total", "type": "currency", "required": true, "rules": [{"kind": "anchor", "labels": ["Total due"], "take": "amount"}]}
  ]}',
  '{"engine": "rules", "input": "text"}'
) as result
```

The result has `values` (typed and ready to use), `fields` (for each field the value as written, the typed value, the confidence, the status and the citation), `missing_required`, `overall_confidence` and `needs_review`.

## Read one value

The result is JSON, so the `->>` operator picks parts of it. This pulls out the typed total and the confidence of that field:

```sql run
with r as (
  select ai_extract(
    'Invoice number: INV-2041
Total due: 1,344.70 EUR',
    '{"name": "invoice", "fields": [
        {"name": "invoice_number", "type": "string", "rules": [{"kind": "anchor", "labels": ["Invoice number"], "take": "token"}]},
        {"name": "total", "type": "currency", "rules": [{"kind": "anchor", "labels": ["Total due"], "take": "amount"}]}
    ]}',
    '{"engine": "rules", "input": "text"}') as j
)
select j->>'$.values.invoice_number' as invoice_number,
       j->>'$.fields.total.normalized_value' as total,
       j->>'$.fields.total.status' as status
from r
```

Change `Total due` in the text to `Amount` and run it again: the field becomes `missing`, because no label matched. That is the point of the status: a field that was not found says so instead of guessing.

## Choosing how to extract

| Engine | What it does | When to use it |
| --- | --- | --- |
| `rules` | Regular expressions, anchors, key and value lines, table cells and whole tables. No model. | Documents with a stable layout. Free, fast, repeatable. |
| `llm` | Asks a model through the AI Gateway, with a quote for every value. | Free-form documents, many layouts. |
| `hybrid` | Rules first, then the model for the rest, using agreement between the two as evidence. | The default when a model is available. |

Fields can override the engine, so a stable field can use a rule while a messy one uses the model.

## Keeping schemas under control

A saved schema version never changes. When you save a change the next number is suggested for you: a removed or retyped field is a **major** version, a new optional field is **minor**, a wording change is **patch**. A project default follows the latest version unless you pin one (`invoice@1.2.0`), and rolling back creates a new version with the old content.

You can keep the schema in a file and let a command do the versioning:

```yaml
kind: schema
name: invoice
body:
  name: invoice
  fields:
    - {name: invoice_number, type: string, required: true}
    - {name: total, type: currency, required: true}
```

`lakehouse docintel schemas push invoice.yaml --project Invoices` creates the schema, or adds a version when the body changed, and does nothing when it did not.
