# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The catalog of SQL functions: the single description the DuckDB registration, the editor's autocomplete and signature help (`GET /api/sql/ai-functions`),
the engines that refuse or fold calls, and docs/docintel-sql.md all use. Pure data: no imports from the rest of the app.

Every function has an implementation name (`__<name>_t` for text arguments, `__<name>_b` for BLOB arguments when a parameter is a document: the first one, or the optional `files` of ai_query) behind a
macro with the public name, so `ai_extract(doc, schema)` and `ai_extract(doc, schema, options)` are one function with an optional last parameter.
"""
from dataclasses import dataclass
from typing import Any, Literal

Returns = Literal["JSON", "VARCHAR", "FLOAT", "TABLE"]
Kind = Literal["parse", "parse_text", "extract", "classify", "decide", "generate", "query", "text", "similarity", "search", "enrich", "vector_search", "forecast"]


@dataclass(frozen=True)
class Param:
    name: str
    type: str  # the SQL type the editor shows
    summary: str
    optional: bool = False
    document: bool = False  # accepts VARCHAR and BLOB (a document), so two implementations exist
    sql: Literal["text", "json", "scalar"] = "text"  # text: a VARCHAR; json: any value (a MAP, STRUCT, list or JSON text) handed over as JSON text; scalar: any scalar (a boolean, a number) handed over as text


@dataclass(frozen=True)
class Function:
    name: str
    kind: Kind
    params: tuple[Param, ...]
    returns: Returns
    summary: str
    detail: str
    examples: tuple[str, ...]
    uses_model: bool
    on_error: Literal["fail", "null"] = "fail"  # text functions: a row whose model call fails fails the statement (Databricks), or gives NULL and an entry in History (ai_generate)
    table: bool = False  # a table-valued function (`FROM vector_search(...)`, `FROM ai_forecast(...)`): no public macro; the engine rewrites the call (tablefns.py)
    udf: bool = True  # a Python UDF `__<name>` exists (a table function's UDF returns the rows as JSON text); False: the engine computes the call itself (ai_forecast)
    snippet: str = ""  # what the editor inserts for a table function (a Monaco snippet: its arguments are passed by name); empty: the required parameters in order

    @property
    def signature(self) -> str:
        args = ", ".join(f"{p.name}{' := NULL' if p.optional else ''}" for p in self.params)
        return f"{self.name}({args}) -> {self.returns}"

    def describe(self) -> dict[str, Any]:
        return {"name": self.name, "kind": self.kind, "signature": self.signature, "returns": self.returns, "summary": self.summary, "detail": self.detail,
                "examples": list(self.examples), "uses_model": self.uses_model, "on_error": self.on_error, "table": self.table, "snippet": self.snippet,
                "params": [{"name": p.name, "type": p.type, "summary": p.summary, "optional": p.optional} for p in self.params]}


_SOURCE = Param("content", "VARCHAR or BLOB", "A volume path (catalog.schema.volume/folder/file.pdf or /Volumes/catalog/schema/volume/folder/file.pdf), a document id (doc_...), the file's bytes, or plain text.", document=True)
_OPTIONS = Param("options", "MAP or VARCHAR (JSON)", "Options as a MAP or as JSON text, for example '{\"engine\": \"rules\"}' or MAP {'version': '2.1'}. See the document for every key.", optional=True, sql="json")
_TEXT = Param("content", "VARCHAR", "The text.")

FUNCTIONS: tuple[Function, ...] = (
    Function(
        "ai_parse_document", "parse", (_SOURCE, _OPTIONS), "JSON",
        "Parses a document into the canonical model: pages, blocks with boxes, tables, markdown and text.",
        "Returns the docintel.document/v1 JSON of the file plus `document_id`. A document that cannot be parsed returns {\"error\": {...}}. Results are cached by the file's content, so a second "
        "call over the same file costs nothing. Options: ParseOptions keys (strategy, ocr_engine, languages, tables, max_pages, ...) and the call keys project, concurrency, timeout_seconds, retries, input, filename.",
        ("SELECT ai_parse_document('main.docs.inbox/invoice-001.pdf')->>'$.page_count'",
         "SELECT path, ai_parse_document(path, '{\"strategy\": \"fast\"}')->>'$.markdown' FROM files"),
        False),
    Function(
        "ai_parse_document_text", "parse_text", (_SOURCE, _OPTIONS), "VARCHAR",
        "Parses a document and returns its markdown.",
        "The shortcut for ai_parse_document(...)->>'$.markdown'. NULL when the document cannot be parsed (call ai_parse_document to see why).",
        ("SELECT ai_parse_document_text('main.docs.inbox/contract.docx')",),
        False),
    Function(
        "ai_extract", "extract", (_SOURCE, Param("schema", "VARCHAR (JSON or reference)", "A stored schema (its id, name or id@version), an extraction schema as JSON text, or a JSON list of field names."), _OPTIONS), "JSON",
        "Extracts typed fields against a schema. The result has the Databricks shape: response, error_message, metadata.",
        "Returns JSON in the Databricks shape: `response` holds one object per field of the schema, `{\"value\": ...}` (nested objects and arrays keep their shape), with `confidence_score` when "
        "`enableConfidenceScores` is true and `citation_ids` (indexes into `metadata.citations`) when `enableCitations` is true; `error_message` is null on success and the message when the document failed; "
        "`metadata` holds the version. The Document Intelligence result is still in the same JSON for existing callers: `values`, `fields` (value, normalized_value, confidence, citations with page and box), `missing_required`, "
        "`overall_confidence`, `needs_review`, `document_id` and `error`. Options: the Databricks keys (`version`, `instructions`, `mode`, `enableCitations`, `enableConfidenceScores`), ExtractOptions keys "
        "(engine, model, second_pass, ground, ...), `parse` (ParseOptions) and the call keys project, concurrency, timeout_seconds, retries, input, filename.",
        ("SELECT path, ai_extract(path, 'invoice')->>'$.response.total.value' AS total FROM files",
         "SELECT ai_extract('Invoice 12 from Acme, total 40 EUR', '[\"invoice_id\", \"vendor\", \"total\"]', MAP {'version': '2.1', 'enableConfidenceScores': 'true'})->'$.response'"),
        True),
    Function(
        "ai_classify", "classify", (_SOURCE, Param("labels", "VARCHAR (JSON or reference)", "A JSON list of label names, a JSON object of label name to description, a stored taxonomy (its id, name or id@version) or a taxonomy as JSON text."), _OPTIONS), "JSON",
        "Classifies a document, or a piece of text, against labels. The result has the Databricks shape: response, error_message, metadata.",
        "Returns JSON in the Databricks shape: `response` is a list of `{\"value\": label}` (best first; one element unless `multilabel` is true), with `confidence_score` when `enableConfidenceScores` is true and "
        "`rationale` when `enableRationales` is true; `error_message` is null on success; `metadata.version` is the version asked for. The Document Intelligence result is still in the same JSON for existing callers: "
        "`labels` (label and confidence, best first), `scores`, `unknown`, `needs_review`, `rationale`, `citations`, `document_id` and `error`. Options: the Databricks keys (`version`, `instructions`, `multilabel`, "
        "`enableConfidenceScores`, `enableRationales`), ClassifyOptions keys (engine, model, scope, rationale, top_k, ...), `parse` (ParseOptions) and the call keys project, concurrency, timeout_seconds, retries, input, filename.",
        ("SELECT description, ai_classify(description, '[\"clothing\", \"shoes\", \"furniture\"]')->>'$.response[0].value' AS category FROM products",
         "SELECT ai_classify(body, '{\"billing\": \"Payment or refund issues\", \"security\": \"Leaks and logins\"}', MAP {'multilabel': 'true'})->'$.response' FROM tickets"),
        True),
    Function(
        "ai_decide", "decide", (Param("result", "VARCHAR (JSON)", "The facts to decide on: an ai_extract result, an ai_classify result, an object with `extraction` and `classification`, or facts such as {\"label\": ..., \"fields\": {...}}."),
                                Param("policy", "VARCHAR (JSON or reference)", "A stored policy (its id, name or id@version) or a policy as JSON text."), _OPTIONS), "JSON",
        "Applies a decision policy to extraction and classification results and returns the outcome and the actions it would take.",
        "Returns the docintel.decision/v1 JSON: `outcome`, `fired` rules with their explanation, `actions` and `explanation`, plus `error`. The call is always a dry run: nothing is routed, written or sent, "
        "so a query can be repeated safely. Options: the call keys project, concurrency, timeout_seconds, retries.",
        ("SELECT ai_decide(json_object('extraction', ai_extract(path, 'invoice'), 'classification', ai_classify(path, 'doc-types')), 'invoice-routing')->>'$.outcome' FROM files",),
        False),
    Function(
        "ai_forecast", "forecast", (Param("observed", "TABLE", "The table to learn from: TABLE(my_table), TABLE(SELECT ...) or a subquery in parentheses, as the first argument. A table name in quotes is not accepted."),
                                    Param("horizon", "VARCHAR (timestamp)", "The time the forecast ends, exclusive, for example '2016-03-31'. Nothing is returned for a group whose last observation is at or after it."),
                                    Param("time_col", "VARCHAR", "The DATE or TIMESTAMP column of the table, by name."),
                                    Param("value_col", "VARCHAR or ARRAY<VARCHAR>", "The numeric column(s) to forecast, up to 100."),
                                    Param("group_col", "VARCHAR or ARRAY<VARCHAR>", "Columns that split the table into series, each forecast on its own. Default: one series.", optional=True),
                                    Param("covariate_col", "VARCHAR or ARRAY<VARCHAR>", "Version 2: numeric columns that influence the value. Used when their values are given for the forecast steps (rows after the last observation with the value NULL).", optional=True),
                                    Param("prediction_interval_width", "DOUBLE", "The probability that a value falls between {v}_lower and {v}_upper, between 0 and 1. Default 0.95.", optional=True),
                                    Param("frequency", "VARCHAR", "The step of the series as a pandas alias: s, min, h, D, W, ME, MS, QE, QS, YE, YS, with a count such as 15min. It must be the one the data has (it is inferred per group when left out).", optional=True),
                                    Param("holiday_region", "VARCHAR", "Not supported: this app has no holiday calendars. Refused.", optional=True),
                                    Param("positive_only", "BOOLEAN", "Version 2: keep the forecast and its bounds at zero or above. Default false.", optional=True),
                                    Param("version", "VARCHAR", "'1' (default) or '2'. Version 2 is needed for covariate_col and positive_only.", optional=True)), "TABLE",
        "Forecasts a time series: the next values of each group after its last observation, up to a horizon, with a prediction interval. A table function: SELECT * FROM ai_forecast(TABLE(my_table), ...).",
        "Returns the time column and the group columns (types unchanged) and, for each value column v, the DOUBLE columns v_forecast, v_upper and v_lower, for the steps after the last observation of each group "
        "up to but not including the horizon. Arguments after the table are given by name. The frequency of each group is the most common step between its latest observations (99 Mondays and one Tuesday is weekly). "
        "No model is called and no CAN_QUERY is needed: the table is read as you, with the row filters and column masks that apply to you, and the forecast is computed in this app with classical methods "
        "(naive, drift, seasonal naive, damped exponential smoothing and Holt-Winters, chosen per series by a holdout). The numbers are NOT the numbers Databricks gives (a foundation model) and were not validated against them. "
        "Limits: 1,000,000 input rows, 10,000 groups, 100 value columns, 100,000 steps per group, 2,000,000 output rows.",
        ("SELECT * FROM ai_forecast(TABLE(daily_sales), horizon => '2026-12-31', time_col => 'ds', value_col => 'revenue')",
         "SELECT * FROM ai_forecast(TABLE(SELECT ds, region, revenue, orders FROM sales), horizon => '2026-12-31', time_col => 'ds', value_col => ARRAY('revenue', 'orders'), group_col => 'region', prediction_interval_width => 0.8)"),
        False, table=True, udf=False, snippet="ai_forecast(TABLE(${1:table_name}), horizon => '${2:2026-12-31}', time_col => '${3:ds}', value_col => '${4:y}')"),
    Function(
        "ai_gen", "generate", (Param("prompt", "VARCHAR", "The prompt."),), "VARCHAR",
        "Answers a prompt with the governed chat model. The Databricks function.",
        "Goes through the AI Gateway route `docintel`: the external-model switch, access to the model, the AI governance policy and the daily token limits apply exactly as for extraction. The temperature is 0. "
        "Identical prompts in a statement are sent once. NULL when the prompt is NULL. A call that fails fails the statement with the reason.",
        ("SELECT ai_gen('Generate a concise, cheerful email title for a summer bike sale with 20% discount')",
         "SELECT question, ai_gen('You are a teacher. Answer the student in 50 words: ' || question) AS answer FROM questions LIMIT 10"),
        True),
    Function(
        "ai_generate", "generate", (Param("prompt", "VARCHAR", "The prompt."), Param("model", "VARCHAR", "A gateway model alias. Default: the Document Intelligence route.", optional=True)), "VARCHAR",
        "Sends a prompt to the governed model of Document Intelligence and returns the text of the answer. ai_gen with a model argument.",
        "Like ai_gen, with an optional gateway model alias. The same prompt and model are answered from a memory cache for an hour. NULL when the call fails (the History entry of the statement reports the first error), "
        "except for a problem that would fail every row the same way (no model, a blocked external model), which fails the statement.",
        ("SELECT ticket_id, ai_generate('Summarize in one sentence: ' || body) FROM tickets",),
        True, on_error="null"),
    Function(
        "ai_query", "query", (Param("endpoint", "VARCHAR", "The name of an AI Gateway endpoint (a chat model alias). You need CAN_QUERY on it."),
                              Param("request", "VARCHAR or STRUCT", "The prompt, or a struct / JSON object with a `messages` list of {role, content}. In JSON text a user message's content may be a list of {\"type\": \"text\", ...} and {\"type\": \"image_url\", \"image_url\": {\"url\": \"data:image/png;base64,...\"}} parts.", sql="json"),
                              Param("returnType", "VARCHAR (DDL)", "The type of the answer, for example 'INT', 'BOOLEAN' or 'STRUCT<title: STRING, tags: ARRAY<STRING>>'. The answer is checked against it. Default: STRING.", optional=True),
                              Param("failOnError", "BOOLEAN", "true (default): a failed row fails the statement. false: the result is JSON {\"response\", \"errorMessage\"}.", optional=True, sql="scalar"),
                              Param("modelParameters", "STRUCT or VARCHAR (JSON)", "max_tokens, temperature (default 0), top_p, stop, seed, frequency_penalty, presence_penalty. Constant for the whole call.", optional=True, sql="json"),
                              Param("responseFormat", "VARCHAR", "A DDL schema such as 'STRUCT<a: INT>' or JSON: {\"type\": \"text\"}, {\"type\": \"json_object\"} or {\"type\": \"json_schema\", \"json_schema\": {...}}.", optional=True),
                              Param("files", "BLOB or VARCHAR", "An image to send with the prompt: the bytes of a file (a BLOB column), a volume path (catalog.schema.volume/folder/image.png or /Volumes/catalog/schema/volume/folder/image.png) or a /Workspace file. PNG, JPEG, WebP or GIF, up to 5 MiB. NULL sends the prompt alone.", optional=True, document=True)), "VARCHAR",
        "Calls an AI Gateway endpoint for every row and returns the answer as text, checked against returnType or responseFormat.",
        "The answer is text. With returnType or a structured responseFormat it is checked against the type and returned as JSON text (a number or a boolean as its text), so cast it: "
        "`ai_query(...)::INT`, `ai_query(..., returnType => 'STRUCT<a: INT>')->>'$.a'`. With failOnError => false the result is JSON text `{\"response\": ..., \"errorMessage\": ...}` for every row: errorMessage is NULL on success and "
        "response is NULL when the endpoint failed for that row (read them with ->> instead of the struct fields Databricks has). A wrong argument, an endpoint that does not exist or that you may not query still fail the statement. "
        "Identical (endpoint, request, parameters) are sent once per statement, calls run in parallel up to the workspace limit, and the statement stops after the workspace's most calls per statement. "
        "The `files` argument sends an image with the prompt: the bytes of a file (a BLOB column, or the content of read_blob where it is allowed), a volume path (READ VOLUME applies) or a /Workspace file; only PNG, JPEG, WebP and GIF, recognized from the first bytes, at most 5 MiB each, "
        "and the endpoint must be a vision model (the provider's error comes back as the row's error). Images go to an external model only when the policy does not scan prompts for one: they bypass the text PII mask. "
        "Endpoints here are AI Gateway chat models; a Model Serving endpoint of a registered model is not a chat model and is refused.",
        ("SELECT ai_query('local-chat', 'Describe Databricks SQL in 30 words.')",
         "SELECT ai_query('local-chat', 'Extract the city: ' || address, returnType => 'STRUCT<city: STRING>', failOnError => false) FROM customers",
         "SELECT ai_query('local-chat', 'Summarize: ' || text, modelParameters => {'max_tokens': 100, 'temperature': 0.7}) FROM articles",
         "SELECT ai_query('local-vision', 'Describe this image in ten words or less', files => 'main.media.photos/cat.png')",
         "SELECT path, ai_query('local-vision', 'What is in this picture?', files => path) AS description FROM (VALUES ('/Volumes/main/media/photos/cat.png'), ('/Volumes/main/media/photos/dog.jpg')) AS t(path)"),
        True),
    Function(
        "ai_summarize", "text", (_TEXT, Param("max_words", "INT", "Best-effort target number of words. Default 50; 0 means no limit.", optional=True, sql="scalar")), "VARCHAR",
        "Summarizes a text.",
        "NULL when the text is NULL. A max_words that is not a whole number of at least 0 fails the statement.",
        ("SELECT ai_summarize(body, 20) FROM articles",), True),
    Function(
        "ai_translate", "text", (_TEXT, Param("to_lang", "VARCHAR", "The target language: a BCP 47 code such as 'es', a language name or a short description.")), "VARCHAR",
        "Translates a text into a language.",
        "NULL when the text is NULL. Any language the model knows works, not only the eight Databricks lists (en, fr, de, hi, it, pt, es, th).",
        ("SELECT ai_translate('Hello, how are you?', 'es')",), True),
    Function(
        "ai_analyze_sentiment", "text", (_TEXT,), "VARCHAR",
        "Returns 'positive', 'negative', 'neutral' or 'mixed'.",
        "NULL when the text is NULL or the model's answer is none of the four.",
        ("SELECT ai_analyze_sentiment('I am happy')",), True),
    Function(
        "ai_fix_grammar", "text", (_TEXT,), "VARCHAR",
        "Corrects the grammar of a text.",
        "NULL when the text is NULL.",
        ("SELECT ai_fix_grammar('This sentence have some mistake')",), True),
    Function(
        "ai_mask", "text", (_TEXT, Param("labels", "ARRAY<VARCHAR>", "The kinds of information to mask, for example ['person', 'email'].", sql="json")), "VARCHAR",
        "Replaces the named kinds of information in a text with [MASKED].",
        "NULL when the text is NULL. The model decides what counts as a person, an address and so on, so do not rely on it for compliance; the PII scan of the AI governance policy is deterministic.",
        ("SELECT ai_mask('John Doe lives in New York. His email is john.doe@example.com.', ['person', 'email'])",), True),
    Function(
        "ai_similarity", "similarity", (Param("expr1", "VARCHAR", "A text."), Param("expr2", "VARCHAR", "A text.")), "FLOAT",
        "The semantic similarity of two texts, from 0 to 1 (1 for equal texts), computed from embeddings.",
        "A relative score, good for ranking. NULL when either text is NULL. Needs an embedding model in AI Gateway (the `embeddings` route). Each distinct text is embedded once per statement.",
        ("SELECT company_name FROM customers ORDER BY ai_similarity(company_name, 'Databricks') DESC LIMIT 10",), True),
    Function(
        "ai_search", "search", (Param("query", "VARCHAR or VARIANT", "The natural-language search query (at most 4,000 characters). JSON input is serialized to text.", sql="json"),
                                Param("knowledge_sources", "VARCHAR (JSON) or VARIANT", "A JSON array (up to 10) of {\"type\": \"vector_search\", \"config\": {\"index_name\": ..., \"text_col\": ..., \"doc_uri_col\": ..., \"filter_columns\": ...}}.", sql="json"),
                                Param("instructions", "VARCHAR", "Guidance for the answer, up to 4,000 characters. It steers the answer only: the query is searched as written.", optional=True),
                                Param("options", "MAP<STRING, STRING> or VARCHAR (JSON)", "'version', 'generate_answer' ('true' default) and 'generate_citations' ('false' default, needs generate_answer).", optional=True, sql="json")), "JSON",
        "Searches AI Search indexes for a question and answers it from the best passages. The Databricks function, over this app's indexes.",
        "Returns JSON text (this app has no VARIANT) shaped like the Databricks VARIANT: `{\"document\": [{\"page_content\", \"doc_uri\", \"metadata\"}], \"answer\": ..., \"citations\": [{\"document_index\": n}]}`. "
        "`citations` is present only when generate_citations is 'true'; `answer` is null when generate_answer is 'false' or nothing was found. NULL when the query is NULL. A knowledge source is an AI Search index you may use (CAN_USE; "
        "an index of a table also needs read access to that table and no row filter or column mask on it). `text_col` and `doc_uri_col` name text columns of the index: `text`, `source`, `id`, a metadata column, or the table's own text and id columns. "
        "Differences from Databricks: the query is searched as written (no generated queries or filters, no reranking model), with hybrid search when the index has full text and vector search otherwise; "
        "the sources are merged by reciprocal rank fusion, duplicates dropped and the best 5 passages kept; `filter_columns` is checked and has no effect; lakebase_search sources are refused. "
        "The answer is a chat call through the AI Gateway route `docintel`, grounded in the passages, which are treated as untrusted data; a reply that cannot be used fails the statement. "
        "Needs an embedding model for the index and, unless generate_answer is 'false', a chat model.",
        ("SELECT ai_search('How do I reset my password?', '[{\"type\": \"vector_search\", \"config\": {\"index_name\": \"support_articles\", \"text_col\": \"text\", \"doc_uri_col\": \"source\"}}]')->>'$.answer'",
         "SELECT ai_search(question, '[{\"type\": \"vector_search\", \"config\": {\"index_name\": \"main.docs.faq\", \"text_col\": \"text\", \"doc_uri_col\": \"source\"}}]', options => MAP {'generate_answer': 'false'})->'$.document' FROM tickets"),
        True),
    Function(
        "ai_enrich", "enrich", (Param("content", "VARCHAR or VARIANT", "The row to enrich. JSON input is serialized to text.", sql="json"),
                                Param("schema", "VARCHAR (JSON)", "A JSON array of field names (strings), or a JSON object of fields: string, integer, number, boolean, enum (up to 500 values), nested objects with `properties`, arrays with `items`, each with an optional `description`."),
                                Param("knowledge_sources", "VARCHAR (JSON) or VARIANT", "A JSON array of {\"type\": \"vector_search\", \"config\": {\"index_name\": ..., \"text_col\": ..., \"doc_uri_col\": ...}} sources to ground the values. web_search is refused.", optional=True, sql="json"),
                                Param("options", "MAP<STRING, STRING> or VARCHAR (JSON)", "'version', 'instructions' (up to 20,000 characters) and 'enableRationale' ('true' default).", optional=True, sql="json")), "JSON",
        "Fills in the fields of a schema for a row with a chat model, optionally grounded in AI Search indexes. The result has the Databricks shape: response, error_message, metadata.",
        "Returns JSON text: `{\"response\": {field: {\"rationale\", \"value\"}}, \"error_message\": null, \"metadata\": {\"sources\": [document addresses]}}` (`{\"value\"}` only when enableRationale is 'false'; nested objects and arrays keep their shape, "
        "a value is null when it cannot be determined). A row the model fails on, or whose answer does not fit the schema, is `{\"response\": null, \"error_message\": ..., \"metadata\": ...}` and does not fail the statement; "
        "wrong arguments, a missing permission and a refusal of the workspace do. NULL when the content is NULL. With knowledge_sources, the first 4,000 characters of the content are searched in each index "
        "(same access rules and merge as ai_search) and the best 5 passages are given to the model as untrusted data; `metadata.sources` lists their addresses. A web_search source is refused: this app never sends row data to a web search service. "
        "`version` is accepted and has no effect. Identical rows are sent once per statement.",
        ("SELECT ai_enrich('Acme Corp sells anvils from Berlin', '[\"industry\", \"city\"]')->'$.response'",
         "SELECT ai_enrich(body, '{\"product\": {\"type\": \"string\"}, \"severity\": {\"type\": \"enum\", \"values\": [\"low\", \"high\"]}}', '[{\"type\": \"vector_search\", \"config\": {\"index_name\": \"product_docs\", \"text_col\": \"text\", \"doc_uri_col\": \"source\"}}]', options => MAP {'enableRationale': 'false'}) FROM tickets"),
        True),
    Function(
        "vector_search", "vector_search", (Param("index", "VARCHAR", "The name of an AI Search index (a constant). A qualified name such as main.docs.name is read as `name`."),
                                           Param("query_text", "VARCHAR", "The text to search for. A column works (in a LATERAL subquery). NULL finds nothing.", optional=True),
                                           Param("query_vector", "ARRAY<FLOAT|DOUBLE|DECIMAL>", "The vector to search for, as many values as the index's vectors. A column works.", optional=True, sql="json"),
                                           Param("num_results", "INT", "How many rows to return, 1 to 100. Default 10.", optional=True, sql="scalar"),
                                           Param("query_type", "VARCHAR", "'ANN' (default, by vector similarity) or 'HYBRID' (vector and full text, needs query_text and an index with full text).", optional=True),
                                           Param("filters_json", "VARCHAR (JSON)", "Not in Databricks SQL. A JSON object of \"column\" or \"column OPERATOR\" (NOT, <, <=, >, >=, LIKE, NOT LIKE) to a value or a list of values (a list is IN).", optional=True),
                                           Param("columns", "ARRAY<VARCHAR>", "Not in Databricks SQL. The index columns to return (score is always returned).", optional=True, sql="json")), "TABLE",
        "Searches an AI Search index and returns the best rows as a table: `SELECT * FROM vector_search(index => 'name', query_text => '...')`. A table function.",
        "All arguments are passed by name. The table has the columns of the index: `id`, `text`, `source`, `section` (indexes of documents) and the metadata columns of an index of a table with their own types, "
        "plus `score` (DOUBLE, an addition: the cosine similarity for ANN, the fused rank score for HYBRID; higher is better). Use it in a LATERAL subquery to search once per row; identical searches of a statement run once. "
        "ANN with query_text embeds it with the index's own embedding model; a query_vector skips the model. With both, ANN uses the vector and HYBRID uses the vector for the similarity side. "
        "You need CAN_USE on the index; an index of a table also needs read access to that table and is refused to a person a row filter or column mask applies to (query the table with SQL instead). "
        "`filters_json` and `columns` are additions: Databricks SQL does not offer them. Only DuckDB runs it.",
        ("SELECT * FROM vector_search(index => 'main.docs.support_articles', query_text => 'refund policy', num_results => 5)",
         "SELECT t.id, s.text, s.score FROM tickets t CROSS JOIN LATERAL (SELECT * FROM vector_search(index => 'support_articles', query_text => t.body, num_results => 2)) AS s",
         "SELECT id, text, score FROM vector_search(index => 'products', query_text => 'red shoes', query_type => 'HYBRID', filters_json => '{\"price <\": 100}', columns => ['id', 'text'])"),
        True, table=True, snippet="vector_search(index => '${1:catalog.schema.index}', query_text => '${2:text}', num_results => ${3:10})"),
)

BY_NAME = {f.name: f for f in FUNCTIONS}
NAMES = frozenset(BY_NAME)


def describe() -> list[dict[str, Any]]:
    return [f.describe() for f in FUNCTIONS]


def prompt_hint(engine: str) -> str:
    """A short paragraph for the system prompt of a SQL assistant (Vyx, the editor assistant, SQL generation): the functions exist only on DuckDB, so any other engine gets nothing."""
    if engine != "duckdb":
        return ""
    documents = [f for f in FUNCTIONS if f.kind in ("parse", "parse_text", "extract", "classify", "decide")]
    texts = [f for f in FUNCTIONS if f.kind in ("generate", "query", "text", "similarity") and f.name != "ai_generate"]
    retrieval = [f for f in FUNCTIONS if f.kind in ("search", "enrich", "vector_search")]

    def call(f: Function) -> str:
        # ai_mask's `labels` is shown as `kinds`: the PII scan of the AI governance policy (Presidio) reads a bare "labels" after a comma as a person's name and would rewrite the
        # assistant's own prompt under the Confidential template (scripts/check_ai_governance.py asserts that product prompts arrive unchanged)
        shown = lambda p: "kinds" if (f.name, p.name) == ("ai_mask", "labels") else p.name  # noqa: E731
        return f"{f.name}({', '.join(f'[{shown(p)}]' if p.optional else shown(p) for p in f.params)})"

    return (f"Document functions are available on this engine: {', '.join(call(f) for f in documents)}. content is a volume path (catalog.schema.volume/folder/file.pdf), a document id or plain text; schema, labels "
            "and policy are the name of a stored configuration or JSON text (ai_extract takes a JSON list of field names, ai_classify a JSON list of label names). ai_extract and ai_classify return JSON in the Databricks shape "
            "(response, error_message): read it with -> and ->> and cast, for example ai_extract(path, '[\"total\"]')->>'$.response.total.value' or ai_classify(text, '[\"a\", \"b\"]')->>'$.response[0].value'; "
            "a document that fails gives an error_message instead of failing the query. Each call can spend model tokens, so try a few rows with LIMIT before a whole folder. "
            "Use them only when the request is about the content of documents. "
            f"Text functions that call a chat model are also available: {', '.join(call(f) for f in texts)}. They return text (ai_similarity a number) and fail the statement when the model fails; use them only when the request asks to summarize, translate, mask, score or generate text. "
            f"Functions over AI Search indexes are available too: {', '.join(call(f) for f in retrieval)}. vector_search is a table function that takes every argument by name, for example "
            "SELECT * FROM vector_search(index => 'support_articles', query_text => 'refund policy', num_results => 5); it returns the columns of the index and a score, and inside a lateral subquery it searches once per row. "
            "ai_search and ai_enrich return JSON text to read with -> and ->>, for example ai_search(q, '[{\"type\": \"vector_search\", \"config\": {\"index_name\": \"support_articles\", \"text_col\": \"text\", \"doc_uri_col\": \"source\"}}]')->>'$.answer'. "
            "Use them only when the request is about searching an index or filling fields from text. "
            "ai_forecast is a table function that forecasts a time series (no model call): SELECT * FROM ai_forecast(TABLE(daily_sales), horizon => <end of the forecast, exclusive>, time_col => 'ds', value_col => 'revenue', group_col => 'region'); "
            "it takes the table first and everything else by name, and returns the time and group columns with revenue_forecast, revenue_upper and revenue_lower for the days after the last observation of each group. "
            "Use it only when the request is to forecast or project a series.")
