# Document Intelligence guide

This guide takes you from a folder of PDFs to a reviewed, measured, versioned document workflow. It follows the order you will meet things in: a first run in ten minutes, then the pieces you tune (schemas, taxonomies, policies), the people in the loop, how you know it works, how you run it at volume, and how you keep it under version control and move it between environments. The [Document Intelligence reference](/help/docintel) has the details of every engine, the confidence formula, privacy settings and how to plug in your own parts; [SQL functions for documents](/help/docintel-sql) covers `ai_extract` and friends.

Open **Document Intelligence** in the navigation ([/docintel](/docintel)). Everything on that page is also available from the REST API, the SQL functions, the `lakehouse docintel` command and the Python SDK, so you can start in whichever place suits you and move later.

## Quick start

You will build a small invoice workflow: read each invoice, pull out the number, date, vendor, total and line items, and send the large ones to a person. The same steps work in the app (the tabs of a project: Overview, Documents, Review, Schemas, Taxonomies, Policies, Evaluation, Batches, Settings) and from a terminal; the terminal version is shown because it is short and repeatable.

**1. Create a project.** A project holds the documents and everything that processes them.

```bash
lakehouse docintel project create Invoices -d "Supplier invoices"
```

**2. Describe what to extract.** Save this as `schemas/invoice.yaml`. The `rules` find values without any model, so this works on a machine with no model configured; when a model is available it also reads what the rules miss.

```yaml
kind: schema
name: invoice
description: Supplier invoices
body:
  name: invoice
  instructions: Amounts are in the invoice currency. Ignore the remittance slip.
  fields:
    - name: invoice_number
      type: string
      required: true
      rules:
        - {kind: anchor, labels: [Invoice number, Invoice no], take: token}
    - name: invoice_date
      type: date
      required: true
      rules:
        - {kind: anchor, labels: [Invoice date], take: date}
    - name: vendor
      type: string
    - name: total
      type: currency
      required: true
      rules:
        - {kind: anchor, labels: [Total due, Amount due, Total], take: amount}
    - name: line_items
      type: array
      fields:
        - {name: description, type: string}
        - {name: quantity, type: number}
        - {name: amount, type: currency}
      rules:
        - kind: table_column
          columns:
            description: [Description, Item]
            quantity: [Qty, Quantity]
            amount: [Amount, Line total]
```

```bash
lakehouse docintel schemas push schemas/invoice.yaml --project Invoices
```

**3. Say what kinds of document exist.** A taxonomy is a list of labels. Save it as `taxonomies/document-types.yaml` and push it the same way.

```yaml
kind: taxonomy
name: document-types
body:
  name: document-types
  labels:
    - {name: invoice, description: A request for payment, examples: ["Invoice INV-2041, total due 1,344.70 EUR"]}
    - {name: contract, description: An agreement between two parties}
    - {name: receipt, description: Proof that a payment was made}
  unknown: {mode: review, min_confidence: 0.6}
```

**4. Decide what happens next.** A policy turns results into actions. This one sends large or unsure invoices to the `manual-review` queue and approves the rest. Create the queue first, then push the policy; it names the queue, and the file works unchanged in every environment.

```bash
lakehouse docintel review create-queue Invoices manual-review --sla-hours 24
```

```yaml
kind: policy
name: invoice-routing
body:
  name: invoice-routing
  rules:
    - id: large-or-unsure
      name: Large or unsure invoices go to a person
      when: has_label("invoice") and (to_number(field("total", 0)) > 1000 or confidence < 0.8)
      then:
        - {type: flag_review, params: {queue: manual-review, priority: high, reason: Large or unsure invoice}}
      stop: true
    - id: approve-the-rest
      when: has_label("invoice")
      then:
        - {type: auto_approve}
  default:
    - {type: flag_review, params: {queue: manual-review, reason: Not an invoice}}
```

**5. Make them the project's defaults and run a document.**

```bash
lakehouse docintel taxonomies push taxonomies/document-types.yaml --project Invoices
lakehouse docintel policies push policies/invoice-routing.yaml --project Invoices
lakehouse docintel project defaults Invoices --schema invoice --taxonomy document-types --policy invoice-routing --queue manual-review
lakehouse docintel process invoice.pdf --project Invoices
```

The command uploads the file, parses it, classifies it, extracts the fields and applies the policy. It prints the label, every field with its confidence, and the decision with the rule that fired and why. In the app, drop the file on the **Documents** tab and press **Process**: the document view shows the page with every extracted value outlined where it was found.

**6. Review what needs a person.** `lakehouse docintel review next Invoices --claim` shows the next item with what the run proposed; `review accept` or `review correct --set total=1344.70` closes it. See [The review loop](#the-review-loop).

## How the pieces fit

| Piece | What it is | Where it is kept |
| --- | --- | --- |
| Project | A workspace for one kind of document, with defaults, a results table and retention rules | One per use case, such as Invoices |
| Document | A file, stored once by content, encrypted at rest when you turn that on | `doc_...` id |
| Parse | The file read into pages, text, tables and boxes. Cached by content and options | Part of the document |
| Schema | The fields to extract, with types, validators and optional rules | Versioned, `1.2.0` style |
| Taxonomy | The labels a document can have | Versioned |
| Policy | Rules that turn results into actions: approve, review, route, trigger a job | Versioned |
| Run | One recorded operation with its results, usage and the exact versions that produced them | `run_...` id |
| Review item | A document that needs a person, with what the run proposed | In a queue |
| Evaluation set | Documents with the answers you expect, and the quality bar | Per project |
| Batch | A whole folder, table or list processed with progress and retries | Per project |

Everything that produces a result records the exact schema, taxonomy and policy versions (and a hash of their content), the parser, the model and the options. You can always say which rules made a decision, and reproduce it.

## Schemas

A schema lists the fields you want. For each field choose a **type** (`string`, `number`, `integer`, `boolean`, `date`, `enum`, `currency`, `array`, `object`), say whether it is **required**, and describe it in a sentence: the description is what the model reads. Good descriptions beat clever rules.

* Add **aliases** for the other names a document uses (`Rechnungsnummer`, `Inv. #`), **examples** of real values, and **validators** (`pattern`, `enum`, `minimum`, `maximum`, `min_length`, `max_length`). A value that fails a validator is reported as such and its confidence is capped.
* Set `date_order` to `DMY` or `MDY` when your documents write `04/05/2026` one way; `auto` reads it from context.
* An **array of objects** extracts a table (line items, transactions). List its columns under `fields`; a `table_column` rule maps a table found in the document to those columns by header text.
* **Rules** extract without a model: `regex`, `anchor` (take what follows a label), `key_value`, `table_cell` and `table_column`. A schema with rules for every required field works offline and costs nothing. Without rules the model does the reading, and you can set `engine` on a single field to force one way.
* The **Schemas** tab edits a schema with checks as you type and can propose a first schema from a sample document (`POST /api/docintel/schemas/suggest`). Review what it proposes: it is a starting point.

Run it on one document from the terminal to check your work:

```bash
lakehouse docintel extract doc_0123456789ab --schema invoice --engine rules
```

**Versions.** A schema version never changes. Saving a changed schema creates the next version, and the editor tells you which number it suggests: a removed or retyped field, or a field that became required, is a **major** change, because it can alter or break results people rely on; a new optional field is **minor**; wording only is **patch**. Compare two versions with `lakehouse docintel schemas diff invoice 1.0.0 1.1.0`. A project default follows the latest version unless you pin one (`invoice@1.2.0`). To go back, `schemas rollback invoice 1.0.0` creates a new version with the old content; history is never rewritten.

## Taxonomies

A taxonomy is a flat or hierarchical list of labels (`finance/invoice`), each with a description and a few short example texts. Descriptions and examples are what the engines compare a document with, so write them as you would explain the label to a new colleague.

* **Unknown policy.** Decide what happens when no label is confident: use an `other` label, keep the best guess and send the document to review, or return nothing.
* **Multi-label and scope.** A document may carry several labels, or each page may be classified on its own, or the label may come from extracted field values.
* **Engines.** The model classifies from your descriptions at first. Every correction a reviewer makes becomes a training example; once enough exist, **Train** (on the Taxonomies tab) builds a model on this machine that is cross-validated and versioned. The default engine policy then uses it and asks the model only when it is unsure. A new model version is activated only when it is not worse than the current one, and **drift** shows when recent predictions stop looking like the training data.
* **Route by label.** `project defaults --route finance/invoice=invoice` picks the schema per label, so one project can handle invoices and contracts with different schemas.

## Policies

A policy is an ordered list of rules. Each rule has a `when` expression and a list of actions; `stop: true` ends the evaluation when it fires. `default` actions apply when no rule fires.

Expressions use a small safe language with no code execution. The values you will use most:

| In an expression | Means |
| --- | --- |
| `label`, `has_label("invoice")`, `label_confidence` | The classification |
| `field("total", 0)`, `conf("total")`, `is_set("vendor")`, `missing` | An extracted field (its typed value), its confidence, whether it was found, the required ones that are missing |
| `confidence` | The lowest confidence among the required fields that were found |
| `pii`, `pii_count`, `pages`, `language`, `filename` | Facts about the document |
| `to_number`, `contains`, `startswith`, `matches`, `days_between`, `today`, `len`, `min`, `max`, `round` | A fixed set of pure functions. A currency field is an amount and a currency: `to_number(field("total", 0))` reads the amount |

Actions: `auto_approve`, `flag_review` (to a queue, with priority, SLA and reason), `route` (to a queue, team, user or agent), `reject`, `trigger_job` (a job of this workspace, by name in a file), `webhook`, `write_table` (appends a row through the governed engine) and `notify`. Actions run as the person who ran the document, are audited, and each one's result is recorded.

**Try before you trust.** `lakehouse docintel decide --policy invoice-routing --facts facts.yaml` explains which rules fired and why, and executes nothing. The **Policies** tab has a simulator that applies a policy to sample facts or to documents you already processed. `process --dry-run` does the whole pipeline without carrying out any action or creating review items.

The `llm` section of a policy lets a model advise when no rule fired or confidence is low. It is off by default, always logged, limited to the action types you allow, never used for jobs, webhooks or table writes, and sees the facts, not the document text.

## The review loop

Anything a policy flags lands in a **review queue** as an item: the document, what the run proposed with confidences, why it was flagged, a priority, a due time if the queue has an SLA, and an assignee when the queue rotates people.

```bash
lakehouse docintel review next Invoices --claim        # the most urgent item, assigned to you
lakehouse docintel review accept rev_0123456789ab
lakehouse docintel review correct rev_0123456789ab --set total=1344.70 --set vendor="Acme GmbH"
lakehouse docintel review correct rev_0123456789ab --label finance/invoice
lakehouse docintel review reject rev_0123456789ab -m "Not for us"
```

In the app, the **Review** tab shows the queue next to the document with each value outlined on the page; click a value to see its quote and confidence, edit it, then accept or correct.

* **Nothing is overwritten by accident.** Every update carries the item's version. If a colleague changed the item meanwhile the server answers `version_conflict` and nothing is saved; reload and retry.
* **Corrections teach the system.** A corrected label becomes a training example for the taxonomy; every accepted or corrected field becomes calibration feedback, so confidence numbers become more honest over time; corrected values join the project's `reviewed` evaluation set, so quality is measured against real corrections. Corrections made outside a queue, from the document view, do the same.
* **Who may review.** `docintel.run` and the queue's access list (view, review, manage). Escalate an item to another queue or person when you are not the right reviewer.

## Evaluation

An **evaluation set** is a list of documents with the values and labels you expect and, optionally, a quality bar (thresholds). A **run** processes every document with the schema and taxonomy you choose, ignoring caches, and reports per-field accuracy and F1, label accuracy with a confusion matrix, how well confidence predicts correctness (calibration error), the share of values whose citation is really in the document, latency and tokens. Runs are stored with their exact versions and logged to MLflow under `docintel/<project>`.

Build a set from documents you have already checked (the Evaluation tab, or the `reviewed` set that review corrections fill automatically). Then:

```bash
lakehouse docintel eval run golden --project Invoices                       # start, follow, print metrics and the gate
lakehouse docintel eval run golden --project Invoices --schema invoice@1.3.0 --fail-under 0.92
lakehouse docintel eval compare evr_0123456789ab evr_ba9876543210           # what got better and what regressed
```

Use it to choose between a rules-only schema and a model, between two models, or between schema versions: the set stays the same and only what you evaluate changes.

**As a CI gate.** `eval run` exits 0 when every threshold is met, **4** when one is missed (the failing checks are printed) and 1 when the run itself failed. Thresholds come from the set and are replaced for one run by `--fail-under` (field F1 for a set with a schema, label accuracy for a taxonomy-only set), `--min-field-f1`, `--min-field-accuracy`, `--min-label-accuracy`, `--max-ece`, `--min-citation-precision` and `--max-p95-latency-ms`.

```yaml
# .github/workflows/schemas.yml (any CI works the same way)
- run: lakehouse docintel schemas push schemas/ --project Invoices --dry-run
- run: lakehouse docintel eval run golden --project Invoices --schema invoice --fail-under 0.92
  env: {LAKEHOUSE_URL: "${{ vars.STUDIO_URL }}", LAKEHOUSE_TOKEN: "${{ secrets.STUDIO_TOKEN }}", LAKEHOUSE_ENV: staging}
```

Give the CI token only what it needs, for example `docintel.read` and `docintel.run` (see [API token scopes](/help/security-guide#api-token-scopes)).

## Batches and watchers

A **batch** processes many documents: every file of a volume folder, the rows of a table that hold paths or URLs, an explicit list, or documents already in the project.

```bash
lakehouse docintel batch start Invoices --volume main.docs.inbox/2026 --pattern "*.pdf" --concurrency 4 --rate-per-minute 120 --wait
lakehouse docintel batch status bat_0123456789ab --items       # the documents that failed, with the reason
lakehouse docintel batch retry bat_0123456789ab                # run the failed ones again
```

* Progress is saved per document. After a restart the batch continues with exactly the documents that were not finished (`auto_resume`); a paused or interrupted batch continues with `batch resume`.
* Only temporary errors (a busy model, a network failure) are retried, up to `--max-attempts`. A corrupt or password-protected file fails once, with its reason.
* `--skip-processed` (the default) leaves out files that already have a result for the same versions, so running a batch twice costs nothing the second time. `--stop-on-error-rate 0.3` pauses the batch when that share fails after the first twenty documents.
* **Event-driven.** A watcher is a job with a file-arrival trigger on a volume folder; its `docintel` task processes the files that arrive. You can also post files to `POST /api/docintel/ingest` from a scanner, a mail gateway or a webhook. See [Jobs](/help/jobs).
* **Results table.** Each project appends one row per run to a Delta table (default `<catalog>.docintel.<project>`), with a `_latest` view of the newest row per document. Query it, build a dashboard on it, or give it to a Vyx space. `lakehouse docintel export Invoices -o results.csv` downloads it as CSV; row filters and masks apply to you as for any table.

## Configuration as code

Schemas, taxonomies and policies are plain files in git, and the server keeps the versions.

```bash
lakehouse docintel schemas pull invoice --project Invoices -o schemas/invoice.yaml
lakehouse docintel schemas push schemas/ --project Invoices --changelog "Added vendor"
lakehouse docintel schemas versions invoice --project Invoices
```

* A file has `kind`, `name`, an optional `project` and `description`, and the `body`. `pull` also writes the `version` it came from; `push` ignores it and creates the next one.
* `push` validates on the server, then compares with the latest version. An unchanged file reports `unchanged` and writes nothing, so the command is safe in a pipeline that runs on every commit. A changed file becomes a new version, numbered `auto`, `major`, `minor` or `patch`, or exactly as `--version 2.0.0`.
* In policy files, queues and jobs are written by name. The command turns names into ids for the server and ids back into names on `pull`.
* Validate without saving with `schemas validate FILES` (exit 1 if one is invalid) or `push --dry-run`.

## Environments, promotion and backups

Document Intelligence takes part in the same promotion as queries and jobs ([Environments](/help/environments)). The kinds are **Document Intelligence projects** (settings and review queues), **Document extraction schemas**, **Document taxonomies** and **Document decision policies**.

```bash
lakehouse promote --from dev --to staging --kinds docintel_projects,docintel_schemas,docintel_taxonomies,docintel_policies --preview
lakehouse promote --from dev --to prod --kinds docintel_schemas,docintel_taxonomies,docintel_policies --confirm prod --note "invoice schema 1.3.0"
```

* **The preview shows a diff** for every item: what the target has now against what promotion would write, including the version history that would be appended.
* **Versions travel with their numbers.** The versions the target lacks are appended, in order, with their changelogs; versions only the target has stay. If a version number exists in both with different content, or a missing version is lower than the target's newest, that item fails with a plain message instead of being rewritten. Promote from the environment that has the newer history, or give the source a version above the target's newest (`push --version 2.1.0`).
* **Names, not ids.** A project's defaults, a policy's queues and jobs, and a configuration's project are matched by name in the target. A reference that has no match fails that item and names what is missing. Promote projects together with their configurations; an apply writes the projects first and sets their defaults once the configurations exist.
* **What never travels.** Documents, parsed text, runs, results, review items, trained classifiers, access lists and secrets. A mapping (`--mapping`) renames catalogs and schemas inside policies and project settings (for example the results table); it never touches prompts or patterns in schemas and taxonomies.
* **Rollback.** A promotion keeps what it replaced, so `lakehouse promotions rollback ID --confirm prod` puts the previous state back. A configuration the promotion created is deleted. Versions are never deleted, so for a configuration the promotion added versions to, the rollback brings the previous content back as one more version (like `schemas rollback`) and the added versions stay in its history. Afterwards the target has versions the source lacks, so the preview lists that configuration as changed until the source gets a newer version; applying it again changes nothing.

**Backups and clones** include everything Document Intelligence stores: the database (projects, documents, parse index, versions, runs, queues, training and evaluation data, batches), the original files, parsed models, page images and trained classifiers. They are copied with the environment, so an environment restored from a backup shows the same documents and results. A clone that **excludes secrets** leaves out the key that encrypts stored documents; documents that were encrypted become purged in the copy (their results stay) because nobody can read them without that key. The Delta results tables are part of the warehouse copy.

## Governance and privacy

* **Permissions.** `docintel.read` to look, `docintel.run` to upload, process, review and run batches, `docintel.manage` to create or change projects, configurations and queues. Viewers can read; Editors can do all three. Projects, schemas, taxonomies, policies and queues have **access lists** (CAN_VIEW, CAN_USE or CAN_RUN, CAN_EDIT, CAN_MANAGE; reviewers need CAN_REVIEW on a queue; set them with **Manage access**). A schema, taxonomy or policy with no entries can be used by everyone who holds the permission, and once anyone is listed only the people and groups listed (and administrators) reach it. A project or a review queue with no entries belongs to its creator and the administrators until it is shared (others see it read only when the workspace shows items to everyone). A schema, taxonomy, policy or queue inside a project needs the project's level as well as its own list, so listing someone on a schema does not open a project they are not on. Lists leave out what the caller may not see, a deny rule beats every grant, and batches, job tasks and SQL functions run as the person who started them. Deleting a project removes the access lists of the project and everything in it. Every entry appears in the access review report and its CSV (source `object`, the level, and `docintel-project:ID` or the like as the scope).
* **API tokens** carry the scopes `docintel.read`, `docintel.run` and `docintel.manage`. A scoped token never gets more than its owner has.
* **Where text goes.** Document text reaches a model only through the AI gateway route `docintel`, and by default only to models on this machine. An administrator must turn on **Document Intelligence: allow external models** (Settings) before a cloud model sees a document; until then the call fails with `external_model_blocked` rather than sending anything. Schemas with rules, and a trained local classifier, never use a model.
* **Untrusted text.** Documents are treated as data. Text inside a file that tells the model to ignore its instructions cannot add fields or change the shape of the result, and a value is accepted only when its quote is found in the document.
* **Personal data.** Detection reports entity types and counts per document and page and feeds policies through `pii` and `pii_count`. A parse option redacts it from stored text, and a project setting stores only redacted text. Extraction can redact the text it sends to a model.
* **Retention and purge.** A retention period in the workspace or project settings removes documents, parsed text and, if you choose, results after a number of days. A purge previews what it removes and asks you to type a sentence; a tombstone keeps name, hash and size for the audit trail.
* **Audit and quotas.** Every run, change, review action, purge and watcher change is in the audit log (`docintel.*`). Pages per day and tokens per day are quotas ([Governance](/help/governance)). Outbound webhooks can subscribe to `docintel.completed`, `docintel.review_needed`, `docintel.failed` and `docintel.decision`.

## SQL

The DuckDB engine has `ai_parse_document`, `ai_parse_document_text`, `ai_extract`, `ai_classify`, `ai_decide` and `ai_generate`, so a query can read documents named by a volume path, a document id, a BLOB column or plain text. A schema, taxonomy or policy is a stored one (by name or id) or inline JSON:

```sql
SELECT path, ai_extract(path, 'invoice')->>'$.values.total' AS total
FROM invoice_files;   -- a table with one volume path (catalog.schema.volume/folder/file.pdf) per document
```

They run as you, through the same limits and gateway as everything else; see [SQL functions for documents](/help/docintel-sql) for signatures, options and examples. For results you have already produced, query the project's results table instead of calling a function again.

## Vyx and agents

* **Vyx.** Add the project's results table (and its `_latest` view) to a Vyx space like any other table ([Vyx](/help/vyx)). Then people can ask "which vendors had invoices over 5,000 in March?" or "how many documents are waiting for review?" and get SQL, a result and a chart; row filters and masks apply. Vyx mostly reads results; on DuckDB it can also call the document SQL functions for a question about the content of one document (they run as you and spend model tokens, and a file path is never read as a table).
* **Agents and MCP.** The workspace tools `docintel_parse`, `docintel_extract`, `docintel_classify` and `docintel_process` let an agent read a document, fill a stored schema, classify it or run it through a project (with `dry_run` to see the decision without acting). They need `docintel.run`, name the project and take either a document id or a source (a volume path or an https URL), and return values with confidences and citations rather than prose. An MCP client sees them in `tools/list` only when its token and account may run them. An agent gets them through an MCP server entry for this workspace's own `/mcp` endpoint (AI Gateway, MCP servers; a loopback address needs `LAKEHOUSE_FETCH_ALLOW_HOSTS`) with a token as the bearer secret: the tools then run as that token's owner for everyone who may use the server, so use a token with only the `docintel.read` and `docintel.run` scopes and give the server an access list. Calls are audited under the token's owner, with `via: mcp`.
* **Jobs.** Put a `docintel` task in a job to process a volume folder on a schedule or when files arrive.

## REST API

All routes are under `/api/docintel` (the OpenAPI document is at `/api/docs`, and the generated Python client has a function per route). Errors are `{"detail", "code", "details", "retryable"}` with the HTTP status of the code.

```bash
curl -s -H "Authorization: Bearer $LAKEHOUSE_TOKEN" -F project_id=prj_0123456789ab -F file=@invoice.pdf \
     http://localhost:8000/api/docintel/documents
curl -s -H "Authorization: Bearer $LAKEHOUSE_TOKEN" -H "Content-Type: application/json" \
     -d '{"project_id": "prj_0123456789ab", "document_id": "doc_0123456789ab"}' \
     http://localhost:8000/api/docintel/process
```

`POST /process` answers 200 with the finished run for a small document, or 202 with a queued run for a large one (poll `GET /runs/{id}` or follow `GET /runs/{id}/events`). Lists answer `{"items", "total", "limit", "offset"}`. `GET /eval/runs/{id}/gate?fail=true` answers 412 when a threshold is missed.

## Command line and SDK

The commands are in [Command line and SDK](/help/sdk-cli#docintel); the ones you will use daily:

| To | Run |
| --- | --- |
| Process a file | `lakehouse docintel process invoice.pdf --project Invoices` |
| Change a schema | edit the file, then `lakehouse docintel schemas push schemas/ --project Invoices` |
| Work the queue | `lakehouse docintel review next Invoices --claim`, then `review accept` or `review correct` |
| Gate a release | `lakehouse docintel eval run golden --project Invoices --fail-under 0.92` |
| Process a folder | `lakehouse docintel batch start Invoices --volume main.docs.inbox/2026 --wait` |
| Get the results | `lakehouse docintel export Invoices -o results.csv` |

In Python, `Client.docintel` has the same operations (`lh.docintel.process("Invoices", path="invoice.pdf")`).

## Troubleshooting

Every failure carries a stable code. The message says what to do; this table says where to look.

| Code or symptom | Meaning and what to do |
| --- | --- |
| `schema_invalid`, `taxonomy_invalid`, `policy_invalid` | The body is wrong; the message names the field. `push --dry-run` or `validate` shows it without saving |
| `expression_invalid` | A policy `when` does not parse. The Policies tab checks an expression as you type and lists the variables and functions |
| `file_too_large`, `too_many_pages`, `unsupported_type` | The file is over the size or page limit (project settings can change it within the workspace ceiling) or is not a supported type. The type is detected from content, not the name |
| `encrypted_pdf` | The PDF has a password. Remove it, or pass the password in the parse options for that call (it is never stored) |
| `decompression_bomb`, `corrupt_file`, `parse_failed` | The file is damaged or unsafe and was refused before parsing |
| `parse_timeout`, `parser_unavailable`, `ocr_unavailable` | Layout analysis or OCR did not finish or is not installed. Retryable. Try `--strategy fast` for a digital PDF; install Tesseract or use the default OCR for scans |
| `model_unavailable`, `model_failed`, `model_output_invalid` | No model answered, or it did not follow the schema. Check the `docintel` route in the AI Gateway. Rules-only schemas and `--engine rules` need no model |
| `external_model_blocked` | The route points at a cloud or remote model and external models are off. Use a local model, or ask an administrator to allow external models |
| `quota_exceeded` | A daily pages or tokens quota is used up. Retryable tomorrow, or an administrator raises it |
| `version_conflict` | A review item or a configuration version changed under you. Reload and retry; for a version, choose a number above the latest |
| `forbidden` | You lack the permission or object access named in the message |
| A field is `missing` although it is on the page | Look at the parsed text (`parse --markdown`): scanned pages need OCR (`--strategy ocr`). Add an alias or a rule for the label the document uses |
| A rules value includes the text of the next lines | A rule takes what follows its label up to the end of that line. Where the parser joined several lines into one paragraph, lines that stand clearly apart on the page (a form or an invoice header) are still read one by one; set the type of the field (number, date, amount) or add a `regex` rule with the end of the value when the lines sit tight |
| Confidence is low on a correct value | The quote could not be matched in the text, or a validator failed. Open the field's citation; calibration improves after about thirty reviewed samples per field |
| Everything goes to review | The policy's threshold is stricter than the confidence you get. Simulate the policy on processed documents and adjust, or improve the schema |
| A promotion item fails with "has diverged" or "cannot be added" | The same version number has other content in the target, or the source has a version that is missing in the target but lower than the target's newest. Versions are never rewritten or inserted below the newest. Promote from the environment that has the newer history, or give the source a version above the target's newest (`push --version`) |
| A promotion item fails with "does not exist in this environment" | A queue, job, project or schema it refers to is missing in the target. Promote the project and its configurations together, and create the job first |
