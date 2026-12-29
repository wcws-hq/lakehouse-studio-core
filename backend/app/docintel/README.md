# Document Intelligence (`app/docintel`)

Parse, extract from, classify and route documents. Model-agnostic, pluggable, versioned, reproducible, auditable. This README is the contract for the SQL functions, the UI and the agent tools.
Source of truth for every JSON shape: `models.py` (options, configs, results) and `document.py` (the parsed document). Every stored record carries `schema_version`.

```
app/docintel/
  service.py          THE interface (async functions, run as the caller, permission + ACL checks, audit). Use `service.run_sync(coro)` from sync code.
  models.py           pydantic contracts (options, ExtractionSchema, Taxonomy, Policy, results, runs, queues, eval, batches)
  document.py         canonical `docintel.document/v1` (pages, blocks, tables, bboxes 0..1, locate(), renderers)
  errors.py           DocIntelError(code, status, message, details, retryable)
  interfaces.py       Parser, OcrEngine, ModelAdapter, Extractor, Classifier, DecisionEngine, ActionHandler protocols + RunContext
  registry.py         register("parser" | "ocr" | "extractor" | "classifier" | "decision" | "model_adapter" | "action", obj)
  configs.py          versioned schemas / taxonomies / policies (semver, diff, rollback)
  models_adapter.py   gateway model adapter: purpose `docintel`, external-model gate, CAN_QUERY, structured output
  parse/ extract/ classify/ decide/   engines      review.py  evaluation.py  batch.py  results_table.py  pii.py  retention.py  watchers.py
  stores/docintel.py  SQLite persistence (projects, documents, parses, configs, runs, queues, review, training, eval, batches)
```

## Concepts

* **Project**: groups documents, schemas, taxonomies, policies, queues, evaluation sets and batches; holds defaults (`ProjectSettings`) and the results table.
* **Document**: an uploaded or registered file, stored content-addressed (encrypted at rest when configured). Referenced by `document_id` (`doc_...`).
* **Parse**: file -> `Document` (`docintel.document/v1`), cached by `sha256(file bytes + parser id/version + canonical options)` (`parse_hash`). Re-parse with `ParseOptions.reparse`.
* **Configuration**: `schema` (`ExtractionSchema`), `taxonomy` (`Taxonomy`), `policy` (`Policy`): named, immutable semver versions, `"<id>"` (latest) or `"<id>@1.2.0"`. Rollback creates a new version.
* **Run**: one recorded operation (`parse|extract|classify|decide|process`) with results, `RunVersions` (parser, schema/taxonomy/policy ref + content hash, model, prompt template version, settings hash), usage and errors.
* **Review**: queues of items a person accepts or corrects; corrections become training examples (labels), field feedback (calibration) and evaluation examples.

## Python service (`from app.docintel import service`)

All async, run as the caller. `DocInput` = a `document_id` string, or a `DocumentSource` / dict (`{"kind": "volume"|"url"|"bytes"|"workspace"|"path", ...}`), registered into `project_id` first.

| Function | Result |
| --- | --- |
| `create_project(ProjectIn)`, `get_project(id)`, `find_project(id_or_name)`, `list_projects()`, `update_project(id, name=, description=, settings=)`, `delete_project(id, confirm=name)` | `ProjectRecord` |
| `add_document(project_id, filename=, data=\|path=, source=, metadata=, labels=)`, `register_document(project_id, DocumentSource)` | `DocumentRecord` (idempotent by content) |
| `get_document(id)`, `list_documents(project_id, q=, status=, language=, label=, limit=, offset=)`, `delete_document(id)`, `open_original(id)` (context manager, path), `page_image_path(id, page, thumb=)` | |
| `parse(doc, ParseOptions=None, project_id=None, include_document=True)` | `ParseResult(summary, document, run_id)` |
| `load_parsed(document_id)` | `Document` |
| `extract(doc, schema, ExtractOptions=None, project_id=None, parse_options=None)` | `ExtractionResult` |
| `classify(doc, taxonomy, ClassifyOptions=None, project_id=None, extraction=None)` | `ClassificationResult` |
| `decide(policy, facts= \| run_id= \| document=, dry_run=True, project_id=None)` | `DecisionResult` |
| `simulate_policy(policy, samples)` | `list[DecisionResult]` (no side effects) |
| `process(doc, project_id, ProcessOptions=None)` | `RunRecord` (done, or `queued` for large documents / `wait=False`) |
| `ingest(project_id, filename=, data=, metadata=, options=)` | `RunRecord` (queued; inbound endpoint) |
| `get_run(id)`, `list_runs(project_id, ...)`, `cancel_run(id)`, `stream_run(id)` (async iterator of SSE payloads) | |
| `create_config(kind, ConfigIn)`, `get_config`, `list_configs(kind, project_id=, q=)`, `get_version`, `list_versions`, `add_config_version(id, VersionIn)`, `rollback_config(id, to_version)`, `diff_config(id, a, b)`, `update_config`, `delete_config`, `validate_config_body(kind, body)` | `ConfigRecord`, `ConfigVersion`, `ConfigDiff` |
| `create_queue`, `get_queue`, `list_queues`, `update_queue`, `delete_queue`, `list_review_items(project_id, ...)`, `get_review_item(id)`, `review_action(item_id, ReviewActionIn)` | `QueueRecord`, `ReviewItem` |
| `run_evaluation(set_id, EvalRunIn)`, `start_batch(BatchIn)` | `EvalRunRecord`, `BatchRecord` |
| `meta()` | engines, formats, limits, model availability, external switch |

Calls from SQL functions or tools running in worker threads: `service.run_sync(service.extract(...))` (executes on the module's own event loop, keeping the caller's principal).

## REST API (`/api/docintel`)

Errors: `{"detail": "<plain message>", "code": "<stable code>", "details": {...}, "retryable": bool}` with the HTTP status of the code (`errors.CODES`). Lists return `{"items": [...], "total": n, "limit": n, "offset": n}`.
Permissions: `docintel.read` (GET), `docintel.run` (POST of operations, uploads, review actions, batches, evaluation runs), `docintel.manage` (create/change projects, configurations, queues, evaluation sets, purge). Object access lists (kinds
`docintel-project`, `docintel-schema`, `docintel-taxonomy`, `docintel-policy`, `docintel-queue`) via `/api/ml-permissions/{kind}/{id}`. Token scopes: `docintel.read`, `docintel.run`, `docintel.manage`.

| Method and path | Body or query | Returns |
| --- | --- | --- |
| `GET /meta` | | engines, formats, limits, models, `schema_versions` |
| `GET /stats` | `project_id?`, `days=30` | counts, tokens, pages, latency percentiles, cache hit rates, daily series, review backlog |
| `GET /projects`, `POST /projects` | `ProjectIn` | `ProjectRecord` |
| `GET /projects/{id}`, `PUT /projects/{id}`, `DELETE /projects/{id}?confirm=<name>` | `{name?, description?, settings?}` | |
| `GET /projects/{id}/documents` | `q, status, language, label, limit, offset` | page of `DocumentRecord` |
| `POST /documents` | multipart: `project_id`, `file`, `metadata` (JSON), `labels` | `DocumentRecord` 201 |
| `POST /documents/register` | `{project_id, source: DocumentSource, metadata?, labels?}` | `DocumentRecord` |
| `GET /documents/{id}`, `DELETE /documents/{id}` | | |
| `GET /documents/{id}/original` | | file download |
| `GET /documents/{id}/pages/{n}/image` | `thumb=true` | PNG / JPEG |
| `GET /documents/{id}/parsed`, `/markdown`, `/text` | | `Document` JSON, markdown, plain text |
| `GET /documents/{id}/tables/{index}` | `format=json\|csv` | rows of a table (list of dicts / CSV) |
| `GET /documents/{id}/pii` | | `PiiReport` |
| `GET /documents/{id}/runs` | | runs of the document |
| `POST /parse` | `{document_id? \| project_id+source, options?: ParseOptions, include_document?: bool}` | `ParseResult` |
| `POST /extract` | `{document_id? \| project_id+source, schema: "<id>[@ver]" \| ConfigRef \| inline body, options?, parse_options?}` | `ExtractionResult` |
| `POST /classify` | `{..., taxonomy: ..., options?}` | `ClassificationResult` |
| `POST /decide` | `{policy: ..., facts? \| run_id? \| document_id?, dry_run=true, project_id?}` | `DecisionResult` |
| `POST /process` | `{document_id? \| project_id+source, project_id, options?: ProcessOptions}` | `RunRecord` 200 (done) or 202 (queued: poll or SSE) |
| `POST /ingest` | multipart: `project_id`, `file`, `metadata?` | `RunRecord` 202 (event-driven ingestion) |
| `GET /runs` | `project_id, document_id?, kind?, status?, batch_id?, limit, offset` | page of `RunRecord` (light) |
| `GET /runs/{id}`, `POST /runs/{id}/cancel` | | `RunRecord` |
| `GET /runs/{id}/events` | | SSE: `progress`, `ping`, `done` (full `RunRecord`) |
| `GET /{schemas\|taxonomies\|policies}` | `project_id?, q?` | page of `ConfigRecord` |
| `POST /{kind}` | `ConfigIn` | `ConfigRecord` (version 1.0.0) |
| `GET/PUT/DELETE /{kind}/{id}` | PUT: `{name?, description?}` | |
| `GET/POST /{kind}/{id}/versions` | POST: `VersionIn` | `ConfigVersion` |
| `GET /{kind}/{id}/versions/{version}` | | `ConfigVersion` with body |
| `POST /{kind}/{id}/rollback` | `{version, changelog?}` | new `ConfigVersion` |
| `GET /{kind}/{id}/diff` | `from, to` | `ConfigDiff` |
| `POST /{kind}/validate` | `{body}` | normalized body or 422 |
| `GET /schemas/{id}/json-schema` | `version?` | JSON Schema rendering of an extraction schema |
| `POST /policies/simulate` | `{policy, samples: [Facts \| document_id], project_id?}` | `[DecisionResult]` |
| `POST /expressions/check` | `{expression}` | `{ok, error?, variables: [...], functions: [...]}` |
| `POST /taxonomies/{id}/train`, `GET /taxonomies/{id}/classifier`, `POST /taxonomies/{id}/classifier/{model_id}/activate`, `GET /taxonomies/{id}/drift` | | trained model versions, metrics, drift |
| `GET/POST /taxonomies/{id}/training-examples` | | reviewed labeled texts |
| `GET /schemas/{id}/calibration`, `POST /schemas/{id}/calibrate` | | per-field calibrators fitted from review feedback |
| `GET/POST /queues`, `GET/PUT/DELETE /queues/{id}` | `QueueIn` | `QueueRecord` |
| `GET /review/items` | `project_id, queue_id?, status?, assignee?, mine?, overdue?, open_only?` | page of `ReviewItem` |
| `GET /review/items/{id}` | | `{item, actions, document, run}` |
| `POST /review/items/{id}/actions`, `POST /review/items/{id}/claim` | `ReviewActionIn` (carries `expected_version`) | `ReviewItem` (409 `version_conflict` if stale) |
| `GET/POST /eval/sets`, `GET/PUT/DELETE /eval/sets/{id}` | `EvalSetIn` | `EvalSetRecord` |
| `POST /eval/sets/{id}/examples`, `DELETE /eval/sets/{id}/examples/{document_id}` | `[EvalExample]` | |
| `POST /eval/sets/{id}/runs`, `GET /eval/sets/{id}/runs`, `GET /eval/runs/{id}`, `POST /eval/runs/{id}/cancel` | `EvalRunIn` | `EvalRunRecord` |
| `GET /eval/runs/{id}/gate` | `fail=true` returns 412 when a threshold is missed | `{passed, checks: [...]}` |
| `GET /eval/compare` | `a, b` (run ids) | metric deltas and changed examples |
| `GET/POST /batches`, `GET /batches/{id}`, `GET /batches/{id}/items`, `POST /batches/{id}/(cancel\|pause\|resume\|retry)` | `BatchIn` | `BatchRecord` |
| `GET/POST /projects/{id}/watchers`, `DELETE /projects/{id}/watchers/{job_id}` | `{path, pattern, recursive, wait_seconds, options}` | folder watchers (file-arrival jobs of type `docintel`) |
| `GET /projects/{id}/results` | `limit, offset` | rows of the project's results table (governed) |
| `GET /retention`, `POST /retention/purge` | purge: `{project_id?, document_ids?, older_than_days?, include_results, confirm}` | what is purged |

### Job task

A job task of type `docintel` (config below) processes a volume folder through a project; combine with the job's file-arrival trigger for event-driven ingestion.
`{"project_id": "...", "path": "catalog.schema.volume/folder", "pattern": "*.pdf", "recursive": true, "skip_processed": true, "options": {ProcessOptions}}`

## Confidence

See `docs/docintel.md` for the formula. Every field result carries `confidence` (calibrated 0..1) and `confidence_components` (`model`, `grounding`, `validator`, `agreement`).

## Extending

See `docs/docintel.md` ("Extending Document Intelligence"): implement a protocol from `interfaces.py`, register it in `registry`.
