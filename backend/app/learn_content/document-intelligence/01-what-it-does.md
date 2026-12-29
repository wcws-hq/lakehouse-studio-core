---
title: What document intelligence does
section: The idea
summary: The four steps from a file to a decision, and why every result carries a confidence, a citation and the exact versions that produced it.
minutes: 8
quiz:
  - question: "Which step turns a file into pages, text, tables and boxes?"
    choices:
      - "Classify"
      - "Parse"
      - "Decide"
      - "Review"
    answer: [1]
    explanation: "Parse reads the file into a canonical document: pages, blocks in reading order, tables and bounding boxes. The other steps work on that."
  - question: "Why does every extracted value come with a citation?"
    choices:
      - "To make the result larger"
      - "So a person can see where in the document the value came from, and so a value that is not in the document is not accepted"
      - "Because PDF files require it"
      - "To speed up parsing"
    answer: [1]
    explanation: "A citation is the page, the box and the exact quote. The quote must be found in the parsed text, which is also the defence against made-up values."
  - question: "A result was produced last month. What lets you reproduce it today?"
    choices:
      - "Nothing, results cannot be reproduced"
      - "The result records the schema, taxonomy and policy versions with their content hashes, the parser, the model and the options"
      - "The file name"
      - "The person who ran it"
    answer: [1]
    explanation: "Versions never change after they are saved, and each run records which ones it used, so you can run the same thing again or compare it with a newer version."
---
Document Intelligence reads files, pulls out the fields you care about, labels them, and decides what should happen next, with a person in the loop where the machine is unsure.

## Four steps

1. **Parse.** The file becomes pages, text, tables and the position of every line. PDFs (digital and scanned), Word, PowerPoint, Excel, HTML, images and plain text all end up in the same shape.
2. **Classify.** A **taxonomy** you write (invoice, contract, receipt) gives the document a label with a confidence.
3. **Extract.** A **schema** you write lists the fields (invoice number, date, total, line items). Each field gets a value, a typed value, a confidence, a citation and a status: found, missing or ambiguous.
4. **Decide.** A **policy** you write turns the results into actions: approve, send to a review queue, route, reject, start a job.

`process` runs all four. Each step also works alone, and each is available from the app, the REST API, SQL, the `lakehouse docintel` command and the Python SDK.

## Try the first step

Parsing needs no setup. This call reads plain text instead of a file, and returns it as markdown:

```sql run
select ai_parse_document_text('Invoice number: INV-2041
Invoice date: 2026-03-14
Total due: 1,344.70 EUR', '{"input": "text"}') as markdown
```

A real call takes a document from a catalog volume, a document id or the file's bytes instead of text. The result is cached by the file's content, so reading the same file twice costs nothing the second time.

## What makes the results trustworthy

* **Confidence** is built from what the model said, whether the quote is really in the document, whether the value passes your validators, and whether independent sources agree. A value that is not found in the text cannot score above 0.40.
* **Citations** show where each value came from, so a reviewer checks a value by looking, not by trusting.
* **Versions.** Schemas, taxonomies and policies are saved as numbered versions (`1.2.0`) that never change. Every result records the versions that made it.
* **No vendor lock.** A schema with rules extracts with no model at all. When a model is used it goes through the AI Gateway route `docintel`, and by default only models on this machine.

In the next lessons you will extract fields, write a policy, and then run the whole thing in the app.
