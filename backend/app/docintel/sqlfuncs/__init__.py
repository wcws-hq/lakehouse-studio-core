# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The AI SQL functions: the document functions (`ai_parse_document`, `ai_parse_document_text`, `ai_extract`, `ai_classify`, `ai_decide`) and the Databricks text functions
(`ai_query`, `ai_gen`, `ai_generate`, `ai_summarize`, `ai_translate`, `ai_analyze_sentiment`, `ai_fix_grammar`, `ai_mask`, `ai_similarity`).

The functions are scalar and work over the rows of a query. Each call of the engine hands a vector of up to 2048 rows to one batch run, which

* resolves the caller's project, schema, taxonomy or policy once,
* computes every distinct (document, configuration, options) once,
* runs them concurrently (bounded), each with a time limit and a retry policy for transient failures,
* returns a JSON text per row with the canonical result and an `error` field instead of failing the query when one document fails,
* stops quickly when the statement is cancelled or its time limit passes.

Modules (import them directly; this package keeps its imports light because the DuckDB engine and the dbt plugin import it):

    catalog.py       the function catalog: names, parameters, docs. One source for the engines, the editor's autocomplete and docs/docintel-sql.md
    options.py       the options JSON of a call
    sources.py       what a document argument may be (volume path, document id, bytes, text)
    errors.py        error codes of a row
    batch.py         the batch run and its operations
    textai.py        the text functions: the request of a row, the answer checked against its type, the cache, the embeddings of ai_similarity
    images.py        the images of ai_query (`files`, image parts of a message list): what may be one, the type by content, the limits, reading for the caller
    ddl.py           the DDL types of ai_query (`returnType`, `responseFormat`): parse, JSON Schema, check
    dbx.py           the Databricks option keys and result shape (`response`, `error_message`, `metadata`) of ai_extract and ai_classify
    duckdb_udfs.py   registers the functions on a DuckDB connection (the API process, via a local caller; dbt, via the HTTP caller)
    callbacks.py     the credential and server side of the HTTP caller used by dbt runs
    dbt_plugin.py    the dbt-duckdb plugin
    prepare.py       what the engines that cannot host functions (PostgreSQL, Spark, chDB) do with a statement that calls them
    secretgate.py    `secret(scope, key)`: what a statement may do with it (string literal arguments, no stored secrets, DuckDB only); `secretfn.py` is the run-time lookup (access check, audit,
                     rate limit, redaction). It is not a document function: no catalog entry, but the same UDF registration, macro and callback channel
"""
