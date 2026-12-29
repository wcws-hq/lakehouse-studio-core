# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Personal data detection and redaction for text and parsed documents, built on Presidio.

What is detected (`ENTITIES`; the list is explicit, a document id such as INV-2024-0042 is not on it and nothing is special-cased):

    entity          kind     on by default   what it is
    PERSON          model    yes             person names, found by the language model
    EMAIL_ADDRESS   pattern  yes             e-mail addresses (the domain suffix is checked)
    PHONE_NUMBER    pattern  yes             phone numbers that validate for a common region; a leading "+" scores higher
    CREDIT_CARD     pattern  yes             card numbers that pass the Luhn check
    IBAN_CODE       pattern  yes             IBANs that pass the mod-97 check
    IP_ADDRESS      pattern  yes             IPv4 and IPv6 addresses
    US_SSN          pattern  yes             US social security numbers
    NATIONAL_ID     pattern  yes             national ids with a check digit or a strict layout (ES DNI and NIE, IT codice fiscale, FR NIR, UK NINO,
                                             SE personnummer, FI henkilotunnus) and numbers written after a label such as "passport no."
    SECRET          pattern  yes             API keys and tokens by their well-known prefixes, JWTs, private key blocks, bearer tokens, passwords in
                                             URLs and values written after a label such as "api_key:" or "password:"
    LOCATION        model    no              places and addresses (noisy, ask for it)
    URL             pattern  no              web addresses (noisy, ask for it)

A finding counts when its score is at least `PATTERN_THRESHOLD` (0.5) for pattern entities and `NER_THRESHOLD` (0.6) for model entities. Where findings
overlap, a pattern finding wins over a model finding, then the higher score, then the more specific entity (`_PRIORITY`).

Engine: the analyzer is built once per process and is thread safe to call. It uses the spaCy model `en_core_web_sm` that the data quality scan already
uses; nothing is ever downloaded. When that model is not installed or cannot be loaded, only the pattern recognizers run (names and places are then not
detected) and `PiiReport.engine` says so: `presidio:spacy/<model>` when the model is in use, `presidio:patterns` when it is not. Text in a language that has
no model of its own is analyzed with the English one; the pattern entities do not depend on the language.

Redaction replaces every finding with `<ENTITY_TYPE>` (`PLACEHOLDER` matches exactly those). `redact_document` works on a deep copy and renders it again.
"""
import logging
import re
import threading
from bisect import bisect_left
from dataclasses import dataclass
from typing import Any, Callable, Iterator, Sequence

import regex

from app.docintel.document import Document
from app.docintel.errors import DocIntelError
from app.docintel.interfaces import to_thread
from app.docintel.models import PiiFinding, PiiReport

log = logging.getLogger("uvicorn.error")

PATTERN_THRESHOLD = 0.5
NER_THRESHOLD = 0.6
CHUNK_CHARS = 50_000  # longer texts are analyzed in pieces of about this size, cut at a line break or a space
MIN_CHARS = 3  # shorter texts cannot hold any entity above
BATCH = 32

_MODELS = {"en": "en_core_web_sm"}  # analysis language -> installed spaCy package; add a row to analyze another language with its own model
_PHONE_REGIONS = ("US", "GB", "DE", "FR", "ES", "IT", "NL", "IN", "CA", "AU", "BR", "IL")


@dataclass(frozen=True)
class Entity:
    name: str
    kind: str  # "pattern" or "model"
    default: bool
    note: str


ENTITIES: dict[str, Entity] = {e.name: e for e in (
    Entity("PERSON", "model", True, "Person names, found by the language model"),
    Entity("EMAIL_ADDRESS", "pattern", True, "E-mail addresses"),
    Entity("PHONE_NUMBER", "pattern", True, "Phone numbers that validate for a common region"),
    Entity("CREDIT_CARD", "pattern", True, "Card numbers that pass the Luhn check"),
    Entity("IBAN_CODE", "pattern", True, "IBANs that pass the mod-97 check"),
    Entity("IP_ADDRESS", "pattern", True, "IPv4 and IPv6 addresses"),
    Entity("US_SSN", "pattern", True, "US social security numbers"),
    Entity("NATIONAL_ID", "pattern", True, "National ids with a check digit or a strict layout, and numbers written after an id label"),
    Entity("SECRET", "pattern", True, "API keys, tokens, private keys and passwords"),
    Entity("LOCATION", "model", False, "Places and addresses (noisy)"),
    Entity("URL", "pattern", False, "Web addresses (noisy)"),
)}
DEFAULT_ENTITIES: tuple[str, ...] = tuple(e.name for e in ENTITIES.values() if e.default)
PLACEHOLDER = re.compile("<(?:" + "|".join(sorted(ENTITIES, key=len, reverse=True)) + ")>")

# who wins when two findings of the same score overlap: the entity that is checked most strictly first
_PRIORITY = ("CREDIT_CARD", "IBAN_CODE", "EMAIL_ADDRESS", "SECRET", "US_SSN", "NATIONAL_ID", "IP_ADDRESS", "PHONE_NUMBER", "URL")
_RANK = {name: i for i, name in enumerate(_PRIORITY)}


# ====================================================================== recognizers of our own

@dataclass(frozen=True)
class _Format:
    name: str
    pattern: Any  # compiled `regex` pattern (variable-width look-behind is allowed)
    score: float
    check: Callable[[str], bool] | None = None


_ES_LETTERS = "TRWAGMYFPDXBNJZSQVHLCKE"
_CF_ODD_LETTERS = (1, 0, 5, 7, 9, 13, 15, 17, 19, 21, 2, 4, 18, 20, 11, 3, 6, 8, 12, 14, 16, 10, 22, 25, 24, 23)
_CF_ODD = {**{str(i): v for i, v in enumerate(_CF_ODD_LETTERS[:10])}, **{chr(65 + i): v for i, v in enumerate(_CF_ODD_LETTERS)}}
_CF_EVEN = {**{str(i): i for i in range(10)}, **{chr(65 + i): i for i in range(26)}}
_FI_CHECK = "0123456789ABCDEFHJKLMNPRSTUVWXY"


def _digits(s: str) -> str:
    return "".join(c for c in s if c.isdigit())


def _luhn(digits: str) -> bool:
    total = 0
    for i, c in enumerate(reversed(digits)):
        d = int(c)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _check_es(v: str) -> bool:
    n = v[:-1]
    if n[0] in "XYZ":
        n = str("XYZ".index(n[0])) + n[1:]
    return _ES_LETTERS[int(n) % 23] == v[-1]


def _check_it(v: str) -> bool:
    total = sum((_CF_ODD if i % 2 == 0 else _CF_EVEN)[c] for i, c in enumerate(v[:15]))
    return chr(65 + total % 26) == v[15]


def _check_fr(v: str) -> bool:
    s = re.sub(r"\s", "", v)
    body = s[:13].replace("2A", "19").replace("2B", "18")
    return 97 - int(body) % 97 == int(s[13:])


def _check_se(v: str) -> bool:
    d = _digits(v)
    return _luhn(d[-10:])


def _check_fi(v: str) -> bool:
    return _FI_CHECK[int(v[:6] + v[7:10]) % 31] == v[10]


def _check_labelled(v: str) -> bool:
    return len(_digits(v)) >= 4 and len(v.replace(" ", "")) >= 6


def _check_secret_value(v: str) -> bool:
    """A value that is not just a mask (`********`, `xxxxxxxx`) or a placeholder word."""
    return len(set(v.lower())) > 2 and not set(v) <= set("*xX.•#-_")


_ID_LABELS = (r"national\s+id(?:entity)?|identity\s+(?:card|number)|id\s+card|passport|reisepass|pasaporte|passeport|tax\s+id(?:entification)?|ssn|social\s+security|"
              r"social\s+insurance|driver'?s?\s+licen[cs]e|steuer-?id(?:entifikationsnummer)?|personalausweis(?:nummer)?|personnummer|codice\s+fiscale|"
              r"insee|aadhaar|pesel|dni|nie|nif|bsn")
_ID_GROUP = r"[A-Z0-9]*\d[A-Z0-9]*"
_SECRET_LABELS = r"api[_ -]?key|apikey|secret(?:[_ -]?key)?|client[_ -]?secret|access[_ -]?token|auth[_ -]?token|token|passw(?:or)?d|pwd"

_NATIONAL_ID_FORMATS: tuple[_Format, ...] = (
    _Format("Spain DNI or NIE", regex.compile(r"\b(?:\d{8}|[XYZ]\d{7})[A-HJ-NP-TV-Z]\b"), 0.85, _check_es),
    _Format("Italy codice fiscale", regex.compile(r"\b[A-Z]{6}\d{2}[ABCDEHLMPRST]\d{2}[A-Z]\d{3}[A-Z]\b"), 0.9, _check_it),
    _Format("France NIR", regex.compile(r"\b[12]\s?\d{2}\s?(?:0[1-9]|1[0-2])\s?(?:\d{2}|2[AB])\s?\d{3}\s?\d{3}\s?\d{2}\b"), 0.85, _check_fr),
    _Format("UK national insurance number", regex.compile(r"\b[A-CEGHJ-PR-TW-Z][A-CEGHJ-NPR-TW-Z]\s?\d{2}\s?\d{2}\s?\d{2}\s?[A-D]\b"), 0.6,
            lambda v: v[:2] not in ("BG", "GB", "NK", "KN", "TN", "NT", "ZZ")),
    _Format("Sweden personnummer", regex.compile(r"\b(?:19|20)?\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])[-+]\d{4}\b"), 0.75, _check_se),
    _Format("Finland henkilotunnus", regex.compile(r"\b(?:0[1-9]|[12]\d|3[01])(?:0[1-9]|1[0-2])\d{2}[-+A-FU-Y]\d{3}[0-9A-FHJ-NPR-Y]\b"), 0.8, _check_fi),
    _Format("labelled id number", regex.compile(rf"(?<=\b(?i:{_ID_LABELS})\b(?i:\s*(?:number|no|nr|num|#))?\.?\s*[:#=]?\s*){_ID_GROUP}(?:[ -]{_ID_GROUP}){{0,4}}"), 0.65, _check_labelled),
)

_SECRET_FORMATS: tuple[_Format, ...] = (
    _Format("private key", regex.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----(?:[\s\S]{0,6000}?-----END (?:[A-Z]+ )*PRIVATE KEY-----)?"), 1.0),
    _Format("AWS access key id", regex.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), 0.95),
    _Format("GitHub token", regex.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_[A-Za-z0-9_]{22,255})\b"), 0.95),
    _Format("Slack token", regex.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), 0.95),
    _Format("Google API key", regex.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), 0.95),
    _Format("payment provider key", regex.compile(r"\b[spr]k_(?:live|test)_[A-Za-z0-9]{16,}\b"), 0.95),
    _Format("secret key with a sk- prefix", regex.compile(r"\bsk-[A-Za-z0-9_-]{20,}"), 0.9),
    _Format("JSON web token", regex.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), 0.9),
    _Format("bearer token", regex.compile(r"(?<=\bBearer\s+)[A-Za-z0-9._~+/=-]{20,}"), 0.85),
    _Format("password in a URL", regex.compile(r"(?<=://[^\s/:@]+:)[^\s/@]{3,}(?=@)"), 0.85, _check_secret_value),
    _Format("labelled secret", regex.compile(rf"""(?<=\b(?i:{_SECRET_LABELS})\s*[:=]\s*["']?)[^\s"'<>,;]{{8,}}"""), 0.8, _check_secret_value),
)


def _recognizers(language: str) -> list[Any]:
    from presidio_analyzer import AnalysisExplanation, EntityRecognizer, RecognizerResult
    from presidio_analyzer.predefined_recognizers import PhoneRecognizer

    class FormatRecognizer(EntityRecognizer):
        """One entity found by a list of regular expressions, each with an optional validator and its own score."""

        def __init__(self, entity: str, formats: Sequence[_Format], name: str) -> None:
            self.formats = formats
            super().__init__(supported_entities=[entity], name=name, supported_language=language)

        def load(self) -> None:
            pass

        def analyze(self, text: str, entities: list[str], nlp_artifacts: Any = None) -> list[Any]:
            out = []
            for f in self.formats:
                for m in f.pattern.finditer(text):
                    if m.end() == m.start() or (f.check is not None and not f.check(m.group(0))):
                        continue
                    out.append(RecognizerResult(
                        entity_type=self.supported_entities[0], start=m.start(), end=m.end(), score=f.score,
                        analysis_explanation=AnalysisExplanation(recognizer=self.name, original_score=f.score, textual_explanation=f.name),
                        recognition_metadata={RecognizerResult.RECOGNIZER_NAME_KEY: self.name, RecognizerResult.RECOGNIZER_IDENTIFIER_KEY: self.id}))
            return EntityRecognizer.remove_duplicates(out)

    class Phones(PhoneRecognizer):
        """The stock recognizer only reports numbers that validate, but scores all of them 0.4, below any usable threshold unless a context word is near. A
        validated number with an explicit country code is a phone number; one without is a likely one."""

        def _get_recognizer_result(self, match: Any, text: str, region: str, nlp_artifacts: Any) -> Any:
            result = super()._get_recognizer_result(match, text, region, nlp_artifacts)
            result.score = 0.85 if text[match.start:match.end].lstrip().startswith("+") else PATTERN_THRESHOLD
            result.analysis_explanation.original_score = result.score
            return result

    return [FormatRecognizer("NATIONAL_ID", _NATIONAL_ID_FORMATS, "NationalIdRecognizer"), FormatRecognizer("SECRET", _SECRET_FORMATS, "SecretRecognizer"),
            Phones(supported_language=language, supported_regions=_PHONE_REGIONS, name="PhoneNumberRecognizer")]


# ====================================================================== the analyzer

@dataclass(frozen=True)
class _Engine:
    batch: Any  # presidio BatchAnalyzerEngine
    languages: tuple[str, ...]
    ner: str | None  # the spaCy package in use, None when only pattern recognizers run

    @property
    def name(self) -> str:
        return f"presidio:spacy/{self.ner}" if self.ner else "presidio:patterns"

    def language(self, language: str | None) -> str:
        """The analyzer language for a language code (`de`, `en-GB`, None): itself when it has a model, English otherwise."""
        code = (language or "en").lower().replace("_", "-").split("-")[0]
        return code if code in self.languages else self.languages[0]


_engine_lock = threading.Lock()
_run_lock = threading.Lock()  # spaCy pipelines are not safe to share between threads: one analysis at a time
_engine_state: _Engine | None = None


def _build() -> _Engine:
    import spacy.util
    import tldextract.tldextract as tld

    tld.TLD_EXTRACTOR = tld.TLDExtract(suffix_list_urls=(), cache_dir=None)  # the suffix list bundled with the package, never fetched
    logging.getLogger("presidio-analyzer").setLevel(logging.ERROR)
    from presidio_analyzer import AnalyzerEngine, BatchAnalyzerEngine, RecognizerRegistry
    from presidio_analyzer.nlp_engine import NlpEngineProvider, NoOpNlpEngine

    installed = {lang: model for lang, model in _MODELS.items() if spacy.util.is_package(model)}  # checked first: Presidio would download a missing model
    nlp: Any = None
    if installed:
        try:
            nlp = NlpEngineProvider(nlp_configuration={"nlp_engine_name": "spacy", "models": [{"lang_code": lang, "model_name": model} for lang, model in installed.items()]}).create_engine()
        except Exception:  # noqa: BLE001 - a broken model install must not take detection down
            log.warning("docintel: the language model could not be loaded, PII detection runs on patterns only", exc_info=True)
    if nlp is None:
        installed = {}
        nlp = NoOpNlpEngine(models=[{"lang_code": "en", "model_name": "none"}])
        nlp.load()
    languages = list(installed) or ["en"]
    registry = RecognizerRegistry(supported_languages=languages)
    registry.load_predefined_recognizers(nlp_engine=nlp, languages=languages)
    registry.remove_recognizer("PhoneRecognizer")
    for lang in languages:
        for rec in _recognizers(lang):
            registry.add_recognizer(rec)
    analyzer = AnalyzerEngine(nlp_engine=nlp, registry=registry, supported_languages=languages)
    return _Engine(BatchAnalyzerEngine(analyzer), tuple(languages), ", ".join(sorted(set(installed.values()))) or None)


def _engine() -> _Engine:
    global _engine_state
    with _engine_lock:
        if _engine_state is None:
            _engine_state = _build()
        return _engine_state


def engine_name() -> str:
    """`presidio:spacy/<model>` or `presidio:patterns`: what `PiiReport.engine` says for scans made now."""
    return _engine().name


# ====================================================================== analysis

@dataclass(frozen=True, slots=True)
class _Span:
    entity: str
    start: int
    end: int
    score: float


def _wanted(entities: Sequence[str] | None, eng: _Engine, patterns_only: bool = False) -> list[str]:
    names = list(entities) if entities is not None else list(DEFAULT_ENTITIES)
    unknown = [n for n in names if n not in ENTITIES]
    if unknown:
        raise DocIntelError("invalid_input", f"Unknown personal data type: {', '.join(unknown)}. Known types: {', '.join(ENTITIES)}")
    return [n for n in dict.fromkeys(names) if ENTITIES[n].kind == "pattern" or (eng.ner and not patterns_only)]


def _chunks(text: str) -> Iterator[tuple[int, str]]:
    n, start = len(text), 0
    while start < n:
        end = min(n, start + CHUNK_CHARS)
        if end < n:
            floor = start + CHUNK_CHARS // 2
            cut = max(text.rfind("\n", floor, end), -1)
            if cut < 0:
                cut = text.rfind(" ", floor, end)
            if cut >= 0:
                end = cut + 1
        yield start, text[start:end]
        start = end


def _resolve(spans: list[_Span]) -> list[_Span]:
    """Non-overlapping spans in text order. A pattern finding beats a model finding, then the higher score, the more specific entity, the longer span."""
    ordered = sorted(spans, key=lambda s: (ENTITIES[s.entity].kind == "model", -s.score, _RANK.get(s.entity, len(_RANK)), s.start - s.end, s.start))
    starts: list[int] = []
    kept: list[_Span] = []
    for s in ordered:
        i = bisect_left(starts, s.start)
        if (i > 0 and kept[i - 1].end > s.start) or (i < len(kept) and kept[i].start < s.end):
            continue
        starts.insert(i, s.start)
        kept.insert(i, s)
    return kept


def _outside(spans: list[_Span], holes: list[tuple[int, int]]) -> list[_Span]:
    """The spans that do not touch a hole (a placeholder from an earlier redaction, so redacting twice changes nothing)."""
    if not holes:
        return spans
    starts = [h[0] for h in holes]
    out = []
    for s in spans:
        i = bisect_left(starts, s.end)  # holes before index i start before the span ends
        if not (i > 0 and holes[i - 1][1] > s.start):
            out.append(s)
    return out


def _accepted(r: Any, piece: str) -> bool:
    if r.end <= r.start:
        return False
    if ENTITIES[r.entity_type].kind == "pattern":
        return r.score >= PATTERN_THRESHOLD
    # a name or place found by the model that is written entirely in lower case ("jack" in "hydraulic jack 2t") is nearly always a common word
    return r.score >= NER_THRESHOLD and not piece[r.start:r.end].islower()


def _run(eng: _Engine, language: str, texts: list[str], names: list[str]) -> list[list[_Span]]:
    pieces = [(i, off, piece) for i, t in enumerate(texts) for off, piece in _chunks(t)]
    with _run_lock:
        raw = eng.batch.analyze_iterator([p[2] for p in pieces], language=language, batch_size=BATCH, entities=names, score_threshold=PATTERN_THRESHOLD)
    found: list[list[_Span]] = [[] for _ in texts]
    for (i, off, piece), results in zip(pieces, raw):
        found[i] += [_Span(r.entity_type, r.start + off, r.end + off, float(r.score)) for r in results if _accepted(r, piece)]
    return [_resolve(_outside(s, [m.span() for m in PLACEHOLDER.finditer(t)]) if "<" in t else s) for s, t in zip(found, texts)]


def _detect(items: Sequence[tuple[str | None, str, bool]], entities: Sequence[str] | None) -> tuple[list[list[_Span]], str]:
    """The findings of every (language, text, patterns only) item, and the name of the engine that produced them. Equal items are analyzed once."""
    eng = _engine()
    names = {flag: _wanted(entities, eng, flag) for flag in (False, True)}
    out: list[list[_Span]] = [[] for _ in items]
    groups: dict[tuple[str, bool], dict[str, list[int]]] = {}
    for i, (lang, text, patterns_only) in enumerate(items):
        if names[patterns_only] and len(text.strip()) >= MIN_CHARS:
            groups.setdefault((eng.language(lang), patterns_only), {}).setdefault(text, []).append(i)
    for (lang, patterns_only), by_text in groups.items():
        texts = list(by_text)
        for text, spans in zip(texts, _run(eng, lang, texts, names[patterns_only])):
            for i in by_text[text]:
                out[i] = spans  # shared, never modified
    return out, eng.name


def _apply(text: str, spans: Sequence[_Span]) -> str:
    out: list[str] = []
    pos = 0
    for s in spans:
        out.append(text[pos:s.start])
        out.append(f"<{s.entity}>")
        pos = s.end
    out.append(text[pos:])
    return "".join(out)


def _report(engine: str, findings: Sequence[tuple[int | None, _Span]]) -> PiiReport:
    count: dict[str, int] = {}
    best: dict[str, float] = {}
    pages: dict[int, int] = {}
    for page, s in findings:
        count[s.entity] = count.get(s.entity, 0) + 1
        best[s.entity] = max(best.get(s.entity, 0.0), s.score)
        if page is not None:
            pages[page] = pages.get(page, 0) + 1
    entities = [PiiFinding(entity=e, count=n, max_score=round(best[e], 3)) for e, n in sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))]
    return PiiReport(entities=entities, total=sum(count.values()), pages=dict(sorted(pages.items())), redacted=False, engine=engine)


# ====================================================================== text

def redact_text(text: str, language: str | None = None, *, entities: Sequence[str] | None = None) -> str:
    """The text with every finding replaced by `<ENTITY_TYPE>`."""
    spans, _ = _detect([(language, text, False)], entities)
    return _apply(text, spans[0])


# ====================================================================== documents

@dataclass
class _Slot:
    """One piece of text in a document and how to write it back. Lines and list items repeat their block's text: they are redacted but not counted."""
    page: int | None
    language: str | None
    text: str
    counted: bool
    write: Callable[[str], None]
    patterns_only: bool = False  # a table header names a column: names and places are not looked for there


def _attr(obj: Any, name: str) -> Callable[[str], None]:
    return lambda v: setattr(obj, name, v)


def _item(container: Any, key: Any) -> Callable[[str], None]:
    return lambda v: container.__setitem__(key, v)


def _metadata_slots(container: dict[Any, Any] | list[Any], language: str | None, out: list[_Slot]) -> None:
    for key, value in (container.items() if isinstance(container, dict) else enumerate(container)):
        if isinstance(value, str):
            out.append(_Slot(None, language, value, True, _item(container, key)))
        elif isinstance(value, (dict, list)):
            _metadata_slots(value, language, out)


def _slots(doc: Document) -> list[_Slot]:
    out: list[_Slot] = []
    page_language = {p.number: p.language for p in doc.pages}
    _metadata_slots(doc.metadata, doc.language, out)
    for b in doc.blocks:
        lang = b.language or page_language.get(b.page) or doc.language
        rendered_from_table = b.type == "table" and b.table is not None  # such a block's own `text` is not what the document text shows
        out.append(_Slot(b.page, lang, b.text, not rendered_from_table, _attr(b, "text")))
        for i, item in enumerate(b.items or []):
            out.append(_Slot(b.page, lang, item, False, _item(b.items, i)))
        for line in b.lines:
            out.append(_Slot(b.page, lang, line.text, False, _attr(line, "text")))
        if b.figure is not None:
            if b.figure.caption:
                out.append(_Slot(b.page, lang, b.figure.caption, b.figure.caption.strip() != b.text.strip(), _attr(b.figure, "caption")))
            if b.figure.description:
                out.append(_Slot(b.page, lang, b.figure.description, True, _attr(b.figure, "description")))
        if b.table is not None:
            if b.table.caption:
                out.append(_Slot(b.page, lang, b.table.caption, True, _attr(b.table, "caption")))
            for cell in b.table.cells:
                out.append(_Slot(b.page, lang, cell.text, True, _attr(cell, "text"), cell.header or cell.row < b.table.header_rows))
    return out


def scan_document(doc: Document, *, entities: Sequence[str] | None = None) -> PiiReport:
    """Findings in the text of every block, table cell, caption and metadata value, with the findings per page in `pages` (metadata findings count in `total`
    but belong to no page). The document is not changed."""
    slots = [s for s in _slots(doc) if s.counted]
    spans, engine = _detect([(s.language, s.text, s.patterns_only) for s in slots], entities)
    return _report(engine, [(s.page, sp) for s, found in zip(slots, spans) for sp in found])


async def scan_document_async(doc: Document, *, entities: Sequence[str] | None = None) -> PiiReport:
    return await to_thread(scan_document, doc, entities=entities)


def redact_document(doc: Document, *, entities: Sequence[str] | None = None) -> Document:
    """A deep copy of `doc` with every finding replaced by `<ENTITY_TYPE>` in block texts, lines, list items, table cells and captions, figure descriptions and
    metadata values; the line and cell boxes are kept. The copy is rendered again, so `text`, `markdown` and the block spans agree with the redacted blocks.
    `provenance.warnings` gets `PII redacted: <n> values`, and a note when only pattern recognizers ran. The original is not touched."""
    out = doc.model_copy(deep=True)
    slots = _slots(out)
    spans, engine = _detect([(s.language, s.text, s.patterns_only) for s in slots], entities)
    n = 0
    for slot, found in zip(slots, spans):
        if found:
            slot.write(_apply(slot.text, found))
            n += len(found) if slot.counted else 0
    out.provenance.warnings = [*out.provenance.warnings, f"PII redacted: {n} values"]
    if engine == "presidio:patterns":
        out.provenance.warnings.append("PII redaction used pattern recognizers only: names and places are not detected")
    return out.render()
