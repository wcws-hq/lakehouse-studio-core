// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * TypeScript mirror of the JSON of Document Intelligence. The single source of truth is backend/app/docintel/models.py (options, configurations,
 * results) and document.py (the parsed document); backend/app/docintel/README.md lists the REST API. Change those first, then this file.
 */

export type Page<T> = { items: T[]; total: number; limit: number; offset: number };

/** Normalized rectangle: 0..1 of the page, origin top-left. */
export type BBox = { x0: number; y0: number; x1: number; y1: number };

// ---------------------------------------------------------------- the parsed document (document.py)

export type BlockType = "paragraph" | "heading" | "list" | "table" | "figure" | "formula" | "header" | "footer" | "caption" | "code" | "other";
type TableCell = { row: number; col: number; row_span: number; col_span: number; text: string; header: boolean; bbox: BBox | null; confidence: number | null };
export type DocTable = { rows: number; cols: number; cells: TableCell[]; header_rows: number; caption: string | null };
type DocLine = { text: string; bbox: BBox; confidence: number | null };
export type Block = {
  id: string;
  type: BlockType;
  page: number;
  bbox: BBox | null;
  text: string;
  order: number;
  level: number | null;
  ordered: boolean | null;
  items: string[] | null;
  confidence: number | null;
  language: string | null;
  lines: DocLine[];
  table: DocTable | null;
  figure: { caption: string | null; description: string | null; kind: string | null; image_ref: string | null } | null;
  source: "text_layer" | "ocr" | "native" | "layout_model";
  text_start: number | null;
  text_end: number | null;
};
export type DocPage = {
  number: number;
  width: number;
  height: number;
  unit: "pt" | "px" | "slide" | "none";
  rotation: number;
  text_source: "text_layer" | "ocr" | "native" | "mixed" | "none";
  language: string | null;
  image: { thumb: string | null; full: string | null; width_px: number | null; height_px: number | null } | null;
  name: string | null;
};
export type ParsedDocument = {
  schema_version: string;
  content_hash: string;
  file_sha256: string;
  filename: string;
  mime: string;
  language: string | null;
  languages: { code: string; confidence: number }[];
  page_count: number;
  pages: DocPage[];
  blocks: Block[];
  markdown: string;
  text: string;
  metadata: Record<string, unknown>;
  provenance: {
    parser: string; parser_version: string; ocr_engine: string | null; ocr_engine_version: string | null; options: Record<string, unknown>; strategy: string | null;
    libraries: Record<string, string>; timings_ms: Record<string, number>; warnings: string[]; started_at: string | null; worker_pid: number | null;
  };
  stats: { chars: number; words: number; blocks: number; tables: number; figures: number; ocr_pages: number; mean_confidence: number | null };
};

// ---------------------------------------------------------------- common

export type Usage = { pages: number; tokens_in: number; tokens_out: number; model_calls: number; cache_hits: number; parse_ms: number; llm_ms: number; total_ms: number; cost_usd: number | null };
export type ConfigRef = { id: string; version?: string | null };
export type ResolvedRef = { id: string; name: string; version: string; content_hash: string };
export type Citation = { page: number | null; bbox: BBox | null; quote: string; block_id: string | null; grounded: boolean; match_score: number; source: "llm" | "rule" | "table" | "review" | "model" };

// ---------------------------------------------------------------- documents, parsing, options

export type ParseOptions = {
  strategy: "auto" | "fast" | "layout" | "ocr"; ocr_engine: string; languages: string[]; tables: boolean; images: boolean; figure_descriptions: boolean;
  max_pages: number | null; page_range: number[] | null; reparse: boolean; redact_pii: boolean; reorder: boolean;
};
export type ExtractOptions = {
  engine: "auto" | "rules" | "llm" | "hybrid"; model: string | null; second_pass: "off" | "auto" | "always"; second_pass_threshold: number; ground: boolean; ground_min_score: number;
  window_pages: number | null; max_chunk_chars: number; max_output_tokens: number; temperature: number; redact_before_model: boolean; review_below: number | null;
};
export type ClassifyOptions = {
  engine: "auto" | "llm" | "embedding" | "local" | "ensemble" | null; model: string | null; scope: "document" | "page" | "field" | null; fields: string[] | null;
  rationale: boolean; citations: boolean; top_k: number; max_chars: number; redact_before_model: boolean;
};
export type ProcessOptions = {
  parse: Partial<ParseOptions>; classify: Partial<ClassifyOptions> | null; extract: Partial<ExtractOptions> | null; skip: ("classify" | "extract" | "decide")[];
  schema_ref: ConfigRef | null; taxonomy_ref: ConfigRef | null; policy_ref: ConfigRef | null; dry_run: boolean; reuse: boolean; wait: boolean | null; persist: boolean; store_run: boolean;
};

type DocumentStatus = "stored" | "parsing" | "parsed" | "failed" | "purged";
export type DocumentRecord = {
  id: string; project_id: string | null; filename: string; mime: string; size: number; sha256: string; pages: number | null; language: string | null; status: DocumentStatus;
  error: { code?: string; message?: string; [k: string]: unknown } | null; source: { kind?: string; ref?: string }; parse_hash: string | null; encrypted: boolean;
  metadata: Record<string, unknown>; labels: string[]; retention_until: string | null; created_by: string; created_at: string;
};
/** The newest result of a document, as the document list shows it. Null for a document that was never processed. */
type DocumentLatest = {
  run_id: string; status: RunStatus; label: string | null; label_confidence: number | null; confidence: number | null; outcome: DecisionResult["outcome"] | null;
  queue_id: string | null; review_item_id: string | null; needs_review: boolean; finished_at: string | null;
};
/** A document in the project's document list: the record plus its newest result. */
export type DocumentRow = DocumentRecord & { latest: DocumentLatest | null };
type ParseSummary = {
  parse_hash: string; document_id: string | null; cached: boolean; page_count: number; language: string | null; strategy: string | null; parser: string; parser_version: string;
  ocr_engine: string | null; stats: Record<string, unknown>; warnings: string[]; timings_ms: Record<string, number>; created_at: string;
};
export type ParseResult = { summary: ParseSummary; document: ParsedDocument | null; run_id: string | null };
export type PiiReport = { entities: { entity: string; count: number; max_score: number }[]; total: number; pages: Record<string, number>; redacted: boolean; engine: string };

// ---------------------------------------------------------------- extraction schema (authored)

export type FieldType = "string" | "number" | "integer" | "boolean" | "date" | "enum" | "array" | "object" | "currency";
export const FIELD_TYPES: FieldType[] = ["string", "number", "integer", "boolean", "date", "enum", "currency", "array", "object"];
export type RuleSpec = {
  kind: "regex" | "anchor" | "key_value" | "table_cell" | "table_column";
  pattern?: string | null; group?: string | number | null; flags?: string; occurrence?: number | "last"; labels?: string[];
  take?: "rest_of_line" | "next_line" | "number" | "date" | "amount" | "token"; row_label?: string | null; column?: string | null;
  columns?: Record<string, string | string[]>; min_match?: number; page?: number | null; confidence?: number;
};
export type FieldSpec = {
  name: string; type: FieldType; description: string; required: boolean; examples: unknown[]; aliases: string[]; instructions: string; enum: string[] | null; pattern: string | null;
  min_length: number | null; max_length: number | null; minimum: number | null; maximum: number | null; date_order: "DMY" | "MDY" | "YMD" | "auto"; currency: string | null;
  item_type: FieldType | null; fields: FieldSpec[]; rules: RuleSpec[]; engine: "auto" | "rules" | "llm" | "hybrid";
};
export type ExtractionSchema = { name: string; description: string; instructions: string; fields: FieldSpec[]; strict: boolean };

export type FieldResult = {
  name: string; type: string; status: "found" | "missing" | "ambiguous"; value: unknown; normalized_value: unknown; confidence: number;
  confidence_components: Record<string, number | null>; citations: Citation[]; candidates: { value?: unknown; confidence?: number; quote?: string }[];
  validation_errors: string[]; provenance: Record<string, unknown>;
  items: { values: Record<string, unknown>; raw: Record<string, unknown>; confidence: number; citations: Citation[]; source: string }[] | null;
};
export type ExtractionResult = {
  schema_version: string; schema_ref: ResolvedRef | null; document_id: string | null; parse_hash: string; fields: Record<string, FieldResult>; values: Record<string, unknown>;
  missing_required: string[]; overall_confidence: number; needs_review: boolean; engine: string; model: string | null; warnings: string[]; usage: Usage;
};

/** `GET /schemas/{id}/calibration` and `POST /schemas/{id}/calibrate` (models.py: CalibrationState, CalibrationRun). */
export type CalibrationFit = { n: number; base_rate: number; ece_before: number; ece_after: number; steps: number };
/** Raw confidence `x[i]` maps to the observed share right `y[i]`. */
export type FieldCalibrator = CalibrationFit & { method: "isotonic"; x: number[]; y: number[] };
export type CalibrationState = { schema_id: string; schema_name: string; calibrators: Record<string, FieldCalibrator>; feedback_counts: Record<string, number> };
export type CalibrationRun = { schema_id: string; fitted: Record<string, CalibrationFit>; skipped: Record<string, string> };

// ---------------------------------------------------------------- classification taxonomy (authored)

export type LabelSpec = { name: string; description: string; examples: string[]; aliases: string[]; children: LabelSpec[] };
export type UnknownPolicy = { mode: "label" | "review" | "drop"; label: string; min_confidence: number };
export type EngineMode = "auto" | "llm" | "embedding" | "local" | "ensemble";
export type EnginePolicy = { mode: EngineMode; min_labeled: number; local_threshold: number; llm_fallback: boolean; weights: Record<string, number>; min_cv_accuracy: number };
export type Taxonomy = {
  name: string; description: string; labels: LabelSpec[]; multi_label: boolean; scope: "document" | "page" | "field"; unknown: UnknownPolicy; engine: EnginePolicy; instructions: string; few_shot: number;
};
export type LabelScore = { label: string; path: string[]; confidence: number; level_confidences: number[] };
export type ClassificationResult = {
  schema_version: string; taxonomy_ref: ResolvedRef | null; document_id: string | null; parse_hash: string; scope: string; labels: LabelScore[]; scores: Record<string, number>;
  unknown: boolean; needs_review: boolean; engine: string; engine_details: Record<string, unknown>; rationale: string | null; citations: Citation[];
  pages: ClassificationResult[] | null; fields: Record<string, ClassificationResult> | null; model: string | null; warnings: string[]; usage: Usage;
};

// ---------------------------------------------------------------- decision policy (authored)

export type ActionType = "route" | "auto_approve" | "flag_review" | "reject" | "trigger_job" | "webhook" | "write_table" | "notify" | "tag";
export const ACTION_TYPES: ActionType[] = ["route", "auto_approve", "flag_review", "reject", "trigger_job", "webhook", "write_table", "notify", "tag"];
export type PolicyAction = { type: ActionType; params: Record<string, unknown> };
export type PolicyRule = { id: string; name: string; description: string; when: string; then: PolicyAction[]; stop: boolean; enabled: boolean };
export type Policy = {
  name: string; description: string; rules: PolicyRule[]; default: PolicyAction[]; first_match: boolean;
  llm: { enabled: boolean; when_confidence_below: number; instructions: string; allowed_actions: ActionType[]; model: string | null };
};
export type DecisionResult = {
  schema_version: string; policy_ref: ResolvedRef | null; outcome: "approved" | "review" | "rejected" | "routed" | "none";
  fired: { rule_id: string; name: string; expression: string; explanation: string; bindings: Record<string, unknown> }[];
  evaluated: { rule_id: string; result: boolean | "error"; error?: string | null }[];
  actions: { action: PolicyAction; rule_id: string | null; reason: string; executed: boolean; result: Record<string, unknown>; error: string | null }[];
  explanation: string; llm: Record<string, unknown> | null; dry_run: boolean; review_item_ids: string[]; usage: Usage;
};
/** The variables a decision expression reads (backend Facts). */
export type Facts = {
  document_id?: string | null; filename?: string; pages?: number; language?: string | null; label?: string | null; labels?: string[]; label_confidence?: number; scores?: Record<string, number>;
  fields?: Record<string, unknown>; field_confidence?: Record<string, number>; field_status?: Record<string, string>; missing?: string[]; confidence?: number; needs_review?: boolean;
  pii?: string[]; pii_count?: number; extra?: Record<string, unknown>;
};
/** POST /expressions/check: whether an expression parses, the error (a plain sentence with its column) and the root variables and functions it uses. */
export type ExpressionCheck = { ok: boolean; error: string | null; hint: string | null; position: { line: number; column: number } | null; variables: string[]; functions: string[] };
/** GET /expressions/catalog: everything the editor needs to complete and explain expressions and action parameters. */
export type ExpressionCatalog = {
  variables: { name: string; type: string; description: string }[];
  functions: { name: string; signature: string; description: string }[];
  constants: string[];
  operators: { symbol: string; description: string }[];
  actions: { type: ActionType; description: string; params: { name: string; type: string; required: boolean; description: string; choices?: string[] }[] }[];
  placeholders: string;
};

// ---------------------------------------------------------------- runs

type RunVersions = {
  parser: string | null; parser_version: string | null; ocr_engine: string | null; schema_ref: ResolvedRef | null; taxonomy_ref: ResolvedRef | null; policy_ref: ResolvedRef | null;
  model: string | null; models: string[]; prompt_template_version: string; local_classifier_version: number | null; settings_hash: string; options: Record<string, unknown>;
  app_schema_versions: Record<string, string>;
};
export type RunStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled" | "needs_review";
export type RunRecord = {
  id: string; project_id: string | null; document_id: string | null; batch_id: string | null; kind: "parse" | "extract" | "classify" | "decide" | "process"; status: RunStatus;
  progress: { step?: string; done?: number; total?: number; [k: string]: unknown }; parse_hash: string | null; versions: RunVersions;
  classification: ClassificationResult | null; extraction: ExtractionResult | null; decision: DecisionResult | null; review_item_ids: string[]; usage: Usage;
  cache: Record<string, boolean>; error: { code?: string; message?: string; retryable?: boolean; [k: string]: unknown } | null; cache_key: string | null; created_by: string;
  created_at: string; started_at: string | null; finished_at: string | null;
};

// ---------------------------------------------------------------- projects and configuration objects

export type ProjectSettings = {
  parse: Partial<ParseOptions>; extract: Partial<ExtractOptions>; classify: Partial<ClassifyOptions>; default_schema: ConfigRef | null; default_taxonomy: ConfigRef | null;
  default_policy: ConfigRef | null; label_schemas: Record<string, ConfigRef>; default_queue: string | null; results_table: string | null; write_results: boolean; max_file_mb: number | null;
  max_pages: number | null; retention_days: number | null; store_redacted_text: boolean; encrypt_at_rest: boolean | null; languages: string[];
};
export type ProjectRecord = {
  id: string; name: string; description: string; settings: ProjectSettings;
  counts: { documents?: number; schemas?: number; taxonomies?: number; policies?: number; queues?: number; runs?: number; open_reviews?: number; [k: string]: number | undefined };
  /** The catalog table the project writes its results to; null when results are not written. */
  results_table?: string | null;
  created_by: string; created_at: string; updated_at: string;
};
export type ConfigKind = "schema" | "taxonomy" | "policy";
export type ConfigVersion = { version: string; seq: number; changelog: string; content_hash: string; created_by: string; created_at: string; body: Record<string, unknown> | null; rolled_back_from: string | null };
export type ConfigRecord = {
  id: string; kind: ConfigKind; name: string; description: string; project_id: string | null; latest: ConfigVersion | null; version_count: number; created_by: string; created_at: string; updated_at: string;
};
export type ConfigChange = { op: "add" | "remove" | "change"; path: string; from?: unknown; to?: unknown; breaking?: boolean };
export type ConfigDiff = { kind: ConfigKind; from_version: string; to_version: string; breaking: boolean; suggested_bump: "major" | "minor" | "patch"; changes: ConfigChange[] };

// ---------------------------------------------------------------- review

export type QueueRecord = {
  id: string; project_id: string; name: string; description: string; sla_hours: number | null; default_priority: Priority; assignees: string[]; escalation_queue: string | null;
  counts: { open?: number; in_review?: number; overdue?: number; resolved?: number }; created_by: string; created_at: string;
};
export type Priority = "low" | "normal" | "high" | "urgent";
export type ReviewStatus = "open" | "in_review" | "accepted" | "corrected" | "rejected" | "escalated" | "closed";
type ReviewActionType = "accept" | "correct_value" | "correct_label" | "reject" | "escalate" | "assign" | "comment" | "reopen";
export type ReviewItem = {
  id: string; queue_id: string; project_id: string; document_id: string | null; run_id: string | null; status: ReviewStatus; priority: Priority | string; assignee: string | null;
  due_at: string | null; overdue: boolean; reason: string; proposed: { fields?: Record<string, unknown>; labels?: unknown[]; [k: string]: unknown }; resolved: Record<string, unknown> | null;
  version: number; created_at: string; updated_at: string; resolved_at: string | null; resolved_by: string | null;
  /** File name of the document and the run's overall confidence, joined by the API so lists need no extra requests. */
  document_name?: string | null; confidence?: number | null;
};
export type ReviewActionIn = {
  action: ReviewActionType; expected_version: number; field?: string | null; value?: unknown; labels?: string[] | null; assignee?: string | null; queue_id?: string | null;
  comment?: string; corrections?: Record<string, unknown> | null;
};
export type ReviewActionRecord = { id: string; item_id: string; actor: string; action: string; payload: Record<string, unknown>; created_at: string };
export type ReviewItemDetail = { item: ReviewItem; actions: ReviewActionRecord[]; document: DocumentRecord | null; run: RunRecord | null };

// ---------------------------------------------------------------- evaluation

export type EvalExample = { document_id: string; expected_fields: Record<string, unknown>; expected_labels: string[]; notes: string };
export type EvalThresholds = {
  min_field_f1: number | null; min_field_accuracy: number | null; min_label_accuracy: number | null; max_ece: number | null; min_citation_precision: number | null;
  max_p95_latency_ms: number | null; per_field_min_f1: Record<string, number>;
};
export type EvalSetRecord = {
  id: string; project_id: string; name: string; description: string; schema_ref: ConfigRef | null; taxonomy_ref: ConfigRef | null; thresholds: EvalThresholds; example_count: number;
  auto: boolean; created_by: string; created_at: string; updated_at: string;
};
export type EvalRunStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled";
/** Result of the gate of a run (`GET /eval/runs/{id}/gate`): one check per configured threshold, `value` null when the metric is missing. */
type EvalGateCheck = { name: string; metric?: string; operator?: ">=" | "<="; value: number | null; threshold: number; passed: boolean; label?: string };
export type EvalGate = { run_id?: string; passed: boolean; checks: EvalGateCheck[] };
export type EvalRunRecord = {
  id: string; set_id: string; project_id: string; name: string; status: EvalRunStatus; progress: Record<string, number>; config: Record<string, unknown>; versions: RunVersions;
  metrics: Record<string, unknown>; examples: Record<string, unknown>[]; gate: EvalGate | null;
  mlflow: { experiment_id: string; run_id: string; experiment_name: string } | null; error: { message?: string } | null; created_by: string; created_at: string; finished_at: string | null;
};

// ---------------------------------------------------------------- batches

export type BatchSource = {
  kind: "volume" | "table" | "paths" | "documents"; path?: string | null; recursive?: boolean; pattern?: string; table?: string | null; column?: string | null; where?: string | null;
  paths?: string[]; document_ids?: string[]; skip_processed?: boolean;
};
export type BatchStatus = "queued" | "running" | "paused" | "cancelling" | "cancelled" | "succeeded" | "failed" | "interrupted";
export type BatchRecord = {
  id: string; project_id: string; name: string; status: BatchStatus; source: BatchSource; options: Record<string, unknown>; concurrency: number; rate_per_minute: number | null; max_attempts: number;
  counts: { total?: number; pending?: number; running?: number; succeeded?: number; failed?: number; skipped?: number; cancelled?: number; review?: number }; usage: Usage; error: { message?: string } | null;
  created_by: string; created_at: string; started_at: string | null; finished_at: string | null;
};
export type BatchItem = {
  id: number; batch_id: string; ref: string; status: "pending" | "running" | "succeeded" | "failed" | "skipped" | "cancelled"; document_id: string | null; run_id: string | null; attempts: number;
  error: { code?: string; message?: string; retryable?: boolean } | null; started_at: string | null; finished_at: string | null;
};

// ---------------------------------------------------------------- training and statistics

export type ClassifierModel = {
  id: string; taxonomy_id: string; taxonomy_version: string | null; version: number; algorithm: string; labels: string[]; n_examples: number;
  metrics: { cv_accuracy?: number; cv_macro_f1?: number; cv_folds?: number; per_label?: Record<string, unknown>; confusion?: Record<string, unknown>; ece?: number; [k: string]: unknown };
  active: boolean; created_by: string; created_at: string;
};

// ---------------------------------------------------------------- GET /meta

export type EngineInfo = { id: string; label: string; version: string; available?: boolean };
export type DocMeta = {
  engines: Record<"parser" | "ocr" | "extractor" | "classifier" | "decision" | "model_adapter" | "action", EngineInfo[]>;
  formats: { kind: string; label: string; extensions: string[]; mime: string; mimes?: string[] }[];
  limits: { max_file_bytes: number; max_pages: number; inline_max_pages: number; parse_timeout_seconds: number; workers: number };
  /** `chat` lists the gateway aliases a document may be sent to; empty with `chat_error` when none is allowed or configured. */
  models: { chat: string[]; chat_error: string | null; embedding_available: boolean; allow_external: boolean };
  schema_versions: Record<string, string>;
  prompt_template_version: string;
};

// ---------------------------------------------------------------- GET /stats (see backend/app/docintel/stats.py)

type DailyStat = { day: string; runs: number; failed: number; pages: number; tokens: number; review: number };
export type ProjectStats = {
  totals?: { runs?: number; succeeded?: number; failed?: number; needs_review?: number; pages?: number; tokens_in?: number; tokens_out?: number; cost_usd?: number | null };
  labels?: Record<string, number>;
  fields?: Record<string, { fill_rate: number; mean_confidence: number | null; missing: number; ambiguous: number }>;
  confidence_histogram?: { buckets: number[] | string[]; counts: number[] };
  outcomes?: Partial<Record<"approved" | "review" | "rejected" | "routed" | "none", number>>;
  auto_approved_rate?: number | null;
  review_rate?: number | null;
  failures_by_code?: Record<string, number>;
  daily?: DailyStat[];
  latency_ms?: Record<string, { p50?: number; p95?: number }>;
  cache?: { parse_hit_rate?: number; result_hit_rate?: number; entries?: number; bytes?: number };
  quota?: { pages_today?: number; tokens_today?: number; pages_limit?: number | null; tokens_limit?: number | null };
  review?: { open?: number; overdue?: number; median_resolution_minutes?: number | null };
};
