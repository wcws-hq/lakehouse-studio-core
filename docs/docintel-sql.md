# Document Intelligence in SQL

Parse, extract from, classify and route documents with plain SQL functions. (The Databricks text functions `ai_query`, `ai_gen`, `ai_summarize` and the others are in [AI functions in SQL](/help/ai-functions); they share the model gate, the AI governance policy and the call limits described here.) They work over the rows of a query, so one statement can process a whole volume folder: `SELECT path, ai_extract(path, 'invoice') FROM ...`. The functions are available in the SQL editor, notebooks (`sql()`), dashboards, jobs, alerts, Vyx and dbt models. They run as you, with your permissions, and go through the same model gate, daily limits and caches as the Document Intelligence pages and API.

## The functions

| Function | Returns | What it does |
| --- | --- | --- |
| `ai_parse_document(content [, options])` | JSON | The canonical parsed document (`docintel.document/v1`): pages, blocks with boxes, tables, markdown and text, plus `document_id`. |
| `ai_parse_document_text(content [, options])` | text | The markdown of the document. NULL when it cannot be parsed. |
| `ai_extract(content, schema [, options])` | JSON | Typed fields in the Databricks shape (`response`, `error_message`, `metadata`), and the same result as Document Intelligence keeps it (`docintel.extraction/v1`: `values`, `fields` with confidence and citations). |
| `ai_classify(content, labels [, options])` | JSON | Labels in the Databricks shape (`response`, `error_message`, `metadata`), and the same result as Document Intelligence keeps it (`docintel.classification/v1`: `labels`, `scores`, rationale). |
| `ai_decide(result, policy [, options])` | JSON | The outcome and planned actions of a decision policy (`docintel.decision/v1`). Always a dry run. |
| `ai_generate(prompt [, model])` | text | `ai_gen` with an optional model alias. NULL for a prompt that fails. |
| `ai_gen(prompt)` | text | The Databricks name: an answer from the governed chat model. A prompt that fails fails the statement. |

Autocomplete and signature help for all of them are in the SQL editor. The same list, with examples, is served by `GET /api/sql/ai-functions`.

## Arguments

**content** (before this release called `source`; the parameter is positional in nearly every query) is one of:

* a volume path, `catalog.schema.volume/folder/file.pdf` or `/Volumes/catalog/schema/volume/folder/file.pdf`;
* a document id (`doc_0123456789ab`) of a document in a project you may run in;
* the bytes of a file (a BLOB, for example from `read_blob` of a volume file or a binary column);
* plain text. A string that is none of the above is the document itself, so `ai_classify(ticket_body, 'intents')` works on a text column.

Only volumes are read: a path outside a catalog volume, a URL or a server file is refused. If a text value happens to look like a path, set `{"input": "text"}` in the options; `{"input": "path"}` forces the other reading.

**schema**, **taxonomy** and **policy** are either a stored configuration (its id, its exact name, or `id@1.2.0` for a fixed version) or the configuration as JSON text, for example `'{"name": "s", "fields": [{"name": "total", "type": "currency"}]}'`. The JSON follows the bodies described on the Document Intelligence pages. An invalid or unknown configuration fails the statement with a message, because every row would fail the same way.

For `ai_extract` and `ai_classify` the forms of Databricks work, so a query written for Databricks runs here: `'["invoice_id", "total"]'` names string fields, `'{"total": {"type": "number", "description": "Total amount"}, "status": {"type": "enum", "values": ["paid", "open"]}}'` gives types (`string`, `integer`, `number`, `boolean`, `enum` with its values under `values` or `labels`, and nested `object` with `properties` and `array` with `items`), `'["urgent", "not_urgent"]'` names labels (2 to 500), and `'{"billing": "Payment or refund issues", "security": "Leaks and logins"}'` names labels with descriptions. The options go in the third argument, `options => MAP {'version': '2.1', 'enableConfidenceScores': 'true'}` (a DuckDB `MAP`; Databricks writes `map('version', '2.1')`) or as JSON text. See [AI functions in SQL](/help/ai-functions#ai_extract-and-ai_classify-in-the-databricks-shape) for the result and the option keys.

**options** is a MAP or JSON text. It takes the options of the operation (`ExtractOptions` such as `engine`, `model`, `second_pass`; `ClassifyOptions` such as `rationale`, `top_k`; `ParseOptions` such as `strategy`, `max_pages`) and these call options:

| Key | Meaning |
| --- | --- |
| `project` | project id or name that keeps the documents and runs. Default: the project of the schema, taxonomy or policy, otherwise your private project `sql-<your user name>`, created on first use and visible to you and administrators only. |
| `parse` | `ParseOptions` of the parse step (`ai_extract`, `ai_classify`). |
| `concurrency` | documents processed at once by this call, at most the workspace setting. |
| `timeout_seconds` | time limit per document, at most the workspace setting. |
| `retries` | extra attempts after a transient failure, 0 to 5 (default 2). |
| `input`, `filename` | how to read the first argument (`auto`, `text`, `path`) and a file name for a BLOB whose type cannot be told. |

A misspelled option is an error, never ignored. Build options with `to_json({'engine': 'rules'})` or write the JSON text.

## Reading the results

The JSON functions return one JSON text per row, typed `JSON`. Use the DuckDB JSON operators:

```sql
SELECT path,
       ai_extract(path, 'invoice')->>'$.values.total'                    AS total_text,
       (ai_extract(path, 'invoice')->>'$.values.total.amount')::DOUBLE    AS total,
       ai_extract(path, 'invoice')->'$.fields.total.citations[0]'          AS where_found
FROM files;
```

The result of `ai_extract` and `ai_classify` has the Databricks keys (`response`, `error_message`, `metadata`: `$.response.total.value`, `$.response[0].value`) and, next to them, the Document Intelligence result. Both are in the same JSON: nothing that read `values`, `fields`, `labels` or `error` had to change. `values` holds the typed values; `fields.<name>` has `value`, `normalized_value`, `confidence` and `citations` (page, box and quote). A `currency` field such as `total` is an object, `{"amount": 1344.7, "currency": "EUR"}`, so read the number with `$.values.total.amount`; a `number` field is the number itself. To use an alias in a WHERE clause, put the call in a CTE and materialize it so it runs once:

```sql
WITH r AS MATERIALIZED (SELECT path, ai_extract(path, 'invoice') AS j FROM files)
SELECT path, (j->>'$.values.total.amount')::DOUBLE AS total FROM r WHERE j->>'$.error' IS NULL;
```

Typed columns in one step: `from_json(j, '{"values": {"total": {"amount": "DOUBLE"}, "invoice_number": "VARCHAR"}}')`.

### Errors are values

A document that fails does not fail the query. Its result is `{"response": null, "error_message": "...", "error": {"code", "message", "retryable", "details"}}` (`ai_extract`, `ai_classify`) or `{"error": ...}` (the others), and successful rows carry `"error": null` and `"error_message": null`. Filter with `j->>'$.error' IS NULL`, inspect with `j->>'$.error.code'`. The codes are those of Document Intelligence (`not_found`, `unsupported_type`, `corrupt_file`, `parse_failed`, `model_failed`, `quota_exceeded`, `external_model_blocked`, ...) and four that exist only in SQL:

| Code | When |
| --- | --- |
| `timeout` | the document took longer than `timeout_seconds` |
| `statement_limit` | the statement already made the most calls the workspace allows |
| `cancelled` | the statement was cancelled before the row ran |
| `skipped` | an earlier row showed that every row would fail the same way (`quota_exceeded`, `external_model_blocked`), so no call was made |

`ai_parse_document_text` returns NULL on error (text has no error field); the History entry of the statement reports the first message. `ai_generate` returns NULL for a prompt that fails, but when no model can answer any prompt (none is configured in AI Gateway, or external models are blocked) the statement fails with that message instead of returning a NULL per row. A NULL input gives NULL. `ai_decide` passes an upstream `error` through unchanged.

## What a call costs and how it is made

* **Batched and parallel.** The engine hands rows over in vectors of up to 2048. Identical rows (same document, configuration and options) are computed once. The distinct ones run concurrently, bounded by `concurrency`.
* **Cached by content.** Parses are cached by the file's bytes, parser version and options; extraction and classification results by the content, the exact schema or taxonomy version, the options, the model and the prompt version. Running a query again, or a second query over the same files, reports `cache_hits` instead of spending tokens and pages.
* **Retries.** Transient failures (`fetch_failed`, `model_unavailable`, `model_failed`, `model_output_invalid`) are retried with backoff; timeouts are not.
* **Limits.** The daily token and page limits of the workspace and of your account apply. When the token limit is already used up the statement is refused up front; if it runs out mid-statement the remaining rows are `skipped`. Settings (Document Intelligence): documents processed at once, time limit per document, and the most calls per statement (default 5000).
* **Governed.** Calls run as you and need `docintel.run` (`ai_decide` only `docintel.read`). The document must be readable by you (volumes, your projects). In the SQL editor, row filters and column masks apply to the table you select from, because the functions receive the values the query already sees: a masked path or masked text is what gets processed, and a row you cannot see is never processed or registered. Files in a volume are not governed: anyone who may read the volume can process any file in it by its path. A restricted user is refused on engines that cannot enforce data policies (chDB). Models go through the AI Gateway route `docintel`; with the external-model switch off, documents only reach models that run on this machine.
* **Other engines.** On PostgreSQL, chDB, Spark and Unity Catalog only calls with constant arguments work: they are computed before the statement is sent and replaced by the result (quoting follows the engine). A call over a column or any other expression is refused before it reaches the engine, with the advice to run the statement on DuckDB. Plain `EXPLAIN` shows the call as `NULL` and never parses a document or calls a model; `EXPLAIN ANALYZE` really runs it.
* **Recorded.** Every statement that calls a function stores what it spent on its Query History row: calls, rows, deduplicated rows, cache hits, pages parsed, tokens in and out, errors and the first error message. The editor shows a summary under the result and History shows it in the statement's details; `GET /api/history?uses_ai=true` lists only statements that used the functions. Each processed document also writes a run in its project (audit and reuse).
* **EXPLAIN never calls a model.** The functions are not folded at plan time. `EXPLAIN ANALYZE` runs them.
* **Cancel.** Cancel in the editor stops the statement on the server: DuckDB is interrupted and calls waiting on models stop. The statement time limit stops them the same way. A cancelled call returns after the model calls in flight are dropped, not after the query would have finished.

## Engines

| Engine | Support |
| --- | --- |
| DuckDB | Full: over table columns, in views, `CREATE TABLE AS`, Delta writes, notebooks, dashboards, jobs, Vyx. |
| dbt (DuckDB) | Full, in models run from the dbt page or a job. See below. |
| PostgreSQL, Spark, chDB, Unity Catalog (OSS) | Calls with constant arguments, for example `SELECT ai_classify('some text', '{...}')`, are computed before the statement is sent and replaced by the JSON text. A call over a column is refused with a message that says to run it on DuckDB or copy the paths into a DuckDB table first. Under EXPLAIN each call is shown as NULL. |
| Serverless pools and remote workers | Not available: the statement runs on another host that has no access to the models. |

A view or table that stores the result of a function is an ordinary DuckDB object. A view calls the function again every time it is queried; materialize with a table to pay once.

## In dbt

The generated profile of each environment, and `backend/dbt_project/profiles.yml`, load the plugin `app.docintel.sqlfuncs.dbt_plugin`, which registers the same functions in dbt's connection. dbt is a separate process without the server's secrets, so the plugin sends each vector of rows (at most 4096 rows and 4 columns per call) to `POST /api/sql/function-callback` with a credential minted for the run. The credential is 256 random bits, valid for the run and 24 hours at most, kept only as a hash by the server, held by one API instance (an environment's credential is refused by another), accepted on that one route from this machine only, never written to logs, run records or the audit log, and dead once the run ends or is cancelled (a bogus or expired one gets 401). It names the person the run acts as and the token scopes the run started with, so a token without `docintel.run` cannot process documents through dbt. dbt runs one at a time per environment (the warehouse lock; the same selection started twice is queued, not refused, and the order is not first in, first out). **Row filters and column masks are not applied inside a dbt run:** dbt reads its tables with its own connection, so someone who may run dbt code (`code.execute`) can read the raw rows of the source table, process the documents behind them and write the result to a table that carries no policy. Treat dbt access as trusted, as the [governance guide](/help/governance) says of the command line.

```sql
-- models/marts/invoice_totals.sql
{{ config(materialized='table') }}
with r as materialized (
    select path, ai_extract(path, 'invoice') as j from {{ source('docs', 'invoice_files') }}
)
select path, (j->>'$.values.total.amount')::double as total, j->>'$.error.code' as error_code from r
```

A project checked out from a Git folder that brings its own `profiles.yml` needs `plugins: - module: app.docintel.sqlfuncs.dbt_plugin` under its output, and a dbt command started by hand needs `PYTHONPATH=backend` and the credential variables, which only a run started from Studio sets (`LAKEHOUSE_SQL_CALLBACK_URL`, `LAKEHOUSE_SQL_CALLBACK_TOKEN`); without them a model that calls a function fails with a message that says so.

## Examples

```sql
-- classify a folder against a stored taxonomy
SELECT file AS path, ai_classify(file, 'doc-types')->'$.labels[0].label' AS label
FROM glob('/Volumes/main/docs/inbox/*.pdf') t(file);

-- extract, decide and route in one statement
WITH x AS MATERIALIZED (SELECT path, ai_extract(path, 'invoice') AS e, ai_classify(path, 'doc-types') AS c FROM files)
SELECT path, ai_decide(json_object('extraction', e, 'classification', c), 'invoice-routing')->>'$.outcome' AS outcome FROM x;

-- the same without any stored configuration, on text
SELECT ai_decide('{"label": "invoice", "fields": {"total": 1500}}',
                 '{"name": "p", "rules": [{"id": "big", "when": "fields.total > 1000", "then": [{"type": "flag_review", "params": {"reason": "large"}}]}]}')->>'$.outcome';
```

`ai_decide` accepts an `ai_extract` result, an `ai_classify` result, an object holding both (`{"extraction": ..., "classification": ...}`), or facts you give directly. It never executes actions: nothing is routed, written or sent, so a query can be repeated safely. Use the Document Intelligence pages or a job to act on decisions.

See also [Document Intelligence](/help/docintel), [SQL editor](/help/sql-editor) and [dbt](/help/dbt).
