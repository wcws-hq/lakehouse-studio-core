# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Prompt and answer data loss prevention: find sensitive values in text, replace them with reversible placeholders, put them back.

Pure: no database, no network, no file access. The module knows nothing about policies beyond `DlpRules` (model.py); `guard.py` decides what to do.

Detection
- Native detectors (regular expressions with checksums, no NLP cost): credit cards (Luhn), IBAN (mod 97), e-mail, IPv4/IPv6, URLs, US SSN, the
  secret shapes (AWS key ids, JWT, bearer tokens, private key blocks, GitHub, Slack, Stripe, Google, OpenAI and Anthropic tokens, `password=`
  style assignments with high entropy, passwords inside connection strings) and the policy's custom regular expressions.
- Presidio (`AnalyzerEngine` with the installed spaCy `en_core_web_sm`) for the entities that need language understanding or a locale aware
  recognizer: PERSON, LOCATION, DATE_TIME, NRP, PHONE_NUMBER, US_PASSPORT, US_DRIVER_LICENSE, MEDICAL_LICENSE, CRYPTO, UK_NHS. One analyzer per
  process, built lazily and warmed in a worker thread (`warm_in_background`). It only runs when the policy selects one of those entities, so a
  policy without them pays no NLP cost.

Latency budget: the native detectors cost well under a millisecond for a typical prompt. A Presidio pass costs about 10 to 20 ms per 400
characters on a laptop core. `PRESIDIO_BUDGET_S` bounds one scan of all the texts of a call, and `PRESIDIO_WARM_TIMEOUT_S` bounds the wait for the first
warm-up. A scan that runs out of budget raises `DlpTimeout`; the caller refuses the call (fail closed) because an unscanned prompt cannot be promised clean.
The analysis runs on a dedicated single worker thread through `ascan`, so the event loop is never blocked; `scan` is the synchronous form for threads.

Placeholders look like `<PERSON_1>`. The same value gets the same placeholder within one call. When the prompt already contains text shaped like a
placeholder, every placeholder of that call carries a random nonce (`<PERSON_1_a3f9c2>`) so the answer cannot be mistaken for the user's own text.
"""
import asyncio
import hashlib
import ipaddress
import math
import re
import secrets
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Iterable

import regex

from app.brand import AI_NAME
from app.ai.governance.model import MAX_PATTERN_CHARS, PRESIDIO_ENTITIES, DlpRules

PRESIDIO_MIN_SCORE = 0.4  # the floor passed to the analyzer; `PRESIDIO_ENTITY_MIN_SCORE` raises it for the entities that come from the language model
PRESIDIO_ENTITY_MIN_SCORE = {"PERSON": 0.6, "LOCATION": 0.6, "NRP": 0.6, "DATE_TIME": 0.6}
# Text the product itself writes into prompts (the assistant's name, the formats it talks about). The language model reads some of it as a person or a
# place; a finding whose text is exactly one of these is dropped, so a Vyx system prompt is not mistaken for personal data.
PRODUCT_TERMS = frozenset({AI_NAME, "Lakehouse Studio", "Lakehouse", "SQL", "JSON", "CSV", "DuckDB", "Delta", "Python", "Markdown", "YAML", "UTC", "ISO"})
_NAME_ENTITIES = frozenset({"PERSON", "LOCATION", "NRP"})
ACRONYM_MAX_CHARS = 6  # a single upper-case word this short is an acronym (JSON, SQL), not a name
SPAN_TRIM = " \t\r\n'\"`.,;:!?()[]{}"
PRESIDIO_CHUNK_CHARS = 20_000
PRESIDIO_BUDGET_S = 5.0
PRESIDIO_WARM_TIMEOUT_S = 90.0
PRESIDIO_MODEL = "en_core_web_sm"
INLINE_SCAN_CHARS = 20_000  # native scans of more text than this run on a worker thread
CUSTOM_SCAN_TIMEOUT_S = 0.25
CUSTOM_PROBE_TIMEOUT_S = 0.05
CUSTOM_PROBE_REPEAT = 40
STREAM_HOLD_CHARS = 64  # trailing text a streaming mask holds back, so a secret split across chunks is still seen whole
STREAM_HOLD_PEM_CHARS = 16_384
STREAM_SCAN_WINDOW = 4096  # the flag-only stream scan looks at this much recent text, so a private key block up to this size is seen whole
STREAM_SCAN_EVERY = 256  # and runs once this much new text has arrived
MAX_RESPONSE_SCAN_CHARS = 2_000_000
DETECTOR_CACHE_SIZE = 64
GENERIC_SECRET_MIN_ENTROPY = 2.5
MASK = "[REDACTED]"

NATIVE_ENTITIES = frozenset({"EMAIL_ADDRESS", "IP_ADDRESS", "URL", "US_SSN", "CREDIT_CARD", "IBAN_CODE"})
PRESIDIO_ONLY = tuple(e for e in PRESIDIO_ENTITIES if e not in NATIVE_ENTITIES)
SECRET_ENTITIES = ("AWS_ACCESS_KEY", "PRIVATE_KEY", "JWT", "BEARER_TOKEN", "GITHUB_TOKEN", "SLACK_TOKEN", "STRIPE_KEY", "GOOGLE_API_KEY", "ANTHROPIC_KEY",
                   "OPENAI_KEY", "PASSWORD", "API_KEY", "CONNECTION_STRING")


class DlpError(Exception):
    """A scan could not be completed. The message is safe to show: it never contains text from the prompt."""


class InvalidPattern(DlpError, ValueError):
    pass


class DlpTimeout(DlpError):
    pass


class DlpUnavailable(DlpError):
    pass


@dataclass(frozen=True)
class Finding:
    """One sensitive span. The value itself is never stored: read it from the text with `text[start:end]`."""
    entity: str
    start: int
    end: int
    score: float
    source: str  # "native" | "presidio" | "custom"


# ---------------------------------------------------------------- checksums

def luhn_ok(digits: str) -> bool:
    total, flip = 0, False
    for ch in reversed(digits):
        d = ord(ch) - 48
        if flip:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        flip = not flip
    return total % 10 == 0


def iban_ok(value: str) -> bool:
    s = value.replace(" ", "")
    if not 15 <= len(s) <= 34 or not s[:2].isalpha() or not s[2:4].isdigit():
        return False
    moved = s[4:] + s[:4]
    try:
        return int("".join(str(int(c, 36)) for c in moved)) % 97 == 1
    except ValueError:
        return False


def entropy(value: str) -> float:
    if not value:
        return 0.0
    n = len(value)
    return -sum(c / n * math.log2(c / n) for c in Counter(value).values())


# ---------------------------------------------------------------- native detectors

_CARD_RX = re.compile(r"(?<![\d-])(?:\d{4}(?:[ -]\d{4}){2,3}(?:[ -]\d{1,4})?|3[47]\d{2}[ -]\d{6}[ -]\d{5}|\d{13,19})(?![\d-])")
_IBAN_RX = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b")
_EMAIL_RX = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
_IPV4_RX = re.compile(r"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?![\d.])")
_IPV6_RX = re.compile(r"(?<![0-9A-Za-z:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![0-9A-Za-z:])")
_URL_RX = re.compile(r"\bhttps?://[^\s<>\"'`)\]]+")
_SSN_RX = re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")
_PLACEHOLDER_SHAPE = re.compile(r"<[A-Z][A-Z0-9_]*_\d+(?:_[0-9a-f]{6})?>")


def _spans(rx: re.Pattern[str], text: str, entity: str, score: float, check: Callable[[str], bool] | None = None) -> list[Finding]:
    return [Finding(entity, m.start(), m.end(), score, "native") for m in rx.finditer(text) if check is None or check(m.group(0))]


def _cards(text: str) -> list[Finding]:
    out = []
    for m in _CARD_RX.finditer(text):
        raw = m.group(0)
        digits = re.sub(r"[ -]", "", raw)
        if digits[0] not in "23456" or len(set(digits)) == 1:
            continue
        if 13 <= len(digits) <= 19 and luhn_ok(digits):
            out.append(Finding("CREDIT_CARD", m.start(), m.end(), 1.0, "native"))
            continue
        groups = re.split(r"[ -]", raw)  # "4111 1111 1111 1111 12": the last group may belong to something else (an expiry date)
        if len(groups) in (4, 5) and 1 <= len(groups[-1]) <= 3 and len(groups[0]) == 4:
            head = raw[: raw.rfind(groups[-1]) - 1]
            hd = re.sub(r"[ -]", "", head)
            if 13 <= len(hd) <= 19 and luhn_ok(hd):
                out.append(Finding("CREDIT_CARD", m.start(), m.start() + len(head), 1.0, "native"))
    return out


def _ipv6_ok(s: str) -> bool:
    if s.count(":") < 2 or not any(c in "0123456789abcdefABCDEF" for c in s):
        return False
    try:
        ipaddress.IPv6Address(s)
    except ValueError:
        return False
    return "::" in s or s.count(":") == 7


def _ips(text: str) -> list[Finding]:
    out = _spans(_IPV4_RX, text, "IP_ADDRESS", 0.85)
    if ":" in text:
        out += _spans(_IPV6_RX, text, "IP_ADDRESS", 0.85, _ipv6_ok)
    return out


def _urls(text: str) -> list[Finding]:
    out = []
    for m in _URL_RX.finditer(text):
        end = m.end()
        while end > m.start() and text[end - 1] in ".,;:!?":
            end -= 1
        out.append(Finding("URL", m.start(), end, 0.6, "native"))
    return out


def _iban(text: str) -> list[Finding]:
    return _spans(_IBAN_RX, text, "IBAN_CODE", 0.95, iban_ok)


# Secret shapes: (entity, pattern, score, substrings of which at least one must be in the text for the pattern to be tried)
_SECRET_SHAPES: tuple[tuple[str, re.Pattern[str], float, tuple[str, ...]], ...] = (
    ("PRIVATE_KEY", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----[\s\S]{0,16384}?-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"), 1.0, ("PRIVATE KEY",)),
    ("AWS_ACCESS_KEY", re.compile(r"\b(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA|ANVA|AIPA)[A-Z0-9]{16}\b"), 1.0, ("AKIA", "ASIA", "AGPA", "AIDA", "AROA", "ANPA", "ANVA", "AIPA")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), 0.98, ("eyJ",)),
    ("GITHUB_TOKEN", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_[A-Za-z0-9_]{50,255})\b"), 1.0, ("gh", "github_pat_")),
    ("SLACK_TOKEN", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"), 1.0, ("xox",)),
    ("STRIPE_KEY", re.compile(r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}\b"), 1.0, ("k_live_", "k_test_")),
    ("GOOGLE_API_KEY", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), 1.0, ("AIza",)),
    ("ANTHROPIC_KEY", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}"), 1.0, ("sk-ant-",)),
    ("OPENAI_KEY", re.compile(r"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{20,}"), 0.98, ("sk-",)),
    ("BEARER_TOKEN", re.compile(r"\b[Bb]earer\s+[A-Za-z0-9._~+/=-]{20,}"), 0.9, ("earer",)),
)
_ASSIGN_RX = re.compile(
    r"""(?ix)\b(?P<key>[A-Za-z0-9_.-]*(?:password|passwd|pwd|passphrase|secret|api[_-]?key|apikey|access[_-]?key|auth[_-]?token|access[_-]?token|token))["']?\s*[:=]\s*["']?(?P<val>[^\s"'`,;&<>{}()\[\]]{8,})""")
_CONN_RX = re.compile(r"\b[A-Za-z][A-Za-z0-9+.-]{1,20}://(?P<cred>[^\s:/@]+:(?P<pw>[^\s@/]{3,})@[^\s/]+)")
_BENIGN_VALUES = re.compile(r"(?i)^(?:true|false|none|null|undefined|changeme|password|secret|example|xxx+|\*+|x{4,}|\$\{.*)$")


def _assignments(text: str) -> list[Finding]:
    out = []
    for m in _ASSIGN_RX.finditer(text):
        val = m.group("val")
        if val.isdigit() or _BENIGN_VALUES.match(val) or _PLACEHOLDER_SHAPE.fullmatch(val) or entropy(val) < GENERIC_SECRET_MIN_ENTROPY:
            continue
        key = m.group("key").lower()
        entity = "PASSWORD" if any(w in key for w in ("pass", "pwd")) else "API_KEY"
        out.append(Finding(entity, m.start("val"), m.end("val"), 0.8, "native"))
    return out


def _connection_strings(text: str) -> list[Finding]:
    if "://" not in text:
        return []
    return [Finding("CONNECTION_STRING", m.start("cred"), m.end("cred"), 0.9, "native") for m in _CONN_RX.finditer(text)
            if not _PLACEHOLDER_SHAPE.fullmatch(m.group("pw"))]


def _secrets(text: str) -> list[Finding]:
    out: list[Finding] = []
    for entity, rx, score, hints in _SECRET_SHAPES:
        if any(h in text for h in hints):
            out += [Finding(entity, m.start(), m.end(), score, "native") for m in rx.finditer(text)]
    if ":" in text or "=" in text:
        out += _assignments(text)
        out += _connection_strings(text)
    return out


_NATIVE_BY_ENTITY: dict[str, Callable[[str], list[Finding]]] = {
    "EMAIL_ADDRESS": lambda t: _spans(_EMAIL_RX, t, "EMAIL_ADDRESS", 0.95) if "@" in t else [],
    "IP_ADDRESS": _ips,
    "URL": lambda t: _urls(t) if "://" in t else [],
    "US_SSN": lambda t: _spans(_SSN_RX, t, "US_SSN", 0.85) if "-" in t else [],
    "CREDIT_CARD": _cards,
    "IBAN_CODE": _iban,
}


# ---------------------------------------------------------------- custom patterns

def _probes(pattern: str) -> list[str]:
    n = CUSTOM_PROBE_REPEAT
    chars = "".join(dict.fromkeys(c for c in pattern if c.isalnum()))[:3]
    probes = ["a" * n + "!", "x" * n + "!", "1" * n + "!", " " * n + "!", "ab" * n + "!", "a b " * n + "!", "a@" * n + "!", "." * n + "!"]
    if chars:
        probes.append(chars * n + "!")
    return probes


def compile_custom(pattern: str) -> "regex.Pattern[str]":
    """The compiled pattern, or `InvalidPattern` with a message fit for the editor. Rejects a pattern that is too long, does not compile, can match
    the empty string, or takes more than `CUSTOM_PROBE_TIMEOUT_S` on an adversarial probe (catastrophic backtracking)."""
    if not pattern or len(pattern) > MAX_PATTERN_CHARS:
        raise InvalidPattern(f"A pattern must be 1 to {MAX_PATTERN_CHARS} characters long.")
    try:
        rx = regex.compile(pattern)
    except regex.error as e:
        raise InvalidPattern(f"Not a valid regular expression: {e}") from e
    if rx.search(""):
        raise InvalidPattern("The pattern matches the empty string, so it would match everywhere. Make it match at least one character.")
    for probe in _probes(pattern):
        try:
            for m in rx.finditer(probe, timeout=CUSTOM_PROBE_TIMEOUT_S):
                if m.end() == m.start():
                    raise InvalidPattern("The pattern can match nothing at all (a zero-width match), so it would match everywhere. Make it match at least one character.")
        except TimeoutError as e:
            raise InvalidPattern("The pattern is too slow on some input (catastrophic backtracking). Simplify nested repeats such as (a+)+.") from e
    return rx


def validate_custom(patterns: Iterable[Any]) -> list[str]:
    """One message per invalid pattern, `name: reason`. Empty when all are fine. Accepts `CustomPattern` objects or dicts."""
    problems = []
    for p in patterns:
        name, pattern = (p["name"], p["pattern"]) if isinstance(p, dict) else (p.name, p.pattern)
        try:
            compile_custom(pattern)
        except InvalidPattern as e:
            problems.append(f"{name}: {e}")
    return problems


# ---------------------------------------------------------------- overlap resolution

def resolve(findings: list[Finding]) -> list[Finding]:
    """Non-overlapping findings in text order. Of two that overlap a pattern finding beats a language-model guess (a PERSON that swallows a password),
    then the longer wins, then the higher score, then the earlier one."""
    if len(findings) < 2:
        return list(findings)
    taken: list[Finding] = []
    starts: list[int] = []
    from bisect import bisect_left
    for f in sorted(findings, key=lambda f: (f.source == "presidio", -(f.end - f.start), -f.score, f.start)):
        i = bisect_left(starts, f.start)
        if i > 0 and taken[i - 1].end > f.start:
            continue
        if i < len(taken) and taken[i].start < f.end:
            continue
        taken.insert(i, f)
        starts.insert(i, f.start)
    return taken


def count_entities(findings: Iterable[Finding]) -> dict[str, int]:
    return dict(Counter(f.entity for f in findings))


# ---------------------------------------------------------------- Presidio

_presidio_lock = threading.Lock()
_presidio_engine: Any = None
_presidio_state: dict[str, Any] = {"state": "cold", "error": None, "warm_ms": None}
_presidio_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="presidio")
_warm_lock = threading.Lock()
_warm_future: Any = None


def _build_engine() -> Any:
    from presidio_analyzer import AnalyzerEngine, RecognizerRegistry
    from presidio_analyzer.nlp_engine import NlpEngineProvider
    from presidio_analyzer.predefined_recognizers import (
        CryptoRecognizer, MedicalLicenseRecognizer, NhsRecognizer, PhoneRecognizer, SpacyRecognizer, UsLicenseRecognizer, UsPassportRecognizer)

    nlp = NlpEngineProvider(nlp_configuration={"nlp_engine_name": "spacy", "models": [{"lang_code": "en", "model_name": PRESIDIO_MODEL}]}).create_engine()
    nlp.nlp["en"].disable_pipe("parser")  # the dependency parse is never read by the recognizers; leaving it out saves a third of the time
    registry = RecognizerRegistry(supported_languages=["en"])
    for recognizer in (SpacyRecognizer, PhoneRecognizer, UsPassportRecognizer, UsLicenseRecognizer, MedicalLicenseRecognizer, CryptoRecognizer, NhsRecognizer):
        registry.add_recognizer(recognizer(supported_language="en"))
    engine = AnalyzerEngine(nlp_engine=nlp, registry=registry, supported_languages=["en"])
    engine.analyze(text="Warm up: John Smith lives in Paris, call 415-555-0132.", language="en", entities=list(PRESIDIO_ONLY))
    return engine


def _engine() -> Any:
    global _presidio_engine
    if _presidio_engine is not None:
        return _presidio_engine
    if _presidio_state["state"] == "failed":
        raise DlpUnavailable(f"The PII analyzer is not available ({_presidio_state['error']}). An administrator can check the spaCy model {PRESIDIO_MODEL}.")
    with _presidio_lock:
        if _presidio_engine is None:
            started = time.perf_counter()
            _presidio_state.update(state="warming", error=None)
            try:
                _presidio_engine = _build_engine()
            except Exception as e:  # noqa: BLE001 - a missing model or a broken install: reported in the status, and every scan that needs it fails
                _presidio_state.update(state="failed", error=f"{type(e).__name__}: {str(e)[:200]}")
                raise DlpUnavailable(f"The PII analyzer could not start ({type(e).__name__}). An administrator can check the spaCy model {PRESIDIO_MODEL}.") from e
            _presidio_state.update(state="warm", warm_ms=round((time.perf_counter() - started) * 1000))
    return _presidio_engine


def warm_in_background() -> None:
    """Start building the analyzer on the worker thread and return at once (idempotent)."""
    global _warm_future
    with _warm_lock:
        if _presidio_engine is None and (_warm_future is None or _warm_future.done()):
            _warm_future = _presidio_pool.submit(_engine)


def analyzer_status() -> dict[str, Any]:
    return dict(_presidio_state)


def _chunks(text: str) -> Iterable[tuple[int, str]]:
    n = len(text)
    pos = 0
    while pos < n:
        end = min(n, pos + PRESIDIO_CHUNK_CHARS)
        if end < n:
            cut = max(text.rfind("\n", pos, end), text.rfind(" ", pos, end))
            if cut > pos:
                end = cut + 1
        yield pos, text[pos:end]
        pos = end


_EXPLICIT_DATE = re.compile(
    r"(?ix)\b\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}\b|\b\d{1,2}:\d{2}\b|\b\d{4}\b|"
    r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\W{0,3}\d{1,2}\b|"
    r"\b\d{1,2}(?:st|nd|rd|th)?\W{1,3}(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b")


def _plausible(entity: str, value: str) -> bool:
    """False for a language-model finding that is almost certainly not personal data: a product term, an acronym, an identifier or a number. Names and
    places never hold digits, dots or underscores; a DATE_TIME must be a stated date or time, not a plain number (10.5) or a phrase (last month)."""
    if value in PRODUCT_TERMS or not any(c.isalpha() or c.isdigit() for c in value):
        return False
    if entity in _NAME_ENTITIES:
        if any(c.isdigit() for c in value) or "." in value or "_" in value:
            return False
        if " " not in value and value.isupper() and len(value) <= ACRONYM_MAX_CHARS:
            return False
    elif entity == "DATE_TIME":
        return _EXPLICIT_DATE.search(value) is not None
    return True


def _trim(text: str, start: int, end: int) -> tuple[int, int]:
    while start < end and text[start] in SPAN_TRIM:
        start += 1
    while end > start and text[end - 1] in SPAN_TRIM:
        end -= 1
    return start, end


def _presidio_scan(text: str, entities: tuple[str, ...], deadline: float) -> list[Finding]:
    engine = _engine()
    out: list[Finding] = []
    for offset, chunk in _chunks(text):
        if time.monotonic() > deadline:
            raise DlpTimeout("The PII analyzer ran out of its time budget.")
        with _presidio_lock:
            results = engine.analyze(text=chunk, language="en", entities=list(entities), score_threshold=PRESIDIO_MIN_SCORE)
        for r in results:
            if r.score < PRESIDIO_ENTITY_MIN_SCORE.get(r.entity_type, PRESIDIO_MIN_SCORE):
                continue
            a, b = _trim(chunk, r.start, r.end)
            if _plausible(r.entity_type, chunk[a:b]):
                out.append(Finding(r.entity_type, offset + a, offset + b, round(float(r.score), 2), "presidio"))
    return out


# ---------------------------------------------------------------- the detector

class Detector:
    """Everything one policy's `DlpRules` detects. Build once per policy (`detector_for`); `scan` is thread-safe."""

    def __init__(self, rules: DlpRules) -> None:
        self.rules = rules
        wanted = set(rules.presidio_entities)
        native = [e for e in _NATIVE_BY_ENTITY if e in wanted]
        if rules.credit_cards and "CREDIT_CARD" not in native:
            native.append("CREDIT_CARD")
        self._native = tuple(_NATIVE_BY_ENTITY[e] for e in native)
        self._presidio = tuple(e for e in PRESIDIO_ONLY if e in wanted)
        self.secrets_enabled = rules.secrets
        self._secrets = rules.secrets
        self._custom = tuple((c.name.upper(), compile_custom(c.pattern)) for c in rules.custom)
        self._response_cards = rules.credit_cards or "CREDIT_CARD" in wanted

    @property
    def needs_presidio(self) -> bool:
        return bool(self._presidio)

    @property
    def active(self) -> bool:
        return bool(self._native or self._presidio or self._secrets or self._custom)

    def scan_cheap(self, text: str) -> list[Finding]:
        """Native and custom detectors only, resolved. No NLP."""
        return resolve(self._cheap_raw(text))

    def _cheap_raw(self, text: str) -> list[Finding]:
        found: list[Finding] = []
        if not text:
            return found
        for fn in self._native:
            found += fn(text)
        if self._secrets:
            found += _secrets(text)
        for name, rx in self._custom:
            try:
                found += [Finding(name, m.start(), m.end(), 0.9, "custom") for m in rx.finditer(text, timeout=CUSTOM_SCAN_TIMEOUT_S) if m.end() > m.start()]
            except TimeoutError as e:
                raise DlpTimeout(f"The custom pattern {name} ran out of time on this text.") from e
        return found

    def scan(self, text: str, *, deadline: float | None = None) -> list[Finding]:
        found = self._cheap_raw(text)
        if self._presidio and text:
            _engine()  # a cold start (loading the model) is not part of the scan's budget
            found += _presidio_scan(text, self._presidio, deadline if deadline is not None else time.monotonic() + PRESIDIO_BUDGET_S)
        return resolve(found)

    def scan_all(self, texts: list[str]) -> list[list[Finding]]:
        if self._presidio:
            _engine()
        deadline = time.monotonic() + PRESIDIO_BUDGET_S
        return [self.scan(t, deadline=deadline) for t in texts]

    async def ascan(self, texts: list[str]) -> list[list[Finding]]:
        """`scan_all` without blocking the event loop: small native-only work runs inline, the rest on the worker thread."""
        if not self._presidio and sum(len(t) for t in texts) <= INLINE_SCAN_CHARS:
            return [self.scan_cheap(t) for t in texts]
        loop = asyncio.get_running_loop()
        if self._presidio and _presidio_engine is None:
            warm_in_background()
            try:
                await asyncio.wait_for(asyncio.wrap_future(_warm_future), PRESIDIO_WARM_TIMEOUT_S)
            except asyncio.TimeoutError as e:
                raise DlpTimeout("The PII analyzer is still starting.") from e
        pool = _presidio_pool if self._presidio else None
        try:
            return await asyncio.wait_for(loop.run_in_executor(pool, self.scan_all, texts), PRESIDIO_BUDGET_S + 1)
        except asyncio.TimeoutError as e:
            raise DlpTimeout("The scan ran out of its time budget.") from e

    # ---- responses
    def scan_response(self, text: str, known: str = "") -> list[Finding]:
        """Secrets and card numbers only (what an answer must not leak). A value that is also in `known` (the prompt that was sent) is the user's own
        and is not a leak."""
        found: list[Finding] = []
        if self._secrets:
            found += _secrets(text)
        if self._response_cards:
            found += _cards(text)
        if known and found:
            found = [f for f in found if text[f.start:f.end] not in known]
        return resolve(found)

    def redact(self, texts: list[str], findings: list[list[Finding]] | None = None) -> tuple[list[str], dict[str, str]]:
        """(texts with each finding replaced by a placeholder, {placeholder: original value}). Same value, same placeholder within the call."""
        return redact(texts, findings if findings is not None else self.scan_all(texts))


_detectors: dict[str, Detector] = {}
_detectors_lock = threading.Lock()


def detector_for(rules: DlpRules) -> Detector:
    """The cached `Detector` of a policy's DLP rules (keyed by their canonical JSON hash, so every policy version builds one)."""
    key = hashlib.sha256(rules.model_dump_json().encode()).hexdigest()
    found = _detectors.get(key)
    if found is not None:
        return found
    built = Detector(rules)
    with _detectors_lock:
        if len(_detectors) >= DETECTOR_CACHE_SIZE:
            _detectors.pop(next(iter(_detectors)))
        _detectors[key] = built
    if built.needs_presidio:
        warm_in_background()
    return built


# ---------------------------------------------------------------- redaction

def mask(text: str, findings: list[Finding]) -> str:
    if not findings:
        return text
    out, pos = [], 0
    for f in findings:
        out.append(text[pos:f.start])
        out.append(MASK)
        pos = f.end
    out.append(text[pos:])
    return "".join(out)


def _placeholder_name(entity: str) -> str:
    return re.sub(r"[^A-Z0-9_]", "_", entity.upper())


def redact(texts: list[str], findings: list[list[Finding]]) -> tuple[list[str], dict[str, str]]:
    """Replace each finding with `<ENTITY_N>`. Returns (new texts, {placeholder: original value})."""
    nonce = f"_{secrets.token_hex(3)}" if any(_PLACEHOLDER_SHAPE.search(t) for t in texts) else ""
    by_value: dict[tuple[str, str], str] = {}
    counters: Counter[str] = Counter()
    mapping: dict[str, str] = {}
    out = []
    for text, found in zip(texts, findings):
        pieces, pos = [], 0
        for f in found:
            value = text[f.start:f.end]
            key = (f.entity, value)
            ph = by_value.get(key)
            if ph is None:
                name = _placeholder_name(f.entity)
                counters[name] += 1
                ph = f"<{name}_{counters[name]}{nonce}>"
                by_value[key] = ph
                mapping[ph] = value
            pieces.append(text[pos:f.start])
            pieces.append(ph)
            pos = f.end
        pieces.append(text[pos:])
        out.append("".join(pieces))
    return out, mapping


_restore_patterns: dict[tuple[str, ...], "re.Pattern[str]"] = {}


def _restore_pattern(keys: tuple[str, ...]) -> "re.Pattern[str]":
    rx = _restore_patterns.get(keys)
    if rx is None:
        if len(_restore_patterns) >= DETECTOR_CACHE_SIZE * 4:
            _restore_patterns.clear()
        rx = _restore_patterns[keys] = re.compile("|".join(re.escape(k) for k in sorted(keys, key=len, reverse=True)))
    return rx


def restore(text: str, mapping: dict[str, str]) -> str:
    """Put the original values back. One pass, so a value that itself looks like a placeholder is not replaced twice."""
    if not mapping or not text or "<" not in text:
        return text
    return _restore_pattern(tuple(mapping)).sub(lambda m: mapping[m.group(0)], text)


class StreamRestorer:
    """`restore` for text that arrives in chunks. A trailing fragment that could still grow into a placeholder (`<PER`, `<PERSON_`) is held back until the
    next chunk settles it, at most as many characters as the longest placeholder; `flush()` releases whatever is left at the end of the stream.
    `json_escape` restores values in their JSON string form (for tool call arguments, which are JSON text)."""

    def __init__(self, mapping: dict[str, str], *, json_escape: bool = False) -> None:
        import json
        self._mapping = {k: (json.dumps(v)[1:-1] if json_escape else v) for k, v in mapping.items()}
        self._keys = tuple(self._mapping)
        self._buf = ""

    def feed(self, chunk: str) -> str:
        if not self._keys:
            return chunk
        self._buf += chunk
        buf = self._buf
        cut = buf.rfind("<")
        if cut != -1:
            tail = buf[cut:]
            if any(k.startswith(tail) and k != tail for k in self._keys):
                head, self._buf = buf[:cut], tail
                return restore(head, self._mapping)
        self._buf = ""
        return restore(buf, self._mapping)

    def flush(self) -> str:
        rest, self._buf = self._buf, ""
        return restore(rest, self._mapping)


class StreamMasker:
    """Masks secrets and card numbers in an answer that arrives in chunks. Holds back a trailing window (`STREAM_HOLD_CHARS`, more while a private key
    block is still open) so a value split across chunks is found whole. `findings` lists what was masked."""

    def __init__(self, detector: Detector, known: str = "") -> None:
        self._detector = detector
        self._known = known
        self._buf = ""
        self.findings: list[Finding] = []

    def feed(self, chunk: str) -> str:
        self._buf += chunk
        return self._drain(final=False)

    def flush(self) -> str:
        return self._drain(final=True)

    def _drain(self, final: bool) -> str:
        buf = self._buf
        found = self._detector.scan_response(buf, self._known)
        cut = len(buf)
        if not final:
            cut = max(0, len(buf) - STREAM_HOLD_CHARS)
            for f in found:
                if f.start < cut < f.end:
                    cut = f.start
            if self._detector.secrets_enabled:
                for m in re.finditer(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----", buf):
                    if not any(f.start <= m.start() < f.end for f in found) and len(buf) - m.start() < STREAM_HOLD_PEM_CHARS:
                        cut = min(cut, m.start())
        done = [f for f in found if f.end <= cut]
        self.findings += done
        self._buf = buf[cut:]
        return mask(buf[:cut], done)


class StreamScanner:
    """Flags secrets and card numbers in an answer that arrives in chunks without changing it. `findings` lists each one once."""

    def __init__(self, detector: Detector, known: str = "") -> None:
        self._detector = detector
        self._known = known
        self._buf = ""
        self._base = 0
        self._fresh = 0
        self._seen: set[tuple[str, int]] = set()
        self.findings: list[Finding] = []

    def feed(self, chunk: str) -> None:
        self._buf += chunk
        self._fresh += len(chunk)
        if self._fresh >= STREAM_SCAN_EVERY:
            self._scan()

    def flush(self) -> None:
        if self._fresh:
            self._scan()

    def _scan(self) -> None:
        self._fresh = 0
        for f in self._detector.scan_response(self._buf, self._known):
            key = (f.entity, self._base + f.end)
            if key not in self._seen:
                self._seen.add(key)
                self.findings.append(f)
        if len(self._buf) > STREAM_SCAN_WINDOW:
            drop = len(self._buf) - STREAM_SCAN_WINDOW
            self._buf, self._base = self._buf[drop:], self._base + drop
