# Document Intelligence reference

Document Intelligence turns files into structured, auditable results: it reads documents (PDFs, Word, PowerPoint, Excel, HTML, Markdown, text and scanned images), pulls out the fields you define, classifies them against your own taxonomy, decides what happens next (approve, review, route, trigger a job), and keeps people in the loop where the machine is unsure. Everything is versioned, cited and reproducible, and no part of it depends on one model vendor.

## Overview

The pipeline has four stages, each usable on its own or together as `process`:

1. **Parse** reads a file into the canonical document model `docintel.document/v1`: pages, blocks (paragraphs, headings, lists, tables, figures, formulas, headers and footers) in reading order, bounding boxes, text, language and page images. Results are cached by content.
2. **Classify** assigns labels from a taxonomy you author, with a confidence, citations and an optional rationale.
3. **Extract** fills a schema you author. Every field has a value, a normalized value, a calibrated confidence, citations (page, box, source quote) and a status of found, missing or ambiguous.
4. **Decide** applies a policy of rules and optional model advice to the results and plans actions: send to a review queue, approve, reject, route, trigger a job, call a webhook, write a table, notify.

Around them:

* **Review queues** hold what needs a person. Corrections become training data, calibration data and evaluation examples.
* **Evaluation** measures a schema or taxonomy against labeled documents and works as a CI gate.
* **Batches** and **watchers** run whole folders, with progress, retries, cancel and resume.
* **Results** land in one Delta table per project, in the catalog, so SQL, dashboards, dbt and Vyx can use them.

Where to find it: the Document Intelligence page in the app, the REST API under `/api/docintel` (OpenAPI at `/api/docs`), the SQL functions, the MCP and agent tools `docintel_parse`, `docintel_extract`, `docintel_classify` and `docintel_process`, and the `docintel` job task.

## Projects

A project groups documents, schemas, taxonomies, policies, review queues, evaluation sets and batches, and holds the defaults used by `process`: the default schema, taxonomy and policy, which schema to use for each label, the default review queue, parse options, the results table, limits and retention. Names are unique. Deleting a project deletes everything in it and needs the project's name typed as confirmation.

Access: workspace permissions `docintel.read` (see), `docintel.run` (upload, run, review, batches) and `docintel.manage` (create and change). The built-in Viewer role has `docintel.read`; Editor has all three. Projects, schemas, taxonomies, policies and review queues also have access lists (object kinds `docintel-project`, `docintel-schema`, `docintel-taxonomy`, `docintel-policy`, `docintel-queue`); a schema, taxonomy or policy with no entries can be used by everyone who holds the permission, while a project or a review queue with no entries belongs to its creator and the administrators (people with other roles see it read only only when the workspace shows items to everyone).

## Documents and parsing

Uploads, catalog volume paths, URLs (fetched through the same address guard as other outbound connections: loopback, private and cloud-metadata addresses are refused), base64 bytes and workspace files can all become documents. The file type is detected from its content, not its name. Identical content uploaded twice is stored once.

Supported types: PDF (digital and scanned), DOCX, PPTX, XLSX, HTML, Markdown, plain text and CSV, PNG, JPEG, TIFF (multi-page), WebP, BMP, GIF and EML.

**Strategies** (`ParseOptions.strategy`):

* `auto` (default): digital PDFs go through layout analysis with table structure; scanned or mixed PDFs and images are OCR'd; Office, HTML and text files use native readers.
* `fast`: PDF text layer only (no tables), the quickest path.
* `layout`: layout analysis without OCR.
* `ocr`: OCR every page.

Layout analysis and OCR run in separate worker processes (warm, bounded in number, with time and memory limits and cancellation) so a bad file can never take the server down. The default OCR engine is RapidOCR through Docling; Tesseract is used when the binary is installed and chosen with `ocr_engine: "tesseract"`. Other engines register in the engine registry (see Extending Document Intelligence).

**The canonical model.** Every parser returns the same JSON: `pages` with size and text source, `blocks` in reading order each with a type, page, text, confidence where known, language and a bounding box normalized to 0..1 of the upright page (origin top-left), tables with cells (row, column, spans, header flags), figures with captions, plus `markdown`, `text`, `provenance` (parser, versions, options, timings, warnings) and `stats`. Table rows export as a list of dicts, ready for a DataFrame.

**The cache.** The parse key is the SHA-256 of the file bytes, the parser id and version, the OCR engine and version and the canonical options. The same key returns the stored result instantly; `reparse` bypasses it. Page images and thumbnails are stored next to it.

**Limits and safety.** Size and page limits are workspace settings (project settings can change them within hard ceilings) and count against the daily pages quota. Unsupported types, too many pages, oversized files, zip bombs (Office files that expand by more than 100 times) and decompression-bomb images are refused before any parsing, with a clear error code. A password-protected PDF is stored (without a page count) and read only when its password is passed in the parse options of that call (`encrypted_pdf` otherwise, or when the password is wrong); the password is never stored or part of a cache key, so a run that is queued and later restarted, a batch and a watcher cannot carry it. A `process` of a text, CSV or Office file above 64 KB is queued (202) like one above the inline page limit, because a model reads it in windows however few pages it has.

**What the reader sees.** Text a person cannot see is not read: in a PDF, white text on a page that has no coloured shape or picture at all (on any other page white text is kept, because it may sit on a coloured band), text outside the page or more than four times as wide as the page, and invisible text on a page without a scan picture (the invisible text layer of OCR'd scans is kept); in Word, hidden text and white text outside tables. The parse says so in its warnings with the first few texts, because such text is the way to plant values or instructions that nobody reviews. Text of tiny size, text inside PDF form XObjects, white text on pages with coloured shapes, white text inside Word tables and hidden text in PowerPoint and Excel cells is not inspected (HTML elements marked hidden and hidden sheets are skipped). A scan fed sideways or upside down is turned upright before OCR (the text lines decide: how they run and which way the line classifier says they face), with a warning. A PDF page whose text layer is large but of which layout analysis kept under a fifth (Docling drops pages it takes for a picture, such as a very large dense table) is read from its text layer instead, without tables, with a warning.

## Extraction schemas

A schema lists fields. Each field has a type (`string`, `number`, `integer`, `boolean`, `date`, `enum`, `currency`, `array`, `object`), a description, whether it is required, examples, aliases, validators (`pattern`, `enum`, `minimum`, `maximum`, `min_length`, `max_length`), a date order for ambiguous dates and optional rules. Arrays of objects extract tables, for example invoice line items. `GET /api/docintel/schemas/{id}/json-schema` renders a schema as standard JSON Schema.

**Engines.** `rules` extracts without any model, so it works offline and costs nothing: regular expressions, anchors ("the text after Invoice number"), key-value lines, a table cell by row and column header, and whole tables mapped to array fields. `llm` asks a model through the AI gateway route `docintel`, with JSON-schema constrained decoding where the provider supports it and a repair loop (up to two corrections) where it does not. `hybrid` (the default when a model is available) runs rules first and asks the model for the rest, using agreement between the two as evidence. A field can override the engine.

**Grounding.** Every value the model returns comes with a verbatim quote. The quote is located in the parsed text; a value whose quote cannot be found is not accepted as the field's value (it is kept as a candidate with its validation errors). This is also the defence against hallucination and against prompt injection: text inside a document that tells the model to ignore its instructions cannot add fields, change the output shape, or put a value into a result that is not in the document.

**Citations.** Each value carries the page, the bounding box of the line or table cell where the quote sits, and the quote.

**Long documents.** Text is split by page windows that fit the model, tables stay whole where they fit, and answers are merged; a second pass can re-check low-confidence fields.

**Multilingual.** Prompts and normalizers handle English, German, French, Spanish, Italian, Dutch and Portuguese dates, numbers, currencies and booleans; other languages work through the model.

## Classification taxonomies

A taxonomy is a flat or hierarchical list of labels with descriptions and examples, optional multi-label, a scope (document, page or extracted field values) and an unknown policy: use a reserved unknown label (`mode: label`), keep the best guess and send to review (`review`), or return nothing (`drop`). **The unknown label is reserved**: it defaults to `unknown` and no label of the taxonomy may have the same name (any letter case, any level), so a catch-all label such as `other` is an ordinary label that documents can be classified into and evaluated against, and a result is `unknown` only when no label reached `min_confidence`. Saving a taxonomy whose unknown label equals one of its labels is refused (`taxonomy_invalid`). Taxonomies saved before this rule with that clash are migrated when the server starts: the unknown label of those versions is renamed to `unknown` (or `unknown_` when `unknown` is itself a label) and their stored body, hash and changelog are rewritten, the one case where a stored version changes. In an evaluation set an expected label equal to the unknown label means "no label should be chosen".

**Engines.** `llm` classifies zero- or few-shot through the gateway. `embedding` compares the text with label prototypes and the centroids of reviewed examples (nearest centroid, kNN with enough data). `local` is a model trained on your reviewed labels: TF-IDF features with logistic regression or a calibrated linear SVM, cross-validated, versioned, and stored with its metrics.

**Engine policy** (`auto`, the default): the model is used until enough reviewed examples exist (`min_labeled`) and the trained local model passes its cross-validation accuracy bar; then the local model decides, and the model answers when the local confidence falls below `local_threshold`. `ensemble` averages the available engines by weight.

**Active learning.** Reviewed corrections are training examples. Training from the Taxonomies page (or `POST /taxonomies/{id}/train`) produces a new model version with cross-validation accuracy, macro-F1, per-label precision and recall, a confusion matrix and a calibration error; a new version is activated only when it is not worse than the current one. **Drift** compares recent predictions with the model's training reference: label-distribution PSI and Jensen-Shannon distance, shift in mean confidence, and the share of low-confidence predictions (PSI below 0.1 is fine, below 0.25 is a watch, above that is drifted).

## Decision policies

A policy maps results to actions. It has ordered rules, each with a `when` expression and a list of actions, default actions for when no rule fires, and an optional model-assisted step.

**Expressions** use a small safe language (no code is ever executed): `and`, `or`, `not`, comparisons, `in`, arithmetic, conditional expressions, lists and dictionaries, and a fixed set of pure functions. Variables: `label`, `labels`, `label_confidence`, `scores`, `fields`, `field_confidence`, `field_status`, `missing`, `confidence`, `needs_review`, `pii`, `pii_count`, `pages`, `language`, `filename`, `document_id`, `extra` (the document's `metadata` and `tags`, the engines that ran, and `prompt_injection`: true when text in the document reads like an instruction to an AI model). Functions include `len`, `min`, `max`, `abs`, `round`, `sum`, `any`, `all`, `lower`, `upper`, `contains`, `startswith`, `endswith`, `matches` (regular expression with a time limit), `has_label`, `field`, `conf`, `missing`, `is_set`, `to_number`, `days_between` and `today`. For example: `has_label("invoice") and field("total", 0) > 1000 or conf("vendor") < 0.8`, or `extra.prompt_injection` to send a suspicious document to a person. Expressions are length, depth and step limited; `POST /api/docintel/expressions/check` explains errors with a position.

**Actions:** `route` (to a queue, team, user or agent), `auto_approve`, `flag_review`, `reject`, `trigger_job`, `webhook` (delivered through the outbound webhook service to subscriptions of the `docintel.decision` event), `write_table` (append a row through the governed engine), `notify` and `tag`. Actions run as the caller, are audited, and each result is recorded per action.

**Explanations and dry runs.** A decision lists every rule that fired with a plain sentence and the values the expression read. `decide` and `POST /policies/simulate` default to a dry run: they report the planned actions without executing anything, on facts you give or on the stored results of sample documents.

**Model-assisted decisions** are optional and always logged: only when no rule fired or confidence is low, only among the allowed action types, never for jobs, webhooks or table writes, and the model sees the facts, not the document text.

**Versions.** Policies are versioned like schemas; every decision records the exact policy version.

## Review queues

A queue has a project, an optional SLA, a default priority, assignees (round robin) and an optional escalation queue; its access list (`docintel-queue`: view, review, manage) says who may work it. An item carries what the run proposed, why it was flagged, a priority, an assignee, a due time and a version number.

Actions: accept, correct a value, correct a label, reject, escalate, assign, comment and reopen. Every action is kept in the item's history. Updates use optimistic concurrency: send the item's `expected_version`; a stale version answers 409 and nothing is overwritten.

**Corrections feed learning.** A corrected label becomes a training example; every accepted or corrected field becomes feedback for confidence calibration; and the corrected values are added to the project's `reviewed` evaluation set. Corrections can also be made without a queue from the document view.

## Evaluation

An evaluation set is a list of documents with the values and labels you expect, plus optional thresholds. A run executes the extraction and classification you choose (engine, model, version) against every document without using caches and reports:

* per field: exact and normalized accuracy, precision, recall and F1, with micro and macro averages;
* labels: accuracy, per-label precision, recall and F1, a confusion matrix, multi-label Jaccard;
* calibration: expected calibration error, reliability bins and Brier score;
* citation precision: share of values whose citation is grounded and contains the expected value;
* latency percentiles, tokens and coverage.

Runs are stored with their exact versions and logged to MLflow in the experiment `docintel/<project>`. `GET /api/docintel/eval/compare` shows deltas and regressions between two runs. `GET /api/docintel/eval/runs/{id}/gate` returns pass or fail against the set's thresholds (or overrides) and, with `fail=true`, answers HTTP 412 on a miss: use it as a CI gate. In the CLI, `lakehouse docintel eval run <set> --project P --fail-under 0.9` follows the run and exits 0 when every threshold is met, 4 when one is missed and 1 when the run itself failed; `eval gate <run>` repeats the check on a finished run. `--fail-under` is field F1 for a set with a schema and label accuracy for a taxonomy-only set. `lakehouse docintel export P -o file` writes the results table as CSV, or as JSON (`{columns, rows}`) with `--json`.

## Batches

A batch processes every file of a volume folder, rows of a table that hold paths or URLs, an explicit list or a set of documents. It has progress, a concurrency limit, a rate limit per minute, retries with the platform retry policy (only retryable errors retry), an error-rate stop, cancel, pause, resume and retry of failed items. Progress is checkpointed per item, so after a server restart the batch continues with exactly the items that were not finished.

**Event-driven ingestion.** A watcher is a job with a file-arrival trigger on a volume folder whose task (`docintel`) processes the new files through a project. The inbound endpoint `POST /api/docintel/ingest` accepts a file from a scanner, a mail gateway or a webhook and starts processing without waiting.

**Results table.** Each project writes a Delta table (default `<catalog>.docintel.<project>`) with one row per run: document id, hash, parse reference, label and confidences, all fields as JSON and as typed columns, citations, decision, exact versions and timestamps. The view `<table>_latest` keeps the newest row per document. Query it with SQL, build dashboards on it, or reference it from dbt and Vyx; row filters and masks apply as for any table.

## Confidence

Every field carries a confidence from 0 to 1 built from four components, each between 0 and 1 and dropped when unavailable:

* **model**: the confidence the model reported, shrunk toward 0.5 because small models are over-confident: `m' = 0.5 + 0.8 * (m - 0.5)`. For rule results this is the rule's prior (default 0.9).
* **grounding**: 1.0 when the quote is found verbatim in the parsed text and contains the value, a fuzzy score when it is found approximately, 0 when it is not found.
* **validator**: 1 when the type, pattern, enum and range checks pass, 0 when one fails.
* **agreement**: the share of sources (rules, model, second pass, chunks) that give the same normalized value; absent when only one source spoke.

The combined value is the weighted mean `0.35 * model + 0.30 * grounding + 0.15 * validator + 0.20 * agreement`, with the weights of unavailable components renormalized. Two hard caps follow: a value that is not grounded (grounding below 0.5) cannot exceed 0.40, and a value that fails validation cannot exceed 0.30. When enough reviewed feedback exists for a field (at least 30 samples with both outcomes), an isotonic calibrator fitted to that feedback maps the number to the observed accuracy, and the calibration error in evaluations shows how well it holds.

Confidence for a classification is the engine's probability; for a hierarchical label it is the product of the probabilities down the path. The overall confidence of an extraction is the lowest confidence among the required fields that were found, else the mean of the found fields.

## Settings and privacy

**Models.** Document text reaches a model only through the AI gateway route `docintel` (Settings, AI Gateway, Routing), with that route's fallbacks, per-endpoint access lists and token quotas. By default only models on this machine are used (a self-hosted provider such as Ollama reached on a loopback address). To let cloud providers or remote servers read documents, an administrator turns on **Document Intelligence: allow external models** in Settings; until then, a route that only has external models fails with a clear error rather than sending anything. Choosing an external model explicitly is refused the same way. The rules engine and the trained local classifier never use a model at all.

**Prompt injection.** Document text is delimited as untrusted data and never treated as instructions; model output is constrained to the schema, keys outside it are dropped, and every value must be grounded in the document. On top of that a deterministic heuristic (`app/docintel/injection.py`) flags lines that read like instructions to an AI model: overrides ("ignore all previous instructions"), requests for the system prompt, keys or environment variables, role changes, chat-template markers, messages addressed to the model and requests to change a field or a label, in English, German, French, Spanish, Italian, Portuguese, Dutch, Russian, Turkish, Chinese, Japanese, Korean and Arabic. A flagged line is reported as `injections` (`code` `prompt_injection_suspected`, page, start of the line) on the extraction and the classification and as a `prompt_injection_suspected` warning; policies read it as `extra.prompt_injection`; a value quoted from it is refused (kept as a candidate with the reason); and the line is withheld from the text a model reads (the model sees a marker), so it cannot steer a field or a label. It is a heuristic: a rephrased or unlisted-language attack is not flagged, and a document that merely talks about prompts is. Grounding is the real defence: a flagged or unflagged instruction cannot add a field, change the output shape, or put a value into a result that the document does not show.

**Personal data.** Presidio-based detection reports entity types and counts per document and page (`GET /api/docintel/documents/{id}/pii`) and feeds policies through `pii` and `pii_count`. A parse option redacts personal data from the stored text and markdown; with a project setting, only redacted text is ever stored. Extraction can redact the text it sends to a model.

**Encryption at rest.** Turn on **Document Intelligence: encrypt stored documents** (or the project setting) and original files and parsed models are encrypted with the environment's key. Page images stay unencrypted inside the owner-only data directory.

**Retention and purge.** A retention period (workspace or project) purges documents, parsed models and, optionally, results after a number of days. `GET /api/docintel/retention` previews what a purge would remove and the exact sentence to type; `POST /api/docintel/retention/purge` does it. A tombstone keeps name, hash and size so the audit trail stays meaningful.

**Quotas.** Document pages per day and Document Intelligence tokens per day (workspace and per person) are quota kinds on the Quotas page; they also count towards AI tokens per day. Parse cache hits cost no pages.

**Limits.** Largest file, most pages, parser processes, parse time limit and the largest document processed inline are workspace settings (`docintel.*`).

**Audit.** Every run, configuration change, review action, purge and watcher change is in the audit log (`docintel.*` actions); outbound webhooks can subscribe to `audit.docintel.*`, `docintel.completed`, `docintel.review_needed`, `docintel.failed` and `docintel.decision`.

**Data residency.** Documents, parsed models, results and trained classifiers stay in this environment's data directory and its Delta tables. Nothing leaves it except text sent to a model you allowed, and webhooks you subscribed. Environment promotion carries configurations (schemas, taxonomies and policies with their whole version history, project defaults and review queues), never documents; applying it twice reports every object `unchanged`, the preview lists new, changed and unchanged objects with before and after, and a rollback adds a new version with the previous content (versions are never deleted). Backups and environment clones include the Document Intelligence database, original files and parsed models. A restore or clone made without secrets does not carry the encryption key: documents that were stored encrypted become `purged` (their results stay), documents stored in the clear work as before; a backup with secrets and its passphrase restores encrypted documents readable. A document that was purged stays purged when someone tries to read or parse it.

**Token scopes.** API tokens can carry `docintel.read`, `docintel.run` and `docintel.manage`; routes without a scope are denied to scoped tokens.

## Using the interface

The [Document Intelligence](/docintel) page lists your projects. Opening one shows the tabs Overview, Documents, Review, Schemas, Taxonomies, Policies, Evaluation, Batches and Settings. The Catalog volume view has a Read with Document Intelligence button that carries a folder into a project.

**Overview.** Volume, throughput, the share of documents approved without a person against sent to review, the confidence distribution, documents per class, field fill rates, failures by cause, latency, model cost and the newest rows of the results table. A checklist at the top lists what the project still lacks.

**Documents.** Drop files anywhere on the page, choose several files, register files from a volume path, or fetch a URL. Large files and many files are queued, with retry and cancel. Select rows to process them (more than five documents become a batch), re-run them with other versions, download the list or delete them. Press `/` to search.

**Document viewer.** The page images sit on the left with boxes for text blocks, tables, figures and extracted fields; hover a box for its text, click a field on the right to jump to its source and click a field box to select the field. Tabs: Structure, Tables (with export), Markdown, JSON, Fields (confidence breakdown, citations, corrections), Labels (rationale, scores), Decision (why each rule fired) and History (parser, versions, timings, cost, every run). Re-run with other schema, taxonomy or policy versions shows an outcome diff against the current result. Keys: `[` and `]` or `J` and `K` change page, `+`, `-` and `0` zoom, `F`, `B`, `T` and `G` toggle the field, block, table and figure boxes, `N` and `P` move between fields, `E` edits the selected field and Esc clears the selection.

**Builders.** Schemas, taxonomies and policies are edited visually and as JSON, validated while you type, and saved as new immutable versions with a changelog. The Versions tab compares any two versions, marks breaking changes and rolls back by saving the old content as a new version. Schemas can be created from templates, imported from or exported to JSON Schema, or suggested from a sample document, and have a Try it tab that runs the unsaved draft on a document and a Calibration tab. Taxonomies have a Model tab with training from reviewed labels, the confusion matrix, drift and training examples. Policies use an expression editor with completion and validation, and a Simulate tab that shows the rule trace for sample documents or hand-written facts without taking any action.

**Calibration and training data.** The Calibration tab of a schema fits a calibrator per field from reviewed corrections, draws the reliability curve and, for a target accuracy you choose (90, 95 or 99 percent), suggests a review threshold: the lowest raw confidence at which every required, calibrated field is right that often. Apply writes it to the project as the extraction setting `review_below`, so a result with a required field under it goes to review. A field that never reaches the target is listed instead of getting a threshold. In the Training data tab of a taxonomy the reviewed examples are searched and filtered by label, added one at a time, or imported from a CSV with the columns `text,label` (separate several labels of one text with `|` when the taxonomy takes more than one). Rows whose label the saved version does not have are skipped and shown in the preview.

**Typed exports.** Excel and Parquet files of a parsed table (Tables tab of the viewer) get typed columns: a column whose filled cells are all numbers (plain, with thousands separators or a currency sign) or all dates (ISO, with a month name, or day first or month first when the column settles it) becomes number or date cells, and any other column stays text. The lists of documents, review items and batch items type their count, confidence and time columns the same way.

**Review.** A queue shows its items as a board or a list. Start reviewing opens review mode: the document with its boxes beside the proposal. `A` accepts, `Enter` submits corrections, `R` rejects with a reason, `E` escalates, `S` skips, `C` claims, `J` and `K` (or `]` and `[`) change item, `N` and `P` change field. Every correction feeds training, calibration and evaluation.

**Evaluation and batches.** Evaluation sets hold labeled documents and thresholds; runs show metrics, the confusion matrix, calibration and the gate, compare with other runs and link to MLflow. A batch is started on a volume folder, a table column or a list of paths; it can be paused, resumed, canceled and retried, and its failures are grouped by cause.

**Settings.** Defaults for schema, taxonomy, policy and queue, how documents are parsed, the external-model gate, redaction, encryption, limits, retention and purge, quota use and folder watchers. Only an administrator can change the external-model gate.

## Extending Document Intelligence

The engine is built from replaceable parts behind small interfaces in `app/docintel/interfaces.py`. Nothing in the pipeline names a vendor.

| Interface | Does | Built in |
| --- | --- | --- |
| `Parser` | file to canonical `Document` | `docling`, `pdf-text`, `ocr-pages`, `text`, `html`, `docx`, `pptx`, `xlsx`, `eml` |
| `OcrEngine` | image to text lines with boxes | `rapidocr`, `tesseract` |
| `ModelAdapter` | chat and embeddings, the only door text leaves through | `gateway` |
| `Extractor` | candidate values for fields | `rules`, `llm` |
| `Classifier` | scores over taxonomy labels | `llm`, `embedding`, `local` |
| `DecisionEngine` | results to planned actions | `rules` |
| `ActionHandler` | executes one action type | `route`, `auto_approve`, `flag_review`, `reject`, `trigger_job`, `webhook`, `write_table`, `notify`, `tag` |

An engine is an object with the attributes and methods of its protocol (no base class). Register it once:

```python
from app.docintel import registry

class MyOcr:
    id, label, version = "my-ocr", "My OCR", "1.0"
    def available(self) -> bool: ...
    def recognize(self, image, languages): ...   # list[OcrLine]

def register(registry):
    registry.register("ocr", MyOcr())
```

Where plugins are found, in order: the built-ins, Python entry points in the group `lakehouse.docintel` (an entry point is a module with `register(registry)` or a callable taking the registry), and modules named in the environment variable `LAKEHOUSE_DOCINTEL_PLUGINS` (comma separated import paths). A plugin that fails to import is logged and skipped. A duplicate id is refused unless the plugin passes `replace=True`.

**Choosing engines.** Parse options name an OCR engine by id (`ocr_engine`); extraction and classification choose engines by `engine`; model-backed engines call `ctx.models`, so swapping the model vendor means registering another `ModelAdapter` or changing the gateway route, with no change to engines.

**Reproducibility.** A parser's `version` is part of the cache key: bump it when its output changes. Prompts carry a template version (`PROMPT_TEMPLATE_VERSION`), recorded on every model-backed result together with the model id, the schema, taxonomy and policy versions and their content hashes, and a hash of the options.

**Versioned formats.** The document model, results, runs, reviews and evaluation records carry `schema_version` (`docintel.document/v1`, `docintel.extraction/v1`, and so on). When a model changes incompatibly, add the new version to `SCHEMA_VERSIONS`, register a migration function in `app/docintel/migrations.py` and records are upgraded on read; nothing is rewritten in place. Configuration objects are immutable semver versions with diff, changelog and rollback.

**Open formats.** Results are written to Delta tables (Parquet files), the document model is plain JSON, and trained classifiers are scikit-learn files with their metrics stored as JSON.
