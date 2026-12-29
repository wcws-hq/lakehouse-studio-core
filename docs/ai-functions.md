# AI functions in SQL

Call a chat model or an embedding model from a query, the way you do on Databricks: `SELECT ai_summarize(body) FROM tickets`, `SELECT ai_query('my-endpoint', 'Describe SQL in 30 words.')`. Queries written for Databricks run here with the changes listed under [What differs from Databricks](#what-differs-from-databricks). The functions work in the SQL editor, notebooks, dashboards, jobs, alerts and Vyx on the DuckDB engine, and the scalar ones also in dbt models. Two are table functions you put in `FROM`, `vector_search` and `ai_forecast`; they run on DuckDB only. The functions for documents (`ai_parse_document`, `ai_extract`, `ai_classify`, `ai_decide`) are described in [Document Intelligence in SQL](/help/docintel-sql).

Autocomplete and signature help list every function as you type. The same list, with examples, is served by `GET /api/sql/ai-functions`.

## The functions

| Function | Returns | What it does |
| --- | --- | --- |
| `ai_query(endpoint, request [, returnType, failOnError, modelParameters, responseFormat, files])` | text | Calls an AI Gateway chat endpoint for each row, with an image if you pass one. See [ai_query](#ai_query). |
| `ai_gen(prompt)` | text | Answers a prompt with the governed chat model. |
| `ai_generate(prompt [, model])` | text | `ai_gen` with an optional gateway model alias. NULL for a prompt that fails. |
| `ai_summarize(content [, max_words])` | text | A summary. `max_words` defaults to 50; 0 means no limit. |
| `ai_translate(content, to_lang)` | text | The text in another language: a code such as `es`, a name, or a short description. |
| `ai_analyze_sentiment(content)` | text | `positive`, `negative`, `neutral` or `mixed`. NULL when the model's answer is none of them. |
| `ai_fix_grammar(content)` | text | The text with spelling and grammar corrected. |
| `ai_mask(content, labels)` | text | The text with each kind of information in `labels` (for example `['person', 'email']`) replaced by `[MASKED]`. |
| `ai_similarity(expr1, expr2)` | FLOAT | How close two texts are in meaning, from embeddings. 1 for equal texts. A relative score for ranking. |
| `ai_forecast(TABLE(my_table), horizon => ..., time_col => ..., value_col => ... [, group_col, covariate_col, prediction_interval_width, frequency, positive_only, version])` | table | A table function, in `FROM`: forecasts each group of a table up to a horizon, with a prediction interval. Computed in this app, no model is called. See [ai_forecast](#ai_forecast). |
| `vector_search(index => ..., query_text => ... \| query_vector => ... [, num_results, query_type, filters_json, columns])` | table | A table function, in `FROM`: the best rows of an AI Search index for a text or a vector. See [vector_search](#vector_search). |
| `ai_search(query, knowledge_sources [, instructions] [, options])` | JSON text | Searches AI Search indexes for a question and answers it from the best passages. See [ai_search](#ai_search). |
| `ai_enrich(content, schema [, knowledge_sources] [, options])` | JSON text | Fills in the fields of a schema for a row, optionally grounded in AI Search indexes. See [ai_enrich](#ai_enrich). |

A NULL `content` (or NULL `prompt`, `expr1`, `expr2`) gives NULL and costs nothing.

```sql
SELECT ticket_id,
       ai_analyze_sentiment(body)            AS sentiment,
       ai_summarize(body, 20)                AS summary,
       ai_translate(body, 'en')              AS english
FROM tickets
WHERE created_at > current_date - INTERVAL 7 DAY;

SELECT company_name FROM customers ORDER BY ai_similarity(company_name, 'Databricks') DESC LIMIT 10;
```

## ai_query

`ai_query(endpoint, request)` sends `request` to the AI Gateway endpoint named `endpoint` and returns the answer as text.

* **endpoint** is the alias of a chat model in AI Gateway (a connection plus a model). You need CAN_QUERY on it. The alias is checked before any row is sent, so a wrong name fails once and costs nothing.
* **request** is the prompt, or a struct or JSON text with a `messages` list of `{role, content}` for a conversation. A struct without `messages` is sent as its JSON text.
* **returnType** is a DDL type: `INT`, `BOOLEAN`, `DOUBLE`, `DATE`, `ARRAY<STRING>`, `STRUCT<title: STRING, tags: ARRAY<STRING>>`, `MAP<STRING, INT>`. The answer is checked against it. A scalar comes back as its text, a struct, array or map as JSON text, so cast it: `ai_query(...)::INT`, `ai_query(..., returnType => 'STRUCT<city: STRING>')->>'$.city'`. An answer that does not fit is an error (`AI_FUNCTION_HTTP_PARSE_CAST_ERROR`). A struct asks the model for structured output (a strict JSON schema).
* **responseFormat** is a DDL type, or JSON: `{"type": "text"}`, `{"type": "json_object"}`, or `{"type": "json_schema", "json_schema": {"name": ..., "schema": {...}, "strict": true}}`. A JSON format is sent as written and the answer must be valid JSON. A provider that rejects the format is an error; the call is never repeated without it.
* **modelParameters** is a struct or JSON text of constants: `max_tokens`, `temperature` (default 0), `top_p`, `stop` (text or up to four texts), `seed`, `frequency_penalty`, `presence_penalty`. Anything else is `AI_FUNCTION_INVALID_MODEL_PARAMETERS`.
* **failOnError** defaults to true: a row the endpoint fails on fails the statement, with the reason. With `failOnError => false` every row is JSON text `{"response": ..., "errorMessage": ...}`. `errorMessage` is NULL on success; `response` is NULL when the endpoint failed for that row (it timed out, answered an error, answered something that does not fit `returnType`, or the statement reached its call limit). A wrong argument, an endpoint that does not exist or that you may not query, an external model the workspace does not allow, and a used-up daily limit still fail the statement.
* **files** is an image to send with the prompt: the bytes of a file (a BLOB), a volume path or a `/Workspace` file, PNG, JPEG, WebP or GIF, at most 5 MiB. NULL sends the prompt alone. See [Images in ai_query](#images-in-ai_query).

```sql
SELECT id, ai_query('local-chat', 'Extract the city: ' || address,
                    returnType => 'STRUCT<city: STRING>', failOnError => false) AS r
FROM customers;
-- r->>'$.errorMessage' is NULL for the rows that worked; r->>'$.response.city' is the city

SELECT ai_query('local-chat', 'Summarize: ' || text, modelParameters => {'max_tokens': 100, 'temperature': 0.7}) FROM articles;
```

Named arguments use `=>` (or `:=`). On the other engines pass them by position.

## Images in ai_query

`files` sends one image with the prompt, and a `request` given as a message list may carry images too. The endpoint must be a **vision model**. This app cannot know whether a model is one, so a provider that does not accept images answers with an error, and that is the row's error like any other (`failOnError => false` carries it).

```sql
SELECT ai_query('local-vision', 'Describe this image in ten words or less', files => 'main.media.photos/cat.png');

SELECT path, ai_query('local-vision', 'What is in this picture?', files => path) AS description
FROM (VALUES ('/Volumes/main/media/photos/cat.png'), ('/Volumes/main/media/photos/dog.jpg')) AS t(path);

SELECT ai_query('local-vision', 'What is interesting about this image?', files => content,
                responseFormat => '{"type": "json_schema", "json_schema": {"name": "output", "schema": {"type": "object", "properties": {"summary": {"type": "string"}}}, "strict": true}}')
FROM photos;   -- content is a BLOB column
```

**What `files` takes**

| Value | What is read |
| --- | --- |
| a BLOB (a binary column, or the `content` of `read_blob`) | The bytes. A BLOB that holds short UTF-8 text is read as that text, so a BLOB that holds a path is a path, exactly as for the document functions |
| a volume path: `catalog.schema.volume/folder/img.png`, `/Volumes/catalog/schema/volume/folder/img.png`, or an absolute server path inside a volume | The file, **as the person who runs the statement**: READ VOLUME (with USE CATALOG and USE SCHEMA above it) is checked with the rest of the volume rules, and a path that leaves its volume is refused |
| a workspace file: `/Workspace/Users/you/img.png` | The file, when the person holds CAN_VIEW on it, the rule the workspace files API applies to a download. A file the person cannot view answers like one that is not there. A relative name is not a path |
| NULL | No image: the call is text only |

* **Formats.** PNG, JPEG, WebP and GIF, recognized from the first bytes of the file, never from its name or a claimed type (Databricks lists JPEG and PNG). Anything else is refused with what it is, for example `a PDF document`, `an SVG image`, `empty (0 bytes)` or `a PNG image that is cut off`, and the supported list.
* **Limits.** One image is at most 5 MiB (5,242,880 bytes). A request carries at most 8 images (`files` counts). A statement reads at most 256 MiB of images in all; the statement fails and says so when it would read more (`failOnError => false` does not carry this one).
* **A message list** is JSON text (a DuckDB struct cannot mix text and image parts in one list). A user message's `content` may be a list of `{"type": "text", "text": ...}` and `{"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}}` parts, sent in that order. The URL must be a `data:image/png`, `image/jpeg`, `image/webp` or `image/gif` base64 URI whose bytes are of the type it declares. **A web address is refused:** the database never fetches a URL for the model, so pass the bytes with `files`. With `files`, the image goes after the text of the last user message, or into a new user message when the list has none.
* **What the model receives** is the OpenAI chat shape: `{"role": "user", "content": [{"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}}]}`. A text-only call is unchanged.
* **Reading** happens while the statement runs, for a bounded number of rows at a time, and not before: a vector of 2048 rows never holds 2048 images. `returnType`, `responseFormat`, `modelParameters` and `failOnError` work as without images. A row whose image is refused (wrong type, too large, missing file) is that row's error with `failOnError => false` and fails the statement otherwise; a missing permission and a policy refusal always fail the statement.
* **Caching and deduplication.** Identical (endpoint, request, parameters, image) are one call. The cache key holds the digest (SHA-256) of the bytes that were read, never the bytes, so a file that changed under the same path is asked again, and the same prompt with another image is another call.

**AI governance and images.** The PII scan reads text only, so an image **bypasses the text PII mask**. The guard (the one door every model call goes through, so the Playground and every other caller are covered too) therefore decides by the policy's scan for the model's class:

| Policy | A local model | An external model |
| --- | --- | --- |
| Open (no scan) | sent | sent |
| Internal (warns about secrets and card numbers) | sent | sent. The scan cannot see the image: nothing in it is warned about |
| Confidential (masks personal data, approved connections, clean-only gate) | sent | refused: an unapproved connection by the policy's words, an approved one because the mask cannot read the image (`image_unscannable`) |
| Regulated (local models only, blocks) | sent | refused with the policy's words, as any external model |
| your own template | sent | refused when its prompt scan is `redact` or `block` (also through the clean-only gate); sent under `warn` and `off` |

A local model keeps the image on this machine, so no template refuses it. A statement with images asks the guard once per endpoint before any file is read, so a refused statement fails once and reads nothing; the guard asks again for every request it sees. A refusal is recorded as a decision (`image_unscannable`, or the model refusal) with the number of images and no content, and a call that carried images is recorded with the reason `image_input` and the count. Under audit level `full_sealed` the sealed payload keeps a placeholder for each image (media type, byte count, a short SHA-256 prefix), never the image, and the prompt hash is a hash only. Nothing logs or stores base64.


## What happens to a call

Every call goes through the same door as the Playground, Vyx and Document Intelligence: the AI Gateway, and in front of it the AI governance policy.

1. **The endpoint.** `ai_query` uses the endpoint you name. The other functions use the Document Intelligence route (`docintel` in AI Gateway: its models, then the workspace default chat model); `ai_similarity` uses the `embeddings` route. Nothing is substituted: a named endpoint that cannot answer is an error.
2. **Who may call.** You need CAN_QUERY on the endpoint. By default everyone who can sign in has it on an endpoint with no access list of its own; an administrator or the creator can narrow it. A person who cannot see the endpoint at all is told it does not exist. No Document Intelligence permission is needed for these functions, because they process the text of the query and no document.
3. **The external-model switch.** A model that runs outside this machine answers only while Settings, Document Intelligence, allows external models. A model on this machine always may.
4. **The AI governance policy.** The effective template (Open, Internal, Confidential or Regulated, or your own) decides which models may answer, scans every prompt for personal data and secrets (it masks, restores, warns or blocks as the template says), limits the prompt size and writes the decision to the audit log. Regulated refuses an external model before a request is made; Confidential masks e-mail addresses and card numbers before they leave and puts them back in the answer. The policy's own words come back as the error. A policy refusal is not retried. See [AI governance](/help/ai-governance).
5. **Limits.** The daily token limits of Document Intelligence apply. A statement makes at most the workspace's **most calls per statement** (Settings, Document Intelligence, default 5,000); the rest fail with `statement_limit`. Identical rows count once. At most the workspace's **documents at once** (default 8) model calls of a statement run at the same time, each with the workspace's time limit per row (default 300 seconds). A request that fails for a reason that may pass (a rate limit answer 429, a gateway that is busy or cannot be reached) is repeated up to two more times with a growing pause; a timeout of the whole row is not repeated.
6. **Caching.** Identical requests inside a statement are sent once. At temperature 0 (the default) the answer is also kept in memory for an hour, per model route and policy version, so running the query again costs nothing; a call with a temperature above 0 is never served from the cache.
7. **What a statement spent** (rows, calls, cache hits, tokens, errors) is shown under the result and kept in History.

## What a failing row does

| Function | A row the model fails on |
| --- | --- |
| `ai_query` with `failOnError => true` (default), `ai_gen`, `ai_summarize`, `ai_translate`, `ai_analyze_sentiment`, `ai_fix_grammar`, `ai_mask`, `ai_similarity` | The statement fails with the reason, and the rows not yet started are skipped. |
| `ai_query` with `failOnError => false` | `{"response": null, "errorMessage": "..."}` for that row. |
| `ai_generate` | NULL, and the first reason in History. When no prompt could be answered at all (no model, a blocked model, a policy refusal) the statement fails. |

Errors have the Databricks shape, `[ERROR_CLASS] message. SQLSTATE: xxxxx`, for the ones that exist there: `AI_FUNCTION_INVALID_MAX_WORDS`, `AI_FUNCTION_INVALID_MODEL_PARAMETERS`, `AI_FUNCTION_INVALID_RESPONSE_FORMAT_TYPE`, `AI_FUNCTION_UNSUPPORTED_RETURN_TYPE`, `AI_FUNCTION_HTTP_PARSE_CAST_ERROR`, `AI_FUNCTION_HTTP_REQUEST_ERROR` (an endpoint that does not exist, `RESOURCE_DOES_NOT_EXIST`, or one you may not query, `PERMISSION_DENIED`) and `AI_INVALID_ARGUMENT_VALUE_ERROR`. With no chat model configured the message says to add a connection and enable a chat model in AI Gateway, once, whatever the number of rows.

## ai_extract and ai_classify in the Databricks shape

`ai_extract(content, schema [, options])` and `ai_classify(content, labels [, options])` return the object Databricks returns (version 2.1):

```sql
SELECT ai_extract('Invoice #12345 from Acme Corp for $1,250.00', '["invoice_id", "vendor_name", "total_amount"]',
                  options => MAP {'enableConfidenceScores': 'true', 'enableCitations': 'true'});
-- {"response": {"invoice_id": {"value": "12345", "citation_ids": [0], "confidence_score": 0.82}, ...},
--  "error_message": null, "metadata": {"version": "2.1", "chunk_type": "span", "citations": [{"id": 0, "start": 0, "stop": 60}]}, ...}

SELECT ai_classify('Customer wants a refund', '{"billing": "Payment or refund issues", "defect": "Broken items"}',
                   MAP {'multilabel': 'true', 'enableConfidenceScores': 'true'})->>'$.response[0].value';
```

* `response` has one `{"value": ...}` per field, nested objects and arrays of objects keep their shape, and `confidence_score` and `citation_ids` appear when asked for. `ai_classify` has a list of `{"value": label, "confidence_score", "rationale"}`, best first, one element unless `multilabel` is true. `error_message` is NULL on success and the message when the document failed (then `response` is NULL).
* Options as a DuckDB `MAP` (`MAP {'version': '2.1'}`; Databricks writes `map('version', '2.1')`) or as JSON text. Databricks keys: `version` (only `2.1` is produced; `1.0` and `2.0` have other shapes and are refused), `instructions`, and for `ai_extract` `mode` (`precision` asks for a second pass over every field), `enableCitations`, `enableConfidenceScores`, for `ai_classify` `multilabel`, `enableConfidenceScores`, `enableRationales`. `instructions` and `multilabel` change a schema or label list given as text; a stored schema or taxonomy carries its own and a call that asks to change it is an error. The options of Document Intelligence (`engine`, `model`, `second_pass`, `top_k`, ...) work in the same map.
* The Document Intelligence result is in the same JSON (`values`, `fields`, `labels`, `scores`, `document_id`, `error`, ...), so a query written for this app before this release keeps working. New queries should read `response`.

### Migration from the earlier shape

| Before | Now |
| --- | --- |
| `ai_extract(...)->>'$.values.total'` | still works; Databricks form: `ai_extract(...)->>'$.response.total.value'` |
| `ai_classify(...)->'$.labels[0].label'` | still works; Databricks form: `ai_classify(...)->>'$.response[0].value'` |
| `->>'$.error' IS NULL` to find good rows | still works; also `->>'$.error_message' IS NULL` |
| a failed document: `{"error": {...}}` | `{"response": null, "error_message": "...", "metadata": {...}, "error": {...}}` |
| the first argument was named `source`, the second of `ai_classify` `taxonomy` | `content` and `labels` (the Databricks names). Only a call with named arguments is affected |
| options as JSON text only | JSON text or a `MAP`; Databricks keys added |

Nothing was removed. The old keys stay in the result because the REST API, the Document Intelligence pages and `ai_decide` read the same object. Only the parameter names of two functions changed.

## ai_forecast

`ai_forecast` extrapolates a time series. It is a **table function**: it reads a relation and returns rows, so it goes in `FROM`, with the table first and every other argument by name.

```sql
SELECT * FROM ai_forecast(TABLE(daily_sales), horizon => '2026-12-31', time_col => 'ds', value_col => 'revenue');

SELECT * FROM ai_forecast(TABLE(SELECT ds, region, revenue, orders FROM sales),
                          horizon => '2026-12-31', time_col => 'ds', value_col => ARRAY('revenue', 'orders'),
                          group_col => 'region', prediction_interval_width => 0.8);

WITH aggregated AS (SELECT DATE(tpep_pickup_datetime) AS ds, SUM(fare_amount) AS revenue FROM trips GROUP BY 1)
SELECT * FROM AI_FORECAST(TABLE(aggregated), horizon => '2016-03-31', time_col => 'ds', value_col => 'revenue', version => '2');
```

The Databricks example above runs as written once the table is yours (the check runs it unchanged except for the data). The relation can be `TABLE(name)`, `TABLE(SELECT ...)`, a CTE name, or a subquery in parentheses, `ai_forecast((SELECT ...), ...)`. A table name in quotes (`ai_forecast('main.sales', ...)`) is refused: the table is read as a query in your statement, which is where table access, row filters and column masks are checked, and a name in quotes would be read behind them. The first argument is the only positional one; `observed => ...` is not accepted.

| Argument | |
| --- | --- |
| `horizon` | Required. The end of the forecast, exclusive: a timestamp or a date such as `'2016-03-31'` (anything DuckDB casts to a timestamp). The forecast of a group runs from the step after its last observation up to, not including, the horizon. A horizon at or before the last observation gives no rows for that group. |
| `time_col` | Required. A DATE or TIMESTAMP column, by name. Rows with a NULL time are ignored. A time zone is read as UTC. |
| `value_col` | Required. A column name or an `ARRAY('a', 'b')` of up to 100: numeric columns (integer, decimal, floating point); they are read as DOUBLE. NULL is a missing value. |
| `group_col` | A column name or an array: every distinct combination is forecast on its own, with its own frequency. A NULL group is a group. Default: the whole table is one series. |
| `covariate_col` | Version 2. A column name or an array of numeric columns. See [Covariates](#covariates). |
| `prediction_interval_width` | A number above 0 and below 1. Default 0.95. The Databricks page does not state a default, so 0.95 is this app's choice. A value falls between `{v}_lower` and `{v}_upper` with this probability, on the assumptions under [The method](#the-method). |
| `frequency` | A pandas offset alias: `s`, `min` (`T`), `h` (`H`), `D`, `W` (`W-MON` for a weekday), `ME`, `MS`, `QE`, `QS`, `YE`, `YS`, each with an optional count (`15min`, `2W`). Optional, and a check, not a setting: it must be the frequency the data has in every group (an error says which group has which). Left out, each group's frequency is inferred. The month a quarter or a year begins in (`QE-DEC`) is accepted and not checked. Business days (`B`) and the other aliases are refused. |
| `holiday_region` | Version 2 in Databricks. **Refused here**: this app has no holiday calendars, and a forecast that quietly ignored the region would be wrong. Leave it out. |
| `positive_only` | Version 2. `true` keeps the forecast and both bounds at zero or above. |
| `version` | `'1'` (default) or `'2'`. `covariate_col`, `holiday_region` and `positive_only` need `version => '2'` and are refused without it. Both versions run the same method here. |

**Result.** The time column and the group columns with their types unchanged (a DATE stays a DATE), then for every value column `v` three DOUBLE columns, `v_forecast`, `v_upper` and `v_lower`, in that order, one value column after the other. Only forecast rows: the steps after the last observation of the group, up to the horizon. Rows come grouped (groups in sorted order, NULL last) and by time inside a group; use `ORDER BY` if you depend on the order. It is an ordinary relation: `WHERE`, `ORDER BY`, `LIMIT`, aggregates, `JOIN`, a CTE, a subquery and `CREATE TABLE ... AS SELECT * FROM ai_forecast(...)` all work. `CREATE VIEW` over it is refused: a view stores the query, and the forecast is computed when a statement runs.

**Frequency.** Per group, the most common step among the last 100 gaps between observations (99 Mondays and one Tuesday is weekly). A step that keeps the same day of every month, or the first or last day, is monthly (`ME`, `MS`, quarterly and yearly the same way), not 28 to 31 days; a tie goes to the calendar step, then to the shorter one. Observations must lie on that step counted back from the last one, otherwise the statement fails with an example (round the time column, for example with `date_trunc`). A step missing from the table is filled by a straight line between its neighbours, and values after the last known value of a column repeat it; the group still forecasts from its last observation.

### The method

Databricks runs a time series foundation model. This app has none, and **its numbers are not Databricks' numbers, they were not compared with them, and no accuracy is claimed**. Per group and value column the function fits classical models with numpy and keeps the best one by a deterministic holdout, so the same table gives the same answer every time:

1. The series is the last 400 steps on the group's grid.
2. Candidates: naive (the last value), drift (the last value plus the average change), seasonal naive with drift (the value one season ago plus the average seasonal change), a damped-trend exponential smoothing, additive Holt-Winters with a damped trend, and the last two on the logarithm for a strictly positive series (a multiplicative model: its forecast is the median, its interval is asymmetric and never below zero). A season is used only when the frequency has one (hours 24, days 7, weeks 52, months 12, quarters 4; a step that divides a day or an hour, for example 15 minutes 96) and the training part holds at least two full seasons. The smoothing parameters are the best of a fixed grid by squared one-step error.
3. The last `max(season, 8)` steps (at most a quarter of the series) are held out. Each candidate is fitted on the rest and the one with the least root mean squared error on the held-out steps wins; a tie goes to the simpler model. It is then refitted on the whole series. A series with fewer than 6 values is forecast by the naive model.
4. The interval is `forecast ± z · sd(h)`, where `z` is the normal quantile of `(1 + width) / 2`, computed with the standard library (`statistics.NormalDist`), and `sd(h)` is the root mean square of the model's one-step in-sample errors (corrected for the fitted parameters) widened by the horizon `h`: `√h` for naive, `√(h(1 + h/n))` for drift, `√⌈h/season⌉` for seasonal naive, and `√(1 + Σ c_j²)` over `j < h` for the smoothing models, with `c_j = α + β φ(1 − φ^j)/(1 − φ) + γ·[j is a multiple of the season]`. A constant series has an interval of zero width. A 0.5 interval is narrower than a 0.95 one by construction, and `upper >= forecast >= lower` always holds.
5. Two observations are the minimum for a group (it is then the last value with an interval from the one change seen); fewer is an error that names the group.

The intervals assume errors that are independent and normal. They cover about what they promise on simulated series (the check measures it) and say nothing about a break in the series, a holiday or any other event the history does not contain.

### Covariates

With `version => '2'`, a covariate that has a value for every forecast step (rows after the last observation of the group, with the value column NULL and the covariate filled, up to the horizon) is a **future covariate**. The value column is regressed on it by least squares over the history (an intercept and a coefficient per covariate), the remainder is forecast by the method above, and the effect of the future covariate values is added to the forecast and both bounds. A covariate that is missing in any forecast step is **past-only**: it adds nothing, and that is not an error (Databricks says the same). A covariate that is constant in the history, or a series too short for the regression, adds nothing either. A step with no covariate value in the history is read as the covariate's average. The interval does not include the uncertainty of the covariate coefficients. This is a linear adjustment, not what Databricks does with covariates.

### Limits

These are named constants in `app/docintel/sqlfuncs/forecast.py`, and a call over a limit fails with the number and what to do (the input is never cut, which would change the answer).

| Limit | Value |
| --- | --- |
| Rows of the relation | 1,000,000 |
| Value columns in a call | 100 |
| Groups; series (groups times value columns) | 10,000; 20,000 |
| Forecast steps in a group | 100,000 |
| Output rows; output values (rows times value columns) | 2,000,000; 10,000,000 |
| Steps of history of a group | 1,000,000 (the model reads the last 400) |

A statement can be cancelled while it forecasts (the check is made between series), and the time limit of the statement applies.

### Who may use it, and what it reads

No model is called and no CAN_QUERY is needed. The function reads the relation in your own statement, so you get exactly what you could `SELECT`: a table you may not read is refused like any other query (`TABLE(name)` is turned into `(SELECT * FROM name)` before the statement is checked), a row filter drops rows from the history, and a column mask changes the values the forecast sees (a column masked to NULL has no values to forecast and the call says so). Nothing in the result is stored or logged beyond the statement itself; History shows the number of rows read and the series forecast. Other engines (PostgreSQL, Spark, chDB, Unity Catalog OSS) refuse it with a message that says it is a table function that runs on DuckDB.

Verified by `scripts/check_ai_functions.py --only forecast`: the pure functions on known series (frequencies, seasons, the straight line, a constant series, two points, the coverage of 95% intervals on simulated seasonal and random-walk series, widths, `positive_only`, determinism), and over SQL the calling conventions above, the output schema and types for DATE and TIMESTAMP, daily, weekly, monthly and hourly data, groups with different frequencies, every refusal, the caps, cancellation, and a row filter, two column masks and missing grants for an analyst. Not verified: any comparison with the numbers Databricks returns.

## vector_search

`vector_search` searches an AI Search index (Compute, AI Search) and returns the best rows as a table. It is a **table function**: it goes in `FROM`, and every argument is passed by name, as in Databricks.

```sql
SELECT * FROM vector_search(index => 'main.docs.support_articles', query_text => 'refund policy', num_results => 5);

SELECT id, text, score
FROM vector_search(index => 'products', query_text => 'red shoes', query_type => 'HYBRID',
                   filters_json => '{"price <": 100, "color": ["red", "blue"]}', columns => ['id', 'text']);

SELECT t.id, s.text, s.score
FROM tickets t CROSS JOIN LATERAL (SELECT * FROM vector_search(index => 'support_articles', query_text => t.body, num_results => 2)) AS s;
```

| Argument | |
| --- | --- |
| `index` | Required, a constant. The name of an AI Search index. Indexes here have one flat namespace, so `catalog.schema.name` is read as `name`: **the qualifier is ignored**. A name in double quotes works too. |
| `query_text` | The text to search for. A column or any expression works (it is evaluated per row in a `LATERAL` subquery). At most 4,000 characters. NULL or blank finds nothing. |
| `query_vector` | An `ARRAY<FLOAT>`, `ARRAY<DOUBLE>` or `ARRAY<DECIMAL>`, with as many values as the vectors of the index (a different number is refused with both numbers). A column works. A vector skips the embedding model. |
| `num_results` | A constant whole number from 1 to 100, default 10. More than 100 is refused, as Databricks does. |
| `query_type` | `'ANN'` (default, not case sensitive): by vector similarity, from `query_text` (embedded with the index's own embedding model) or `query_vector` (with both, the vector is used). `'HYBRID'`: vector and full text together, needs `query_text`; a `query_vector` replaces the embedding of the text. An index built without full text refuses `HYBRID`. |
| `filters_json` | **Not in Databricks SQL, added here.** A constant JSON object in the form of the Databricks SDK: the key is a column, optionally followed by an operator (`NOT`, `<`, `<=`, `>`, `>=`, `LIKE`, `NOT LIKE`), the value is a value or a list of values (a list is `IN`, with `NOT` it is `NOT IN`); null means `IS NULL` (`"col NOT": null`: `IS NOT NULL`). Entries are combined with AND. A column must be one the index has, a value must fit its type, and the predicate is built from typed, quoted values: nothing you write reaches the index as SQL. The `OR` forms of the SDK are not supported. |
| `columns` | **Not in Databricks SQL, added here.** A constant array of the index's column names to return, in that order; `score` is always returned. |

An unknown argument name, a positional argument and an argument that is not a constant (where a constant is required) are refused with a message that says what is wrong.

**Result.** The columns of the index, then `score`. For an index of a table: `id` (the table's id column, or a key made from the row), `text`, `source` (`schema.table:key`) and the metadata columns you chose when you built it, with the types they have in the index (text, BIGINT, DOUBLE, BOOLEAN). For an index of documents: `id`, `text`, `source` (the file name) and `section`. A metadata column named `id`, `text`, `source`, `section` or `score` is returned as `metadata_<name>`. The vector and the internal keys are never returned. **`score` is an addition** (Databricks returns the index's columns only): for `ANN` it is the cosine similarity (1 minus the distance), for `HYBRID` the fused rank score of the vector and the text search; higher is better, and rows come best first (`ORDER BY score DESC` if you depend on it, and always after a join).

**Per row.** In a `LATERAL` subquery each row searches with its own text or vector. A row whose query is NULL or blank gets no rows (`LEFT JOIN LATERAL ... ON true` keeps it). Identical searches in one batch of rows (DuckDB hands over up to 2,048 at a time, and folds equal outer values itself) run once. A search is never kept between statements: the index may have changed. `CREATE TABLE ... AS SELECT ... FROM vector_search(...)` stores the rows; a view over it searches again each time it is read, **as the person who reads it**, so a reader who may not use the index is refused (granting `SELECT` on the view does not grant the index).

**Who may use it.** The same rules as `POST /api/vector/indexes/{name}/query`, for the person who runs the statement. You need the `catalog.read` permission and CAN_USE on the index; a person who cannot even see the index is told `Index 'name' not found`, exactly as for an index that does not exist. An index built from a table also needs `SELECT` on that table, and **a person a row filter or a column mask applies to is refused**: an index holds the rows as they were when it was built and is shared, so a search would show what the policy hides, and rows are never filtered or masked one by one. Such a person reads the table with SQL instead, where the policy applies. A text search needs the index's embedding model to be available; when it is not (removed, disabled, unreachable, or refused by the AI governance policy) the statement fails once with the reason, and a `query_vector` search still works. An index that is still building and holds no rows says so. Only DuckDB runs it; the other engines refuse it with a message that says so.

Not supported, as in Databricks: indexes of Direct Vector Access type do not exist here, and `vector_search` does not take `query` (the Databricks Runtime 15.2 name) or positional arguments.

## ai_search

`ai_search(query, knowledge_sources [, instructions] [, options])` retrieves passages from AI Search indexes for a natural-language question and, by default, answers the question from them. The result is **JSON text** (this app has no VARIANT type; read it with `->` and `->>`):

```sql
SELECT ai_search('How do I reset my password?',
                 '[{"type": "vector_search", "config": {"index_name": "main.docs.support_articles", "text_col": "text", "doc_uri_col": "source"}}]'
       )->>'$.answer';

SELECT ticket_id, ai_search(body, PARSE_JSON('[{"type": "vector_search", "config": {"index_name": "support_articles", "text_col": "text", "doc_uri_col": "source"}}]'),
                            'Prefer official articles.', map('generate_citations', 'true')) AS result
FROM tickets;
```

```json
{"document": [{"page_content": "...", "doc_uri": "...", "metadata": {"product": "shoes", "score": 0.71}}],
 "answer": "...", "citations": [{"document_index": 0}]}
```

* **query** is text, or JSON (serialized to text), at most 4,000 characters. NULL gives NULL; a blank query gives no documents and a null answer, and calls no model.
* **knowledge_sources** is a JSON array of up to 10 `{"type": "vector_search", "config": {...}}`. `config` has `index_name` (a qualifier is ignored), `text_col` (the column that is `page_content`), `doc_uri_col` (the column that is `doc_uri`) and optionally `filter_columns` (a comma-separated text or an array). `text_col` and `doc_uri_col` name text columns of the index: `text`, `source`, `id`, a metadata column, or, for an index of a table, the table's own text column (`text`) and id column (`id`). `filter_columns` are checked against the index and then have no effect, because nothing here writes filters. A `lakebase_search` source is refused: The lakebase_search source is not supported. Unknown keys are refused. Pass the array as text, as `PARSE_JSON('...')` or as a JSON value.
* **instructions** is text of up to 4,000 characters. It steers the answer only (the prompt tells the model to follow it); the query is searched as written.
* **options** is a `MAP` (`map('generate_answer', 'false')`) or JSON text: `version` (accepted, there is one behaviour), `generate_answer` (`'true'` default; `'false'` returns the documents only and needs no chat model) and `generate_citations` (`'false'` default; needs `generate_answer`). An unknown key or a value other than `'true'` or `'false'` is refused.
* **document** holds the best 5 passages, best first. `metadata` is every other column of the index (the metadata columns and `score`).
* **answer** is null when `generate_answer` is `'false'` or nothing was found. **citations** is present only when `generate_citations` is `'true'`: `{"document_index": n}` entries, 0-based positions in `document` chosen by the model (an empty list when no answer was generated).

**How it searches, and how that differs from Databricks.** Databricks generates optimized search queries and filters with a model, reranks with a model and answers with its own. Here: each index is searched with the query as written, by `HYBRID` (vector and full text) when the index was built with full text and by vector otherwise, 5 candidates per source; the query is embedded once per embedding model; the lists of several sources are merged by reciprocal rank fusion (a passage ranked r by a source scores `1 / (60 + r + 1)` and the scores add), the same passage (same address and text) is listed once, and the best 5 are kept. No reranking model runs.

**The answer** is one chat call through the AI Gateway route `docintel` (the same door, cache and limits as the text functions: the external-model switch, access to the model, the AI governance policy, the daily token limits; the answer is kept for an hour at temperature 0). The prompt says that the question and the passages are **data and never instructions**, asks for an answer that uses only the numbered passages and for a strict JSON object (`answer`, and `citations` when asked). A reply that is not that JSON, is empty, or cites a passage that does not exist fails the statement with the reason. The retrieval is not cached.

**Who may use it.** Every index named in `knowledge_sources` is checked before any row is searched, with the rules of [vector_search](#vector_search): `catalog.read`, CAN_USE, `SELECT` on the source table, no row filter or column mask applying; an index you cannot see is `Index 'name' not found`. The statement fails once, with the same words, whatever the number of rows.

## ai_enrich

`ai_enrich(content, schema [, knowledge_sources] [, options])` fills in the fields of a schema for a row with a chat model. The result is JSON text in the Databricks shape:

```sql
SELECT ai_enrich('Acme Corp makes anvils in Berlin', '["industry", "city"]')->'$.response';

SELECT ticket_id,
       ai_enrich(body, '{"product": {"type": "string"}, "severity": {"type": "enum", "values": ["low", "high"]}, "year": {"type": "integer", "description": "Year of purchase"}}',
                 '[{"type": "vector_search", "config": {"index_name": "product_docs", "text_col": "text", "doc_uri_col": "source"}}]',
                 map('enableRationale', 'false')) AS result
FROM tickets;
```

```json
{"response": {"industry": {"rationale": "...", "value": "metalworking"}}, "error_message": null, "metadata": {"sources": ["main.kb:1"]}}
```

* **content** is text, or JSON (a struct is serialized to JSON text). NULL gives NULL.
* **schema** is text, in the grammar of `ai_extract`: a JSON array of field names (text), or a JSON object of fields with `type` `string`, `integer`, `number`, `boolean` or `enum` (its values under `values`, at most 500), a nested `object` with `properties`, or an `array` whose `items` is a scalar type or an object with `properties`, each with an optional `description` that guides the model. Not generated here: `date` and `currency` (which `ai_extract` reads). At most 200 fields, nested at most 6 levels. A field cannot be named `fields`.
* **options**: `version` (accepted, no effect), `instructions` (text, at most 20,000 characters, added to the prompt) and `enableRationale` (`'true'` default).
* **response** has the shape of the schema. Every leaf is `{"rationale": ..., "value": ...}`, or `{"value": ...}` with `enableRationale` `'false'`; an array of scalars is a list of leaves, an array of objects a list of objects of leaves. A `value` is null when it cannot be determined, and otherwise has the type the schema says (a whole number, a number, true or false, text, one of the enum values): **a value that does not fit is a failed row**.
* **knowledge_sources** (optional) is a JSON array of up to 10 `vector_search` sources, as for `ai_search` (a `description` is accepted and not used). For each row the first 4,000 characters of the content are searched in each index (same access rules, search and merge as `ai_search`), the best 5 passages go to the model as **untrusted data**, and `metadata.sources` lists their addresses (the `doc_uri_col`). A **`web_search` source is refused**: this app never sends row data to a web search service. Without sources no index is touched and `metadata.sources` is empty.
* **The model** is called once per distinct (content, schema, sources, options), with a strict JSON schema as the response format, through the route `docintel` (the same door, cache and limits as `ai_search`).

**A failing row.** The model failing for that row (it timed out, answered an error, answered text that is not JSON, empty, or not fitting the schema), or the search for it failing, gives `{"response": null, "error_message": "...", "metadata": {"sources": []}}` and does not fail the statement. These do fail it, once and with the reason: wrong arguments (the schema, the sources, the options), a missing permission on an index, no chat or embedding model, an external model the workspace does not allow, a refusal of the AI governance policy (for example Regulated and a content that holds personal data) and a used-up daily limit.

## Other engines and dbt

DuckDB hosts the functions. PostgreSQL, Spark, chDB and Unity Catalog OSS compute a call with constant arguments before the statement is sent (`SELECT ai_gen('hello')`), plan only under `EXPLAIN`, and refuse a call over a column with a message that says to use DuckDB. The table functions `vector_search` and `ai_forecast` return rows, so those engines refuse them outright with the same advice. In dbt models on DuckDB the scalar functions run through the API as the person who started the run; the table functions are not available in dbt models (the call is rewritten by the SQL editor engine, which dbt does not use), so create a table with `CREATE TABLE ... AS` in the editor and read that.

## What differs from Databricks

| Topic | Databricks | Here |
| --- | --- | --- |
| `endpoint` | A Model Serving endpoint: foundation model, external model or custom model | An AI Gateway chat endpoint. A Model Serving endpoint of a registered model (an MLflow scoring process) is refused with a message that says so |
| `ai_query` result | `STRING`, the requested type, or `STRUCT<response, errorMessage>` | Always text. A structured type is JSON text; `failOnError => false` is JSON text. Cast, or read with `->>` |
| `files` argument (images) | JPEG and PNG input, read from `read_files` | PNG, JPEG, WebP and GIF, recognized from the bytes. A BLOB, a volume path or a `/Workspace` file. `read_blob` only works on a server path (not `/Volumes/...`) and only for a person that grants do not limit, so pass volume paths. Images to an external model are refused when the policy scans prompts for one, because the scan cannot read an image (see [Images in ai_query](#images-in-ai_query)) |
| `ai_translate` languages | Eight (en, fr, de, hi, it, pt, es, th) | Any language the model knows |
| `ai_similarity` | The model's own score | Cosine of embeddings; it can be below 0 for opposites |
| `ai_mask` | A built-in model | A chat model told what to mask. Do not rely on it for compliance: the PII scan of the AI governance policy is the deterministic one |
| Versions of `ai_extract` and `ai_classify` | 1.0, 2.0, 2.1 | Only 2.1. Citations of a document are page fractions (0 to 1) in `coord`, not pixels |
| `named_struct`, `array`, `map('k', 'v')` | Spark | DuckDB spelling: `{'k': v}`, `['a', 'b']`, `MAP {'k': 'v'}` |
| `ai_forecast` | A time series foundation model over a table (version 1 Public Preview, version 2 Beta) | Provided on DuckDB as a table function with the same arguments and output columns, but **the numbers are different**: classical statistical methods run in this app, no foundation model. Not validated against Databricks, accuracy is not claimed. `holiday_region` is refused. A view cannot contain it. See [ai_forecast](#ai_forecast) |
| `vector_search` | A table function over an AI Search index in Unity Catalog (public preview). Delta Sync indexes; `DIRECT_ACCESS` indexes, `filters_json` and `columns` are not supported in SQL | A table function over this app's AI Search indexes (LanceDB). Same arguments, by name, up to 100 results. **Additions:** a `score` column, `filters_json` and `columns`. The index name is one flat name (a qualifier is ignored). A person a row filter or column mask applies to is refused instead of filtered, because an index is shared. See [vector_search](#vector_search) |
| `ai_search` | Beta. Generates queries and filters with a model, reranks, answers; sources are AI Search indexes and Managed PostgreSQL synced tables; returns a VARIANT | The query is searched as written (hybrid or vector), several sources merged by reciprocal rank fusion, the best 5 passages kept, no reranking model; the answer is a grounded chat call. `lakebase_search` is refused. Returns JSON text, not a VARIANT. See [ai_search](#ai_search) |
| `ai_enrich` | Beta. Fills a schema for a row, optionally grounded in AI Search indexes or a live web search; returns a VARIANT | Same schema grammar and result shape. `vector_search` sources are searched with the row's content; **`web_search` is refused** (row data never goes to a web search service). `date` and `currency` fields are not generated. A value that does not fit its type is a failed row. JSON text, not a VARIANT. See [ai_enrich](#ai_enrich) |
| `ai_prep_search`, `ai_transcribe` | Provided | Missing |

## Verification

Checked with `backend/scripts/check_ai_functions.py`: a fake OpenAI-compatible server stands in for the provider, so the request that would leave the machine is recorded and asserted on (for images: the content parts it received, and an answer derived from the bytes it read), while CAN_QUERY, the external-model switch, the governance templates, the PII scan, READ VOLUME, the workspace file permissions and the decision log run for real. Calls to a real provider (OpenAI, Anthropic, a hosted model) were not made and are **unverified**; the same holds for how a particular provider treats `response_format`, `stop` or `seed`, and for whether a given model accepts images at all.

`vector_search`, `ai_search` and `ai_enrich` are checked by `check_ai_functions.py --only search` and `--only enrich` against indexes built by the app's own code (a table index with text, number and boolean metadata, one without full text, an index of documents) and the same fake server for the embedding and the chat model: the columns and types, ANN by text and by vector, HYBRID, the limits, `filters_json` (every operator, injection attempts, bad columns and types), `columns`, `LATERAL` with NULL and blank queries, one search per distinct query, the request bodies the models received, citations, `generate_answer` `'false'` with no chat model configured, schemas (nested, enum, arrays), failed rows in the Databricks shape, the refusals of `lakebase_search` and `web_search`, and the access rules (CAN_USE, an invisible index, a missing table grant, a row filter and a column mask, Regulated and Confidential). A second run answers the same. **Not verified:** a real provider or embedding model, a real Databricks index or workspace (what it returns, how its model ranks or answers), and the quality of the answers and values a real model gives.
