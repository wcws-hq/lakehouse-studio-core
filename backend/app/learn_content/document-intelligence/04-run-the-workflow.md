---
title: Run the whole workflow
section: In the app
summary: Create a project, add a schema, a taxonomy and a policy, make them the defaults, process a document and read the result.
minutes: 15
quiz:
  - question: "What do the project defaults do?"
    choices:
      - "They set the language of the app"
      - "They say which schema, taxonomy, policy and review queue process uses when a call names none"
      - "They delete old documents"
      - "They choose the database"
    answer: [1]
    explanation: "Defaults make process a single call. A run can still name another schema, taxonomy or policy for itself."
  - question: "You upload the same invoice twice. What happens?"
    choices:
      - "Two documents are stored"
      - "The second upload is refused with an error"
      - "The existing document is returned: content is stored once"
      - "The first one is deleted"
    answer: [2]
    explanation: "Documents are stored by the hash of their content, so identical files are stored once and the result of an earlier identical run can be reused."
  - question: "A run has status needs_review. What does that mean?"
    choices:
      - "The run crashed"
      - "The policy sent the document to a review queue and a person has to look at it"
      - "The file is too large"
      - "The model is unavailable"
    answer: [1]
    explanation: "needs_review is not a failure. The run finished and its policy asked for a person, so an item is waiting in a queue."
---
Now use it for real. You will build the invoice workflow from the first lessons in a project of your own. Everything here can be done in the app or from a terminal; the steps show both.

## 1. Create a project

1. Open **Document Intelligence** in the navigation and choose **New project**.
2. Name it `Invoices`.

From a terminal: `lakehouse docintel project create Invoices -d "Supplier invoices"`.

## 2. Add a schema, a taxonomy and a policy

On the project's **Schemas**, **Taxonomies** and **Policies** tabs choose **New** and start from a template, or paste the bodies from the previous lessons. Then the editor checks them as you type.

* The schema `invoice` has the fields `invoice_number`, `invoice_date`, `vendor`, `total` and `line_items`.
* The taxonomy `document-types` has the labels `invoice`, `contract` and `receipt`.
* The policy `invoice-routing` flags large or unsure invoices for review and approves the rest.

Create a review queue named `manual-review` (on **Review**) before saving the policy, because the policy sends documents to it.

From a terminal the same thing is three commands: `lakehouse docintel schemas push schemas/invoice.yaml --project Invoices`, then `taxonomies push` and `policies push` for the other files.

## 3. Make them the defaults

On **Settings** pick the default schema, taxonomy, policy and review queue. With a taxonomy and a schema per label, one project can handle several kinds of document: each label can use its own schema.

From a terminal: `lakehouse docintel project defaults Invoices --schema invoice --taxonomy document-types --policy invoice-routing --queue manual-review`.

## 4. Process a document

1. On **Documents** drop an invoice (a PDF or an image) on the page.
2. Select it and choose **Process**.
3. Open the document. The page shows each extracted value outlined where it was found; the panel lists every field with its value, its confidence and its status. The header shows the label and the decision.

From a terminal: `lakehouse docintel process invoice.pdf --project Invoices`. The command prints the label, a table of fields and the decision with the rule that fired.

Things to check in the result:

1. A required field marked **missing**: is the label in the document spelled differently? Add an alias or a rule.
2. A value with low confidence: open its citation. Is the quote right? Did a validator fail?
3. The decision: does the rule that fired match what you would have done?

## 5. When something goes to review

If the policy flagged the document, the run finishes with the status `needs_review` and an item waits in the `manual-review` queue. The next lesson works that queue.

## Where each piece is stored

| What | Where |
| --- | --- |
| The original file | In this environment's data directory, once per content, encrypted when you turn that on |
| The parsed document | Cached next to it, keyed by file content, parser and options |
| Every run | The project's run list, with versions, usage and errors |
| The latest result per document | A Delta table in the catalog, `<catalog>.docintel.<project>`, for SQL, dashboards and Vyx |
