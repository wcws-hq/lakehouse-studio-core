# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The provider-agnostic interfaces of Document Intelligence.

Nothing in the engine names a vendor: parsing, OCR, extraction, classification, decisions and model calls are reached through these protocols and found
through `app.docintel.registry`. A new engine is a class that satisfies one protocol plus one `registry.register(...)` call (see docs/docintel.md,
"Extending Document Intelligence"). Protocols are structural (no base class to inherit).
"""
import asyncio
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from app.docintel.document import Document
from app.docintel.models import (Action, ClassifyOptions, DecisionResult, ExtractionSchema, ExtractOptions, FieldCandidate, Facts, ParseOptions, Policy, ProjectSettings, Taxonomy, Usage)

DocKind = Literal["pdf", "docx", "pptx", "xlsx", "html", "markdown", "text", "csv", "image", "eml", "unknown"]


@dataclass(frozen=True)
class DetectedType:
    kind: DocKind
    mime: str
    ext: str  # without dot, from the content when it can be told, else from the file name
    by: Literal["content", "extension", "none"] = "content"
    encrypted: bool = False  # PDFs only: needs a password


@dataclass
class ParseInput:
    path: Path  # the original file on disk (decrypted if it is stored encrypted); read-only
    filename: str
    sha256: str
    size: int
    detected: DetectedType


class Cancelled(Exception):
    """The run was cancelled; engines raise it (through `RunContext.check`) and the orchestrator maps it to status `cancelled`."""


@dataclass
class RunContext:
    """Everything an engine may use, handed down by the orchestrator. Engines never read globals for these."""

    principal: dict[str, Any]
    project_id: str | None = None
    project_settings: ProjectSettings | None = None
    run_id: str | None = None
    usage: Usage = field(default_factory=Usage)
    models: "ModelAdapter | None" = None
    cancel: threading.Event = field(default_factory=threading.Event)
    purpose: str = "docintel"  # gateway purpose used for model calls
    warnings: list[str] = field(default_factory=list)
    artifacts_dir: Path | None = None  # parsers: where page images and crops go (created by the orchestrator)

    def check(self) -> None:
        if self.cancel.is_set():
            raise Cancelled()

    def warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)


# ---------------------------------------------------------------- parsing


@runtime_checkable
class Parser(Protocol):
    """Turns a file into the canonical `Document`. The orchestrator picks the parser with the highest `accepts` score."""

    id: str
    label: str
    version: str  # part of the parse cache key: bump it when output changes

    def accepts(self, detected: DetectedType, options: ParseOptions) -> int:
        """0: cannot parse this. Higher wins (built-ins use 10 for a generic converter and 50 for a specialised one)."""
        ...

    async def parse(self, src: ParseInput, options: ParseOptions, ctx: RunContext) -> Document:
        """Must honour `ctx.cancel` and the limits it is given, raise `DocIntelError` for rejected input (`encrypted_pdf`, `corrupt_file`, ...),
        and write page images into `ctx.artifacts_dir` (`p<N>.png` full, `t<N>.jpg` thumbnail) when `options.images`. Must not call `Document.render()` twice."""
        ...


@dataclass
class OcrLine:
    text: str
    box: tuple[float, float, float, float]  # x0, y0, x1, y1 in pixels of the image given to `recognize`, origin top-left
    confidence: float | None = None  # 0..1


@runtime_checkable
class OcrEngine(Protocol):
    """Recognises text in an image. The built-in `rapidocr` is Docling's default; others (Tesseract, a cloud service) register next to it."""

    id: str
    label: str
    version: str

    def available(self) -> bool: ...

    def recognize(self, image: Any, languages: list[str]) -> list[OcrLine]:
        """`image` is a PIL.Image. Blocking; the caller runs it in a worker thread or process."""
        ...


# ---------------------------------------------------------------- models


@dataclass
class ModelReply:
    content: str
    model: str  # the alias that answered
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    structured: bool = False  # constrained decoding with the JSON schema was used
    failed: list[dict[str, Any]] = field(default_factory=list)  # models tried before this one


@dataclass
class EmbedReply:
    vectors: list[list[float]]
    model: str
    tokens: int = 0


@runtime_checkable
class ModelAdapter(Protocol):
    """How engines reach language and embedding models. The built-in adapter goes through the AI gateway route `docintel` and enforces the
    external-model gate; another adapter could call a local runtime directly. Engines must treat every document as sensitive: never send text anywhere
    but through an adapter."""

    id: str

    def available(self, kind: Literal["chat", "embedding"] = "chat") -> bool:
        """Whether at least one model may be used for documents right now (route configured, ACL passes, external gate)."""
        ...

    def candidates(self, kind: Literal["chat", "embedding"] = "chat", model: str | None = None) -> list[str]:
        """The model aliases that would be tried, in order, after every gate."""
        ...

    async def chat(self, messages: list[dict[str, str]], *, model: str | None = None, temperature: float = 0.0, max_tokens: int | None = None,
                   json_schema: dict[str, Any] | None = None, source: str = "docintel", timeout: float = 300) -> ModelReply: ...

    async def embed(self, texts: list[str], *, model: str | None = None, source: str = "docintel") -> EmbedReply: ...


# ---------------------------------------------------------------- extraction


@runtime_checkable
class Extractor(Protocol):
    """Produces candidate values for fields. The extraction engine merges candidates from several extractors, grounds them, validates and scores them."""

    id: str
    label: str
    version: str
    needs_model: bool

    async def extract(self, doc: Document, schema: ExtractionSchema, fields: list[str], options: ExtractOptions, ctx: RunContext) -> dict[str, list[FieldCandidate]]:
        """`fields` are the names to extract (top-level). Return candidates per name (several when ambiguous); omit a name when nothing was found."""
        ...


# ---------------------------------------------------------------- classification


@dataclass
class ClassifierOutput:
    scores: dict[str, float]  # leaf label path -> probability (sums to about 1 for single-label)
    available: bool = True
    rationale: str | None = None
    quotes: list[str] = field(default_factory=list)  # evidence the classifier cites (grounded by the engine)
    model: str | None = None  # model alias or local model version
    details: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class Classifier(Protocol):
    id: str
    label: str
    version: str
    needs_model: bool
    trainable: bool

    def ready(self, taxonomy_id: str | None, taxonomy: Taxonomy, ctx: RunContext) -> tuple[bool, str]:
        """(usable now, reason when not)."""
        ...

    async def classify(self, text: str, taxonomy: Taxonomy, taxonomy_id: str | None, options: ClassifyOptions, ctx: RunContext) -> ClassifierOutput: ...


# ---------------------------------------------------------------- decisions


@runtime_checkable
class DecisionEngine(Protocol):
    """Maps results to actions. Planning only: no side effects (those belong to `ActionHandler`s run by the orchestrator, unless dry-run)."""

    id: str
    label: str
    version: str

    async def decide(self, policy: Policy, facts: Facts, options: dict[str, Any], ctx: RunContext) -> DecisionResult: ...


@runtime_checkable
class ActionHandler(Protocol):
    """Executes one action type for real. Runs as the caller, audited by the orchestrator."""

    type: str

    async def execute(self, action: Action, facts: Facts, rendered: dict[str, Any], ctx: RunContext) -> dict[str, Any]:
        """`rendered` is `action.params` with {{placeholders}} filled. Return a small JSON-able result; raise `DocIntelError` on failure."""
        ...


async def to_thread(fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Blocking work off the event loop, keeping the caller's context (the principal) intact."""
    import contextvars

    ctx = contextvars.copy_context()
    return await asyncio.to_thread(ctx.run, lambda: fn(*args, **kwargs))
