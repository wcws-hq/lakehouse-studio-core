# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""From a file on disk to a stored, cached `Document`.

`parse_path` detects and validates the file, chooses the parser, and answers from the parse cache when the same bytes were parsed the same way before.
The cache key (`parse_hash`) is the sha256 of the canonical JSON of the document schema version, the file's sha256, the parser id and version, the OCR
engine id and version (null when no OCR is used) and the options that change the output. Concurrent requests for one key share a single parse.

Layout of a stored parse under the Document Intelligence folder: `parsed/<hh>/<hash>.json` (the document, encrypted when configured) and
`parsed/<hh>/<hash>/` (page images, thumbnails and figure crops). A parse that fails leaves nothing behind; a re-parse replaces the old one only when it succeeds.
"""
import asyncio
import concurrent.futures
import dataclasses
import hashlib
import json
import shutil
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.docintel import blobs, config, errors, migrations, registry
from app.docintel.config import Limits
from app.docintel.document import DOCUMENT_SCHEMA, Document
from app.docintel.errors import DocIntelError
from app.docintel.interfaces import Cancelled, DetectedType, OcrEngine, Parser, ParseInput, RunContext, to_thread
from app.docintel.models import ParseOptions, ParseSummary, ProjectSettings
from app.docintel.parse import docling_parser, inputs, ocr, pdftext
from app.stores import docintel as store

ROUTED = ("docling", "pdf-text", "ocr-pages")  # the built-in parsers whose use depends on the content and options, not on `accepts` alone
POLL_SECONDS = 0.2


@dataclass
class ParseOutcome:
    document: Document
    summary: ParseSummary
    cached: bool
    artifacts_dir: Path | None


# ---------------------------------------------------------------- locations


def _check_hash(parse_hash: str) -> str:
    if len(parse_hash) != 64 or any(c not in "0123456789abcdef" for c in parse_hash):
        raise DocIntelError("invalid_input", "That is not a parse hash.")
    return parse_hash


def _doc_rel(parse_hash: str) -> str:
    return f"parsed/{parse_hash[:2]}/{parse_hash}.json"


def _dir_rel(parse_hash: str) -> str:
    return f"parsed/{parse_hash[:2]}/{parse_hash}"


def artifact_path(parse_hash: str, name: str) -> Path:
    """The file `name` (`p<N>.png`, `t<N>.jpg`, a figure crop) of a stored parse. The path is checked to stay inside the parse's folder; it may not exist."""
    base = (store.root() / _dir_rel(_check_hash(parse_hash))).resolve()
    path = (base / name).resolve()
    if base not in path.parents:
        raise DocIntelError("invalid_input", "That is not an artifact of this parse.")
    return path


def load_document(parse_hash: str) -> Document:
    """The stored document of a parse (decrypted when it was stored encrypted, migrated to the current schema version)."""
    rec = store.get_parse(_check_hash(parse_hash))
    if rec is None or not rec.get("doc_path"):
        raise DocIntelError("not_found", "This parse is not stored. Parse the document again.")
    data = json.loads(blobs.read_text(rec["doc_path"], bool(rec["encrypted"])))
    try:
        return Document.model_validate(migrations.upgrade("document", data))
    except ValueError as e:
        raise DocIntelError("internal", f"The stored document cannot be read: {e}") from e


def purge_parse(parse_hash: str) -> None:
    """Removes a parse: its cache row, its document and its artifacts."""
    _check_hash(parse_hash)
    store.delete_parse(parse_hash)
    blobs.delete_tree(_doc_rel(parse_hash))
    blobs.delete_tree(_dir_rel(parse_hash))


# ---------------------------------------------------------------- choosing a parser and the cache key


def _external_ocr(options: ParseOptions) -> bool:
    return options.ocr_engine not in ocr.DOCLING_HANDLED


def _choose(detected: DetectedType, options: ParseOptions, text_chars: list[int] | None) -> Parser:
    """The parser for this file and these options. The highest `accepts` score wins; among the built-in PDF and image parsers the content decides:
    digital PDFs skip OCR, scanned or mixed ones are OCR'd, a plugin OCR engine goes through `ocr-pages`."""
    scored = sorted(((p.accepts(detected, options), p) for p in registry.all("parser")), key=lambda x: -x[0])
    if not scored or scored[0][0] <= 0:
        raise DocIntelError("unsupported_type", f"No parser is installed for {detected.kind} files.")
    top = scored[0][1]
    if top.id not in ROUTED:
        return top
    if detected.kind == "pdf":
        if options.strategy == "fast":
            return registry.get("parser", "pdf-text")
        needs_ocr = docling_parser.ocr_mode("pdf", options, text_chars) != "none"
        if needs_ocr and _external_ocr(options):
            return registry.get("parser", "ocr-pages")
        if options.strategy == "auto" and not options.tables and not needs_ocr and text_chars is not None:
            return registry.get("parser", "pdf-text")
        return registry.get("parser", "docling")
    if detected.kind == "image":
        return registry.get("parser", "ocr-pages" if _external_ocr(options) else "docling")
    return top


def _ocr_engine(parser: Parser, detected: DetectedType, options: ParseOptions, text_chars: list[int] | None) -> OcrEngine | None:
    """The OCR engine a parse with `parser` will use, or None when it does no OCR."""
    if parser.id == "ocr-pages":
        return ocr.resolve_engine(options)
    if parser.id == "docling" and docling_parser.ocr_mode(detected.kind, options, text_chars) != "none":
        return ocr.resolve_engine(options)
    return None


def _key(file_sha256: str, parser: Parser, engine: OcrEngine | None, options: ParseOptions) -> str:
    material = [DOCUMENT_SCHEMA, file_sha256, parser.id, parser.version, engine.id if engine else None, engine.version if engine else None, options.key_dict()]
    return hashlib.sha256(json.dumps(material, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


def parse_key(file_sha256: str, detected: DetectedType, options: ParseOptions, *, text_chars: list[int] | None = None) -> tuple[str, Parser]:
    """(parse hash, parser) for a file. `text_chars` is the text-layer size per page of a PDF (`pdftext.text_layer_stats`); without it a PDF with strategy `auto`
    is taken to be digital for the OCR decision and Docling is chosen even when `options.tables` is off."""
    parser = _choose(detected, options, text_chars)
    return _key(file_sha256, parser, _ocr_engine(parser, detected, options, text_chars), options), parser


# ---------------------------------------------------------------- the cache


def _summary(parse_hash: str, doc: Document, cached: bool, document_id: str | None, created_at: str, extra_warnings: list[str] | None = None) -> ParseSummary:
    warnings = list(dict.fromkeys([*doc.provenance.warnings, *(extra_warnings or [])]))
    return ParseSummary(parse_hash=parse_hash, document_id=document_id, cached=cached, page_count=doc.page_count, language=doc.language, strategy=doc.provenance.strategy,
                        parser=doc.provenance.parser, parser_version=doc.provenance.parser_version, ocr_engine=doc.provenance.ocr_engine, stats=doc.stats.model_dump(), warnings=warnings,
                        timings_ms=doc.provenance.timings_ms, created_at=created_at)


def _cached(parse_hash: str, options: ParseOptions, detected: DetectedType, document_id: str | None) -> ParseOutcome | None:
    """The stored parse for `parse_hash`, or None. A parse made without page images does not answer a request that wants them."""
    rec = store.get_parse(parse_hash)
    folder = store.root() / _dir_rel(parse_hash)
    if rec is None or not (store.root() / _doc_rel(parse_hash)).exists():
        return None
    if options.images and detected.kind in ("pdf", "image") and not any(folder.glob("p*.png")):
        return None
    try:
        doc = load_document(parse_hash)
    except DocIntelError:
        return None
    store.touch_parse(parse_hash)
    return ParseOutcome(doc, _summary(parse_hash, doc, True, document_id, rec["created_at"]), True, folder if folder.exists() else None)


# ---------------------------------------------------------------- one parse per key at a time

_flights: dict[tuple[str, bool], concurrent.futures.Future] = {}
_flights_lock = threading.Lock()


def _join(key: tuple[str, bool]) -> tuple[concurrent.futures.Future, bool]:
    """(future, is_leader): the first caller of a key leads and parses, later callers wait for its result."""
    with _flights_lock:
        fut = _flights.get(key)
        if fut is not None and not fut.done():
            return fut, False
        fut = concurrent.futures.Future()
        fut.set_running_or_notify_cancel()  # a waiting caller going away must not cancel the shared parse
        _flights[key] = fut
        return fut, True


def _leave(key: tuple[str, bool], fut: concurrent.futures.Future) -> None:
    with _flights_lock:
        if _flights.get(key) is fut:
            del _flights[key]


async def _follow(fut: concurrent.futures.Future, ctx: RunContext) -> Any:
    waiter = asyncio.wrap_future(fut)
    waiter.add_done_callback(lambda f: f.cancelled() or f.exception())  # a waiter that left early must not log an unretrieved error later
    while True:
        done, _ = await asyncio.wait({waiter}, timeout=POLL_SECONDS)
        if done:
            return waiter.result()
        ctx.check()


# ---------------------------------------------------------------- parse_path


def _ms(start: float, end: float) -> int:
    return int((end - start) * 1000)


def _expected_pages(validated: int | None, options: ParseOptions) -> int:
    if validated is None:
        return 1
    chosen = pdftext.selected_pages(options, validated)
    return len(chosen) if chosen is not None else validated


def _fallback(parser: Parser, detected: DetectedType, options: ParseOptions, text_chars: list[int] | None) -> Parser | None:
    """What replaces Docling when its worker cannot start: the PDF text layer for a digital PDF, plain page OCR for scans and images."""
    if parser.id != "docling":
        return None
    if detected.kind == "pdf" and docling_parser.ocr_mode("pdf", options, text_chars) == "none":
        return registry.find("parser", "pdf-text")
    if detected.kind in ("pdf", "image"):
        return registry.find("parser", "ocr-pages")
    return None


async def parse_path(path: Path, filename: str, options: ParseOptions, ctx: RunContext, limits: Limits, *, project: ProjectSettings | None, sha256: str | None = None,
                     document_id: str | None = None) -> ParseOutcome:
    """Parses the file at `path` (read-only; already decrypted when it is stored encrypted) into the canonical model, through the cache.

    Raises `DocIntelError` for unsupported, damaged, encrypted, oversized or over-quota files, parser failures and timeouts, and `Cancelled` when `ctx.cancel` is set.
    `Provenance.timings_ms` gets `detect`, `validate`, `parse`, `render` (redaction and preparing the result for storage) and `total` (up to the finished document)."""
    t0 = time.perf_counter()
    ctx.check()
    detected = await to_thread(inputs.detect, path, filename)
    t_detect = time.perf_counter()
    validated = await to_thread(inputs.validate, path, detected, limits, options.password)
    t_validate = time.perf_counter()
    sha = sha256 or await to_thread(blobs.sha256_file, path)
    chars = await to_thread(pdftext.text_layer_stats, path, options.password) if detected.kind == "pdf" and options.strategy == "auto" else None
    parser = _choose(detected, options, chars)
    key = _key(sha, parser, _ocr_engine(parser, detected, options, chars), options)
    if not options.reparse:
        hit = await to_thread(_cached, key, options, detected, document_id)
        if hit is not None:
            return hit
    timings = {"detect": _ms(t0, t_detect), "validate": _ms(t_detect, t_validate)}
    flight = (key, bool(options.images))
    while True:
        fut, leader = _join(flight)
        if not leader:
            try:
                doc, summary, folder = await _follow(fut, ctx)
            except Cancelled:
                ctx.check()  # cancelled ourselves, or only the parse we waited on was: take over
                continue
            return ParseOutcome(doc.model_copy(deep=True), summary.model_copy(update={"cached": True, "document_id": document_id}), True, folder)
        try:
            warned = len(ctx.warnings)
            doc, parse_hash, folder, created = await _lead(path, filename, detected, options, ctx, project, sha, parser, chars, validated, timings, t0)
            summary = _summary(parse_hash, doc, False, document_id, created, ctx.warnings[warned:])
            fut.set_result((doc, summary, folder))
            return ParseOutcome(doc, summary, False, folder)
        except asyncio.CancelledError:
            fut.set_exception(Cancelled())  # the waiting callers retry
            raise
        except BaseException as e:
            fut.set_exception(e)
            raise
        finally:
            _leave(flight, fut)


async def _lead(path: Path, filename: str, detected: DetectedType, options: ParseOptions, ctx: RunContext, project: ProjectSettings | None, sha: str, parser: Parser,
                chars: list[int] | None, validated: int | None, timings: dict[str, int], t0: float) -> tuple[Document, str, Path, str]:
    """The real parse: quota, parser (with the fallback), redaction, storage, accounting. Returns (document, parse hash, artifact folder, created_at)."""
    from app.ops import quotas

    pages = _expected_pages(validated, options)
    try:
        await to_thread(quotas.check_docintel_pages, pages)
    except Exception as e:  # noqa: BLE001 - QuotaExceeded keeps its meaning through errors.wrap
        raise errors.wrap(e) from e
    partial = store.root() / "parsed" / ".partial" / uuid.uuid4().hex
    partial.mkdir(parents=True)
    try:
        src = ParseInput(path=path, filename=filename, sha256=sha, size=path.stat().st_size, detected=detected)
        used, doc = await _run_parser(parser, src, options, dataclasses.replace(ctx, artifacts_dir=partial), detected, chars, timings)
        t_render = time.perf_counter()
        parse_hash = _key(sha, used, _ocr_engine(used, detected, options, chars), options)
        doc, redacted = await _redact(doc, options, project)
        doc.content_hash, doc.file_sha256, doc.filename, doc.mime = parse_hash, sha, filename, detected.mime
        timings["render"] = _ms(t_render, time.perf_counter())
        timings["total"] = _ms(t0, time.perf_counter())
        doc.provenance.timings_ms = {**doc.provenance.timings_ms, **timings}
        encrypt = config.encrypt_at_rest(project)
        payload = doc.model_dump_json()
        folder = await to_thread(_publish, partial, parse_hash, payload, encrypt)
        created = await to_thread(_record, parse_hash, sha, used, doc, options, encrypt, redacted, len(payload.encode("utf-8")))
        try:
            await to_thread(quotas.record_docintel, pages=doc.page_count)
        except Exception:  # noqa: BLE001 - accounting must not fail a parse that succeeded
            pass
        return doc, parse_hash, folder, created
    finally:
        shutil.rmtree(partial, ignore_errors=True)


async def _run_parser(parser: Parser, src: ParseInput, options: ParseOptions, ctx: RunContext, detected: DetectedType, chars: list[int] | None,
                      timings: dict[str, int]) -> tuple[Parser, Document]:
    t = time.perf_counter()
    used = parser
    try:
        try:
            doc = await parser.parse(src, options, ctx)
        except DocIntelError as e:
            fallback = _fallback(parser, detected, options, chars) if e.code == "parser_unavailable" else None
            if fallback is None:
                raise
            ctx.warn("Layout analysis and table detection are not available on this server, so the page text was read without them.")
            used = fallback
            doc = await fallback.parse(src, options, ctx)
    except (DocIntelError, Cancelled):
        raise
    except Exception as e:  # noqa: BLE001 - whatever a parser throws reaches the caller as a stable code
        raise DocIntelError("parse_failed", f"The file could not be parsed ({type(e).__name__}: {str(e)[:200]}).") from e
    timings["parse"] = _ms(t, time.perf_counter())
    return used, doc


async def _redact(doc: Document, options: ParseOptions, project: ProjectSettings | None) -> tuple[Document, bool]:
    """Only redacted text is stored when the options or the project ask for it."""
    if not (options.redact_pii or (project is not None and project.store_redacted_text)):
        return doc, False
    from app.docintel import pii

    return await to_thread(pii.redact_document, doc), True


def _publish(partial: Path, parse_hash: str, payload: str, encrypt: bool) -> Path:
    """Moves the finished artifacts into place (replacing an older parse of the same key) and writes the document."""
    final = store.root() / _dir_rel(parse_hash)
    final.parent.mkdir(parents=True, exist_ok=True)
    if final.exists():
        shutil.rmtree(final, ignore_errors=True)
    partial.rename(final)
    blobs.put_text(payload, _doc_rel(parse_hash), encrypt)
    return final


def _record(parse_hash: str, sha: str, parser: Parser, doc: Document, options: ParseOptions, encrypt: bool, redacted: bool, size: int) -> str:
    store.put_parse(parse_hash=parse_hash, file_sha256=sha, parser=parser.id, parser_version=parser.version, ocr_engine=doc.provenance.ocr_engine, options=options.key_dict(),
                    strategy=doc.provenance.strategy, pages=doc.page_count, language=doc.language, doc_path=_doc_rel(parse_hash), artifacts_dir=_dir_rel(parse_hash),
                    encrypted=encrypt, redacted=redacted, size_bytes=size, stats=doc.stats.model_dump(), warnings=doc.provenance.warnings, timings=doc.provenance.timings_ms)
    rec = store.get_parse(parse_hash)
    return rec["created_at"] if rec else ""
