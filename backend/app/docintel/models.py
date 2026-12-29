# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Typed contracts of Document Intelligence: options, user-authored configuration (schemas, taxonomies, policies), and every result record.

Everything that is stored carries a `schema_version` (see `SCHEMA_VERSIONS` and `app.docintel.migrations`). The canonical document model lives in
`app.docintel.document`. These pydantic models are the single description of the JSON that the REST API, the SQL functions, the agent tools and the
job task exchange; the UI types are derived from them.
"""
import re
import unicodedata
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator

from app.docintel.document import BBox

SCHEMA_VERSIONS: dict[str, str] = {
    "document": "docintel.document/v1",
    "extraction": "docintel.extraction/v1",
    "classification": "docintel.classification/v1",
    "decision": "docintel.decision/v1",
    "run": "docintel.run/v1",
    "schema": "docintel.schema/v1",  # the authored extraction schema
    "taxonomy": "docintel.taxonomy/v1",
    "policy": "docintel.policy/v1",
    "review": "docintel.review/v1",
    "eval": "docintel.eval/v1",
    "results_row": "docintel.results-row/v1",
}
PROMPT_TEMPLATE_VERSION = "docintel.prompts/2"  # bump whenever any prompt text, or the document text a model is shown, changes; recorded on every model-backed result

IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")
_BIDI_CONTROLS = "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"  # make a name read backwards or hide what follows it


def _clean_name(v: str) -> str:
    """A name as people type and read it: no blank names, no control characters or text-direction overrides, no space around it (the project name is typed to confirm
    a delete, and `docintel.<name>` becomes the results table)."""
    v = v.strip()
    if not v:
        raise ValueError("a name cannot be blank")
    if any(unicodedata.category(c) == "Cc" or c in _BIDI_CONTROLS for c in v):
        raise ValueError("a name cannot contain control characters")
    return v


ObjectName = Annotated[str, Field(min_length=1, max_length=80), AfterValidator(_clean_name)]


class Model(BaseModel):
    """Base for inputs: unknown keys are errors, so a misspelled option never silently does nothing."""
    model_config = ConfigDict(extra="forbid")


class Out(BaseModel):
    """Base for stored and returned records: tolerant of keys written by a newer or older version."""
    model_config = ConfigDict(extra="ignore")


# ====================================================================== common

class Usage(Out):
    """What a run cost. Summed across the steps of `process`."""
    pages: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    model_calls: int = 0
    cache_hits: int = 0  # parse or result cache hits among the steps
    parse_ms: int = 0
    llm_ms: int = 0
    total_ms: int = 0
    cost_usd: float | None = None  # only when the gateway reports a price

    def add(self, other: "Usage") -> "Usage":
        for k in ("pages", "tokens_in", "tokens_out", "model_calls", "cache_hits", "parse_ms", "llm_ms", "total_ms"):
            setattr(self, k, getattr(self, k) + getattr(other, k))
        if other.cost_usd is not None:
            self.cost_usd = (self.cost_usd or 0.0) + other.cost_usd
        return self


class ConfigRef(Model):
    """A pointer to a versioned configuration object (schema, taxonomy or policy). `version` None means the latest version at the time of the call;
    the resolved version is always recorded in the result."""
    id: str
    version: str | None = None


class ResolvedRef(Out):
    id: str
    name: str
    version: str
    content_hash: str  # sha256 of the version body, so a result proves which exact text was used


class Citation(Out):
    """Evidence for a value or label: where the text sits in the document."""
    page: int | None = None
    bbox: BBox | None = None
    quote: str = ""  # the source text, verbatim from the document when `grounded`
    block_id: str | None = None
    grounded: bool = False  # the quote was found in the parsed text
    match_score: float = 0.0  # 1.0 exact, lower fuzzy, 0 not found
    source: Literal["llm", "rule", "table", "review", "model"] = "llm"


class InjectionFinding(Out):
    """A line of the document that reads like an instruction to an AI model (`code` is stable). A heuristic flag, not a verdict: the real defence is that values must be grounded."""
    code: Literal["prompt_injection_suspected"] = "prompt_injection_suspected"
    page: int | None = None
    quote: str = ""  # the start of the line, as the document writes it


# ====================================================================== documents and parsing

class DocumentSource(Model):
    """Where a document comes from. Exactly the fields of its `kind` are used.

    upload: the file was already sent to `POST /documents` (use `document_id` instead of a source).
    volume: `path` is `catalog.schema.volume/relative/path`. url: `url` (fetched through netsafe). bytes: `content_base64` and `filename`.
    workspace: `workspace_id` of a workspace file. path: a server path, only when it lies inside a catalog volume."""
    kind: Literal["volume", "url", "bytes", "workspace", "path"]
    path: str | None = None
    url: str | None = None
    content_base64: str | None = None
    filename: str | None = None
    workspace_id: str | None = None
    catalog_engine: str | None = None


class ParseOptions(Model):
    """Options of a parse. They are part of the cache key, so changing one re-parses; `reparse` and `store_*` are not (they do not change the output)."""
    strategy: Literal["auto", "fast", "layout", "ocr"] = "auto"  # fast: text only (no tables), layout: Docling without OCR, ocr: OCR every page
    ocr_engine: str = "auto"  # an OcrEngine id from the registry; auto: docling-rapidocr, falls back to any available engine
    languages: list[str] = Field(default_factory=list)  # OCR language hints (ISO 639-1); empty: detect
    tables: bool = True
    images: bool = True  # render page images
    figure_descriptions: bool = False  # ask a model to describe figures (off: sends nothing to a model)
    max_pages: int | None = Field(None, ge=1)  # parse only the first n pages
    page_range: list[int] | None = None  # explicit 1-based pages (overrides max_pages)
    password: str | None = Field(None, repr=False)  # never stored and never part of the cache key
    reparse: bool = False  # ignore the cache and parse again (does not change the key)
    redact_pii: bool = False  # redact PII from the stored text and markdown (part of the key: the output differs)
    reorder: bool = True  # recompute reading order with column-aware XY-cut

    def key_dict(self) -> dict[str, Any]:
        d = self.model_dump(exclude={"password", "reparse", "images"})
        d["languages"] = sorted(d["languages"])
        return d


class DocumentLatest(Out):
    """The newest `process` run of a document, in the fields a document list shows."""
    run_id: str
    status: str
    label: str | None = None  # top label, full path
    label_confidence: float | None = None
    confidence: float | None = None  # ExtractionResult.overall_confidence
    outcome: str | None = None  # DecisionResult.outcome
    queue_id: str | None = None
    review_item_id: str | None = None
    needs_review: bool = False
    finished_at: str | None = None


class DocumentRecord(Out):
    id: str
    project_id: str | None = None
    filename: str
    mime: str = ""
    size: int = 0
    sha256: str = ""
    pages: int | None = None
    language: str | None = None
    status: Literal["stored", "parsing", "parsed", "failed", "purged"] = "stored"
    error: dict[str, Any] | None = None
    source: dict[str, Any] = {}  # {"kind", "ref"} without secrets
    parse_hash: str | None = None  # cache key of the latest parse
    encrypted: bool = False
    metadata: dict[str, Any] = {}
    labels: list[str] = []
    retention_until: str | None = None
    created_by: str = ""
    created_at: str = ""
    latest: DocumentLatest | None = None
    schema_version: str = "docintel.document-record/v1"


class ParseSummary(Out):
    """A parse without the heavy parts."""
    parse_hash: str
    document_id: str | None = None
    cached: bool = False
    page_count: int = 0
    language: str | None = None
    strategy: str | None = None
    parser: str = ""
    parser_version: str = ""
    ocr_engine: str | None = None
    stats: dict[str, Any] = {}
    warnings: list[str] = []
    timings_ms: dict[str, int] = {}
    created_at: str = ""


# ====================================================================== extraction schema (authored, versioned)

FieldType = Literal["string", "number", "integer", "boolean", "date", "enum", "array", "object", "currency"]


class RuleSpec(Model):
    """A deterministic extractor for one field; usable with no model. The first rule that yields a value wins unless `all` is asked for.

    regex:        `pattern` (Python syntax), `group` (name or number, default: group 1 if present else 0), `flags` ("i", "m", "s"), `occurrence` (1-based, default 1; "last")
    anchor:       find the line containing any of `labels` (case-insensitive) and take what follows: `take` is "rest_of_line" (default), "next_line", "number", "date", "amount", "token"
    key_value:    like anchor with `take: rest_of_line` but only for "Label: value" lines and the table rows whose first column is a label
    table_cell:   `row_label` (text of the row header, matched case-insensitively) and `column` (header text); returns that cell
    table_column: for array fields: pick the table whose headers best match `columns` values; every body row becomes one array element
                  (`columns` maps element field name -> header text or list of header aliases); `min_match` is the fraction of columns that must match (default 0.6)
    """
    kind: Literal["regex", "anchor", "key_value", "table_cell", "table_column"]
    pattern: str | None = None
    group: str | int | None = None
    flags: str = ""
    occurrence: int | Literal["last"] = 1
    labels: list[str] = Field(default_factory=list)
    take: Literal["rest_of_line", "next_line", "number", "date", "amount", "token"] = "rest_of_line"
    row_label: str | None = None
    column: str | None = None
    columns: dict[str, str | list[str]] = Field(default_factory=dict)
    min_match: float = Field(0.6, ge=0, le=1)
    page: int | None = None  # restrict to one page
    confidence: float = Field(0.9, ge=0, le=1)  # prior confidence of this rule when it matches (feeds calibration)


class FieldSpec(Model):
    name: str
    type: FieldType = "string"
    description: str = ""
    required: bool = False
    examples: list[Any] = Field(default_factory=list)
    aliases: list[str] = Field(default_factory=list)  # other names the document may use for it (labels, synonyms in other languages)
    instructions: str = ""  # extra guidance for the model, appended to the field's description
    enum: list[str] | None = None  # allowed values (type enum, or a restriction on a string)
    pattern: str | None = None  # a regular expression the value must match
    min_length: int | None = None
    max_length: int | None = None
    minimum: float | None = None
    maximum: float | None = None
    date_order: Literal["DMY", "MDY", "YMD", "auto"] = "auto"  # how to read ambiguous dates such as 04/05/2026
    currency: str | None = None  # default ISO 4217 code when the document shows only a symbol or nothing
    item_type: FieldType | None = None  # array of scalars
    fields: list["FieldSpec"] = Field(default_factory=list)  # object properties, or the columns of an array of objects
    rules: list[RuleSpec] = Field(default_factory=list)
    engine: Literal["auto", "rules", "llm", "hybrid"] = "auto"  # per-field override of the run's engine

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not IDENT.match(v):
            raise ValueError("field names use letters, digits and underscores and start with a letter")
        return v


class ExtractionSchema(Model):
    """The authored schema (stored as a versioned `schema` configuration). `to_json_schema()` in `extract.schema` renders it as JSON Schema."""
    name: str
    description: str = ""
    instructions: str = ""  # prompt text for the whole document ("amounts are in the invoice currency")
    fields: list[FieldSpec]
    strict: bool = True  # keep only declared fields

    @field_validator("fields")
    @classmethod
    def _unique(cls, v: list[FieldSpec]) -> list[FieldSpec]:
        names = [f.name for f in v]
        if len(set(names)) != len(names):
            raise ValueError("field names must be unique")
        if not v:
            raise ValueError("a schema needs at least one field")
        return v


class ExtractOptions(Model):
    engine: Literal["auto", "rules", "llm", "hybrid"] = "auto"  # auto: hybrid when a model is available, else rules
    model: str | None = None  # gateway alias; None or "auto": the `docintel` route
    second_pass: Literal["off", "auto", "always"] = "auto"
    second_pass_threshold: float = Field(0.7, ge=0, le=1)
    ground: bool = True  # verify every quote against the parsed text
    ground_min_score: float = Field(0.85, ge=0, le=1)
    window_pages: int | None = Field(None, ge=1)  # pages per model call; None: fit the model's budget
    max_chunk_chars: int = Field(24000, ge=2000)
    max_output_tokens: int = Field(4096, ge=256)
    temperature: float = Field(0.0, ge=0, le=1)
    redact_before_model: bool = False  # replace PII in the text sent to a model with placeholders
    review_below: float | None = Field(None, ge=0, le=1)  # flag the result for review when any required field is below this (policy usually decides instead)


class FieldCandidate(Out):
    value: Any = None
    quote: str | None = None
    page: int | None = None
    confidence: float | None = None
    source: Literal["rule", "llm"] = "llm"
    rule_id: str | None = None


class ItemResult(Out):
    """One element of an array field."""
    values: dict[str, Any] = {}  # normalized values keyed by column name
    raw: dict[str, Any] = {}
    confidence: float = 0.0
    citations: list[Citation] = []
    source: str = "llm"


class FieldResult(Out):
    name: str
    type: str = "string"
    status: Literal["found", "missing", "ambiguous"] = "missing"
    value: Any = None  # as the document states it (a string for scalars, a list for arrays)
    normalized_value: Any = None  # typed: number, ISO date (YYYY-MM-DD), bool, {"amount","currency"} for currency
    confidence: float = 0.0  # calibrated 0..1; see docs/docintel.md "Confidence"
    confidence_components: dict[str, float | None] = {}  # model, grounding, validator, agreement
    citations: list[Citation] = []
    candidates: list[dict[str, Any]] = []  # alternatives when ambiguous: {"value", "confidence", "quote"}
    validation_errors: list[str] = []
    provenance: dict[str, Any] = {}  # {"engine": "rules|llm|hybrid", "rule": id, "model": alias, "passes": n, "agreement": "..."}
    items: list[ItemResult] | None = None  # arrays of objects


class ExtractionResult(Out):
    schema_version: str = SCHEMA_VERSIONS["extraction"]
    schema_ref: ResolvedRef | None = None
    document_id: str | None = None
    parse_hash: str = ""
    fields: dict[str, FieldResult] = {}
    values: dict[str, Any] = {}  # normalized values by field name (arrays as lists of dicts): the easy-to-consume projection
    missing_required: list[str] = []
    overall_confidence: float = 0.0  # minimum confidence over the required fields that were found, else the mean over found fields
    needs_review: bool = False
    engine: str = ""  # rules | llm | hybrid
    model: str | None = None
    warnings: list[str] = []
    injections: list[InjectionFinding] = []  # lines that read like instructions to a model (a heuristic flag; also in `warnings`)
    usage: Usage = Usage()


class CalibrationFit(Out):
    """What fitting one field's calibrator measured, on the reviewed values it was fitted on."""
    n: int  # reviewed values with a confidence
    base_rate: float  # share of them that were right
    ece_before: float  # expected calibration error of the raw confidence
    ece_after: float  # ... and of the calibrated confidence
    steps: int  # points of the step function


class FieldCalibrator(CalibrationFit):
    """A fitted per-field calibrator: the raw confidence `x[i]` maps to the observed share right `y[i]` (interpolated between points)."""
    method: Literal["isotonic"] = "isotonic"
    x: list[float]
    y: list[float]


class CalibrationState(Out):
    """`GET /schemas/{id}/calibration`: the fitted calibrators of a schema and how many reviewed values each field has."""
    schema_id: str
    schema_name: str
    calibrators: dict[str, FieldCalibrator] = {}  # fields that have one
    feedback_counts: dict[str, int] = {}  # field -> reviewed values collected


class CalibrationRun(Out):
    """`POST /schemas/{id}/calibrate`: what the fit did. A field with too little or one-sided feedback is in `skipped` with the reason."""
    schema_id: str
    fitted: dict[str, CalibrationFit] = {}
    skipped: dict[str, str] = {}


# ====================================================================== classification taxonomy (authored, versioned)

class LabelSpec(Model):
    name: str  # unique among siblings; the full label is the path joined with "/"
    description: str = ""
    examples: list[str] = Field(default_factory=list)  # short example texts (few-shot and embedding centroids)
    aliases: list[str] = Field(default_factory=list)
    children: list["LabelSpec"] = Field(default_factory=list)  # hierarchical taxonomies


UNKNOWN_LABEL = "unknown"  # the default name of the reserved label of documents that fit no label of a taxonomy; no label of that taxonomy may carry the same name


class UnknownPolicy(Model):
    """What happens when no label is confident enough."""
    mode: Literal["label", "review", "drop"] = "label"  # label: use `label`, a name reserved for this taxonomy; review: flag for review and keep the best guess; drop: return no label
    label: str = UNKNOWN_LABEL
    min_confidence: float = Field(0.5, ge=0, le=1)


class EnginePolicy(Model):
    """How the engine is chosen per taxonomy. `auto`: the LLM until `min_labeled` reviewed examples exist, then the local model; the LLM answers when the local model's
    confidence is below `local_threshold`. `ensemble` averages every available engine's probabilities with `weights`."""
    mode: Literal["auto", "llm", "embedding", "local", "ensemble"] = "auto"
    min_labeled: int = Field(30, ge=2)
    local_threshold: float = Field(0.7, ge=0, le=1)
    llm_fallback: bool = True
    weights: dict[str, float] = Field(default_factory=lambda: {"llm": 0.5, "embedding": 0.2, "local": 0.3})
    min_cv_accuracy: float = Field(0.6, ge=0, le=1)  # a trained model below this cross-validated accuracy is not used


class Taxonomy(Model):
    name: str
    description: str = ""
    labels: list[LabelSpec]
    multi_label: bool = False
    scope: Literal["document", "page", "field"] = "document"
    unknown: UnknownPolicy = Field(default_factory=UnknownPolicy)
    engine: EnginePolicy = Field(default_factory=EnginePolicy)
    instructions: str = ""
    few_shot: int = Field(3, ge=0, le=10)  # examples per label placed in the prompt


class ClassifyOptions(Model):
    engine: Literal["auto", "llm", "embedding", "local", "ensemble"] | None = None  # None: the taxonomy's policy
    model: str | None = None
    scope: Literal["document", "page", "field"] | None = None
    fields: list[str] | None = None  # scope "field": which extracted fields to classify
    rationale: bool = False
    citations: bool = True
    top_k: int = Field(3, ge=1, le=20)
    max_chars: int = Field(12000, ge=500)  # text given to the engines (first pages first)
    redact_before_model: bool = False


class LabelScore(Out):
    label: str  # full path "finance/invoice"
    path: list[str] = []
    confidence: float = 0.0
    level_confidences: list[float] = []  # hierarchical: confidence at each level of the path


class ClassificationResult(Out):
    schema_version: str = SCHEMA_VERSIONS["classification"]
    taxonomy_ref: ResolvedRef | None = None
    document_id: str | None = None
    parse_hash: str = ""
    scope: str = "document"
    labels: list[LabelScore] = []  # the chosen label(s), best first
    scores: dict[str, float] = {}  # every leaf label with its probability
    unknown: bool = False
    needs_review: bool = False
    engine: str = ""  # the engine that decided: llm | embedding | local | ensemble
    engine_details: dict[str, Any] = {}  # {"selected_by": "policy", "candidates": {"llm": {...}, "local": {...}}, "local_model_version": 3}
    rationale: str | None = None
    citations: list[Citation] = []
    pages: list["ClassificationResult"] | None = None  # scope "page"
    fields: dict[str, "ClassificationResult"] | None = None  # scope "field"
    model: str | None = None
    warnings: list[str] = []
    injections: list[InjectionFinding] = []  # lines that read like instructions to a model (a heuristic flag; also in `warnings`)
    usage: Usage = Usage()


# ====================================================================== decision policy (authored, versioned)

ActionType = Literal["route", "auto_approve", "flag_review", "reject", "trigger_job", "webhook", "write_table", "notify", "tag"]


class Action(Model):
    """One thing a decision does. `params` by type:

    route:        {"to": "queue"|"team"|"user"|"agent", "target": "<queue id | group name | username | agent name>", "priority": "normal", "reason": "..."}
    auto_approve: {}
    flag_review:  {"queue": "<queue id>", "priority": "low|normal|high|urgent", "sla_hours": 24, "reason": "..."}
    reject:       {"reason": "..."}
    trigger_job:  {"job_id": 12, "parameters": {"document_id": "{{document_id}}"}}
    webhook:      {"event": "docintel.decision"} (delivered to matching outbound webhook subscriptions with the decision payload)
    write_table:  {"catalog": "...", "schema": "...", "table": "...", "columns": {"column": "<expression>"}} (appends one row through the governed engine)
    notify:       {"title": "...", "body": "...", "users": ["name"], "kind": "info|warning|failure|success"}
    tag:          {"tags": ["needs-signature"]}
    String params may reference {{name}} placeholders from the facts (see the expression variables)."""
    type: ActionType
    params: dict[str, Any] = Field(default_factory=dict)


class Rule(Model):
    id: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    name: str = ""
    description: str = ""
    when: str  # expression, see app.docintel.decide.expr
    then: list[Action]
    stop: bool = False  # stop evaluating later rules when this one fires
    enabled: bool = True


class LlmDecision(Model):
    enabled: bool = False
    when_confidence_below: float = Field(0.6, ge=0, le=1)  # consult the model only when the rules left the outcome undecided or confidence is below this
    instructions: str = ""
    allowed_actions: list[ActionType] = Field(default_factory=lambda: ["flag_review", "route", "auto_approve", "reject"])
    model: str | None = None


class Policy(Model):
    name: str
    description: str = ""
    rules: list[Rule] = Field(default_factory=list)
    default: list[Action] = Field(default_factory=lambda: [Action(type="flag_review", params={"reason": "No rule matched"})])  # when no rule fires
    llm: LlmDecision = Field(default_factory=LlmDecision)
    first_match: bool = False  # true: stop at the first rule that fires (same as stop on every rule)


class PlannedAction(Out):
    action: Action
    rule_id: str | None = None  # None: the default or the LLM
    reason: str = ""
    executed: bool = False
    result: dict[str, Any] = {}
    error: str | None = None


class FiredRule(Out):
    rule_id: str
    name: str = ""
    expression: str = ""
    explanation: str = ""  # human sentence: "label is 'invoice' (0.93) and total 1344.7 > 1000"
    bindings: dict[str, Any] = {}  # the values of the variables the expression read


class DecisionResult(Out):
    schema_version: str = SCHEMA_VERSIONS["decision"]
    policy_ref: ResolvedRef | None = None
    outcome: Literal["approved", "review", "rejected", "routed", "none"] = "none"
    fired: list[FiredRule] = []
    evaluated: list[dict[str, Any]] = []  # every rule with {"rule_id", "result": true|false|error, "error"}
    actions: list[PlannedAction] = []
    explanation: str = ""
    llm: dict[str, Any] | None = None  # {"used": true, "model", "rationale", "action"} always present when the model was consulted
    dry_run: bool = False
    review_item_ids: list[str] = []
    usage: Usage = Usage()


# ====================================================================== process (parse -> classify -> extract -> decide)

class ProcessOptions(Model):
    parse: ParseOptions = Field(default_factory=ParseOptions)
    classify: ClassifyOptions | None = None  # None: classify when the project has a default taxonomy
    extract: ExtractOptions | None = None
    skip: list[Literal["classify", "extract", "decide"]] = Field(default_factory=list)
    schema_ref: ConfigRef | None = None  # overrides the project's schema (and its label routing)
    taxonomy_ref: ConfigRef | None = None
    policy_ref: ConfigRef | None = None
    dry_run: bool = False  # decide without executing actions or creating review items
    reuse: bool = True  # return an earlier identical run (same document, versions and options) instead of running again
    wait: bool | None = None  # None: synchronous for small documents, else a queued run to poll; True/False force one
    persist: bool = True  # write the results-table row
    store_run: bool = True


class RunVersions(Out):
    """The exact versions behind a result: enough to reproduce it."""
    parser: str | None = None
    parser_version: str | None = None
    ocr_engine: str | None = None
    schema_ref: ResolvedRef | None = None
    taxonomy_ref: ResolvedRef | None = None
    policy_ref: ResolvedRef | None = None
    model: str | None = None
    models: list[str] = []
    prompt_template_version: str = PROMPT_TEMPLATE_VERSION
    local_classifier_version: int | None = None
    settings_hash: str = ""  # sha256 of the canonical options used
    options: dict[str, Any] = {}
    app_schema_versions: dict[str, str] = Field(default_factory=lambda: dict(SCHEMA_VERSIONS))


class RunRecord(Out):
    id: str
    project_id: str | None = None
    document_id: str | None = None
    batch_id: str | None = None
    kind: Literal["parse", "extract", "classify", "decide", "process"]
    status: Literal["queued", "running", "succeeded", "failed", "cancelled", "needs_review"] = "queued"
    progress: dict[str, Any] = {}  # {"step": "extract", "done": 2, "total": 4}
    parse_hash: str | None = None
    versions: RunVersions = RunVersions()
    classification: ClassificationResult | None = None
    extraction: ExtractionResult | None = None
    decision: DecisionResult | None = None
    review_item_ids: list[str] = []
    usage: Usage = Usage()
    cache: dict[str, bool] = {}  # {"parse": true, "result": false}
    error: dict[str, Any] | None = None
    cache_key: str | None = None
    created_by: str = ""
    created_at: str = ""
    started_at: str | None = None
    finished_at: str | None = None
    schema_version: str = SCHEMA_VERSIONS["run"]


# ====================================================================== projects and configuration objects

class ProjectSettings(Model):
    parse: ParseOptions = Field(default_factory=ParseOptions)
    extract: ExtractOptions = Field(default_factory=ExtractOptions)
    classify: ClassifyOptions = Field(default_factory=ClassifyOptions)
    default_schema: ConfigRef | None = None
    default_taxonomy: ConfigRef | None = None
    default_policy: ConfigRef | None = None
    label_schemas: dict[str, ConfigRef] = Field(default_factory=dict)  # classification label -> schema used for documents of that label
    default_queue: str | None = None
    results_table: str | None = None  # catalog.schema.table (default: <default catalog>.docintel.<project name>)
    write_results: bool = True
    max_file_mb: int | None = Field(None, ge=1)  # override the workspace limit downwards or upwards within the hard ceiling
    max_pages: int | None = Field(None, ge=1)
    retention_days: int | None = Field(None, ge=0, le=36500)  # 0 or None: keep until deleted; at most 100 years, like the workspace setting
    store_redacted_text: bool = False  # parsed text and markdown are stored with PII redacted
    encrypt_at_rest: bool | None = None  # None: the workspace setting
    languages: list[str] = Field(default_factory=list)


class ProjectIn(Model):
    name: ObjectName
    description: str = Field("", max_length=1000)
    settings: ProjectSettings = Field(default_factory=ProjectSettings)


class ProjectRecord(Out):
    id: str
    name: str
    description: str = ""
    settings: ProjectSettings = ProjectSettings()
    counts: dict[str, int] = {}  # documents, schemas, taxonomies, policies, queues, runs, open_reviews
    results_table: str | None = None  # the effective results table (catalog.schema.table); null when results are not written
    created_by: str = ""
    created_at: str = ""
    updated_at: str = ""
    schema_version: str = "docintel.project/v1"


ConfigKind = Literal["schema", "taxonomy", "policy"]


class ConfigIn(Model):
    """Creates a configuration object with its first version (1.0.0)."""
    name: ObjectName
    description: str = Field("", max_length=1000)
    project_id: str | None = None
    body: dict[str, Any]  # an ExtractionSchema, Taxonomy or Policy, validated on write
    changelog: str = "Initial version"


class VersionIn(Model):
    """Adds an immutable version. `bump` chooses the next semver: major, minor or patch; `version` sets it explicitly (must be greater than the latest)."""
    body: dict[str, Any]
    changelog: str = Field("", max_length=2000)
    bump: Literal["major", "minor", "patch", "auto"] = "auto"  # auto: major for removed or retyped fields/labels/rules, minor for additions, patch otherwise
    version: str | None = None

    @field_validator("version")
    @classmethod
    def _v(cls, v: str | None) -> str | None:
        if v is not None and not SEMVER.match(v):
            raise ValueError("version must be semver, for example 1.2.0")
        return v


class ConfigVersion(Out):
    version: str
    seq: int
    changelog: str = ""
    content_hash: str = ""
    created_by: str = ""
    created_at: str = ""
    body: dict[str, Any] | None = None  # omitted in listings
    rolled_back_from: str | None = None
    schema_version: str = "docintel.config/v1"


class ConfigRecord(Out):
    id: str
    kind: ConfigKind
    name: str
    description: str = ""
    project_id: str | None = None
    latest: ConfigVersion | None = None
    version_count: int = 0
    created_by: str = ""
    created_at: str = ""
    updated_at: str = ""


class ConfigDiff(Out):
    kind: ConfigKind
    from_version: str
    to_version: str
    breaking: bool = False
    suggested_bump: Literal["major", "minor", "patch"] = "patch"
    changes: list[dict[str, Any]] = []  # [{"op": "add|remove|change", "path": "fields.total.type", "from": ..., "to": ..., "breaking": bool}]


# ====================================================================== human review

class QueueIn(Model):
    name: ObjectName
    description: str = Field("", max_length=500)
    project_id: str
    sla_hours: int | None = Field(None, ge=1, le=24 * 90)
    default_priority: Literal["low", "normal", "high", "urgent"] = "normal"
    assignees: list[str] = Field(default_factory=list)  # usernames that new items rotate across (round robin); empty: unassigned
    escalation_queue: str | None = None


class QueueRecord(Out):
    id: str
    project_id: str
    name: str
    description: str = ""
    sla_hours: int | None = None
    default_priority: str = "normal"
    assignees: list[str] = []
    escalation_queue: str | None = None
    counts: dict[str, int] = {}  # open, in_review, overdue, resolved
    created_by: str = ""
    created_at: str = ""


ReviewStatus = Literal["open", "in_review", "accepted", "corrected", "rejected", "escalated", "closed"]
ReviewActionType = Literal["accept", "correct_value", "correct_label", "reject", "escalate", "assign", "comment", "reopen"]


class ReviewItem(Out):
    id: str
    queue_id: str
    project_id: str
    document_id: str | None = None
    document_name: str | None = None  # the document's file name
    confidence: float | None = None  # the run's overall confidence (extraction, else the top label)
    run_id: str | None = None
    status: ReviewStatus = "open"
    priority: str = "normal"
    assignee: str | None = None
    due_at: str | None = None
    overdue: bool = False
    reason: str = ""
    proposed: dict[str, Any] = {}  # {"fields": {...values+confidence}, "labels": [...]} as the run produced it
    resolved: dict[str, Any] | None = None  # the final values and labels after the review
    version: int = 1  # optimistic concurrency token: send it back as `expected_version`
    created_at: str = ""
    updated_at: str = ""
    resolved_at: str | None = None
    resolved_by: str | None = None
    schema_version: str = SCHEMA_VERSIONS["review"]


class ReviewActionIn(Model):
    action: ReviewActionType
    expected_version: int = Field(ge=1)
    field: str | None = None  # correct_value: which field
    value: Any = None  # correct_value: the corrected value
    labels: list[str] | None = None  # correct_label: the right label(s) (full paths)
    assignee: str | None = None  # assign / escalate target
    queue_id: str | None = None  # escalate: another queue
    comment: str = Field("", max_length=2000)
    corrections: dict[str, Any] | None = None  # correct_value for several fields at once: {"field": value}


class ReviewActionRecord(Out):
    id: str
    item_id: str
    actor: str
    action: str
    payload: dict[str, Any] = {}
    created_at: str = ""


# ====================================================================== evaluation

class EvalExample(Model):
    document_id: str
    expected_fields: dict[str, Any] = Field(default_factory=dict)  # field name -> expected value (normalized form, compared exactly and normalized)
    expected_labels: list[str] = Field(default_factory=list)
    notes: str = ""


class EvalThresholds(Model):
    """Gate: a run fails when any configured threshold is not met. None means not checked."""
    min_field_f1: float | None = Field(None, ge=0, le=1)  # micro F1 over all fields
    min_field_accuracy: float | None = Field(None, ge=0, le=1)
    min_label_accuracy: float | None = Field(None, ge=0, le=1)
    max_ece: float | None = Field(None, ge=0, le=1)
    min_citation_precision: float | None = Field(None, ge=0, le=1)
    max_p95_latency_ms: int | None = Field(None, ge=1)
    per_field_min_f1: dict[str, float] = Field(default_factory=dict)


class EvalSetIn(Model):
    name: ObjectName
    project_id: str
    description: str = ""
    schema_ref: ConfigRef | None = None
    taxonomy_ref: ConfigRef | None = None
    examples: list[EvalExample] = Field(default_factory=list)
    thresholds: EvalThresholds = Field(default_factory=EvalThresholds)


class EvalSetRecord(Out):
    id: str
    project_id: str
    name: str
    description: str = ""
    schema_ref: ConfigRef | None = None
    taxonomy_ref: ConfigRef | None = None
    thresholds: EvalThresholds = EvalThresholds()
    example_count: int = 0
    auto: bool = False  # fed by review corrections
    created_by: str = ""
    created_at: str = ""
    updated_at: str = ""
    schema_version: str = SCHEMA_VERSIONS["eval"]


class EvalRunIn(Model):
    """What to evaluate. Every field overrides the set's own reference for this run, so one set compares engines, models and versions."""
    name: str = ""
    schema_ref: ConfigRef | None = None
    taxonomy_ref: ConfigRef | None = None
    extract: ExtractOptions | None = None
    classify: ClassifyOptions | None = None
    parse: ParseOptions | None = None
    log_to_mlflow: bool = True
    sample: int | None = Field(None, ge=1)  # evaluate only the first n examples


class EvalRunRecord(Out):
    id: str
    set_id: str
    project_id: str
    name: str = ""
    status: Literal["queued", "running", "succeeded", "failed", "cancelled"] = "queued"
    progress: dict[str, int] = {}
    config: dict[str, Any] = {}
    versions: RunVersions = RunVersions()
    metrics: dict[str, Any] = {}  # see docs/docintel.md "Evaluation metrics"
    examples: list[dict[str, Any]] = []
    gate: dict[str, Any] | None = None  # {"passed": bool, "checks": [{"name","value","threshold","passed"}]}
    mlflow: dict[str, str] | None = None  # {"experiment_id", "run_id", "experiment_name"}
    error: dict[str, Any] | None = None
    created_by: str = ""
    created_at: str = ""
    finished_at: str | None = None
    schema_version: str = SCHEMA_VERSIONS["eval"]


# ====================================================================== batches

class BatchSource(Model):
    """volume: every matching file under a volume folder. table: rows of a table whose `column` holds a volume path or URL. paths: an explicit list."""
    kind: Literal["volume", "table", "paths", "documents"]
    path: str | None = None  # catalog.schema.volume/folder
    recursive: bool = True
    pattern: str = "*"  # glob on the file name
    table: str | None = None
    column: str | None = None
    where: str | None = None
    paths: list[str] = Field(default_factory=list)
    document_ids: list[str] = Field(default_factory=list)
    skip_processed: bool = True  # skip files whose sha256 already has a result for the same versions


class BatchIn(Model):
    project_id: str
    name: str = ""
    source: BatchSource
    options: ProcessOptions = Field(default_factory=ProcessOptions)
    concurrency: int = Field(2, ge=1, le=16)
    rate_per_minute: int | None = Field(None, ge=1)  # throughput ceiling
    max_attempts: int = Field(3, ge=1, le=8)  # per item, with the platform retry policy (app/retry.py)
    max_items: int | None = Field(None, ge=1)
    stop_on_error_rate: float | None = Field(None, ge=0, le=1)  # pause when the failure share (after 20 items) exceeds this
    auto_resume: bool = True  # continue after an API restart


class BatchRecord(Out):
    id: str
    project_id: str
    name: str = ""
    status: Literal["queued", "running", "paused", "cancelling", "cancelled", "succeeded", "failed", "interrupted"] = "queued"
    source: dict[str, Any] = {}
    options: dict[str, Any] = {}
    concurrency: int = 2
    rate_per_minute: int | None = None
    max_attempts: int = 3
    counts: dict[str, int] = {}  # total, pending, running, succeeded, failed, skipped, review
    usage: Usage = Usage()
    error: dict[str, Any] | None = None
    created_by: str = ""
    created_at: str = ""
    started_at: str | None = None
    finished_at: str | None = None
    schema_version: str = "docintel.batch/v1"


class BatchItem(Out):
    id: int
    batch_id: str
    ref: str  # the volume path, URL, table row key or document id
    status: Literal["pending", "running", "succeeded", "failed", "skipped", "cancelled"] = "pending"
    document_id: str | None = None
    run_id: str | None = None
    attempts: int = 0
    error: dict[str, Any] | None = None
    started_at: str | None = None
    finished_at: str | None = None


# ====================================================================== stats and training

class ClassifierModelRecord(Out):
    id: str
    taxonomy_id: str
    taxonomy_version: str | None = None
    version: int
    algorithm: str = ""
    labels: list[str] = []
    n_examples: int = 0
    metrics: dict[str, Any] = {}  # {"cv_accuracy", "cv_macro_f1", "cv_folds", "per_label": {...}, "confusion": {...}, "ece"}
    active: bool = False
    created_by: str = ""
    created_at: str = ""
    schema_version: str = "docintel.classifier/v1"


class PiiFinding(Out):
    entity: str
    count: int = 0
    max_score: float = 0.0


class PiiReport(Out):
    entities: list[PiiFinding] = []
    total: int = 0
    pages: dict[int, int] = {}  # page -> findings
    redacted: bool = False
    engine: str = "presidio"


class Facts(Out):
    """The variables a decision expression can read (see app.docintel.decide.expr for the full list and functions)."""
    document_id: str | None = None
    filename: str = ""
    pages: int = 0
    language: str | None = None
    label: str | None = None
    labels: list[str] = []
    label_confidence: float = 0.0
    scores: dict[str, float] = {}
    fields: dict[str, Any] = {}
    field_confidence: dict[str, float] = {}
    field_status: dict[str, str] = {}
    missing: list[str] = []
    confidence: float = 0.0
    needs_review: bool = False
    pii: list[str] = []
    pii_count: int = 0
    extra: dict[str, Any] = {}
