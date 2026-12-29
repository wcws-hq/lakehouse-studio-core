# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Personal data detection: sample text columns through the governed engine, run Presidio over the sample and keep only counts.

What is stored per scan, table and column: the entity type, how many sampled values contained it, how many values were sampled and the
confidence (max and average). The sampled text, the detected text and its position never leave `_count_hits`; nothing here logs, stores,
audits or returns them. Scans run as the person who started them (or the table owner for schedules), so row filters and column masks
apply to the sample: a masked column is scanned as masked.

The NLP engine (spaCy `en_core_web_sm`, already installed) is created once on first use. Nothing is downloaded and no network call is made:
the e-mail validator's public suffix list comes from the snapshot bundled with `tldextract`.
"""
import logging
import re
import threading
from collections import Counter
from typing import Any, Iterable

from app import diagnostics
from app.engines import EngineError
from app.quality import common, scheduler
from app.quality.common import QualityError
from app.stores import catalog as catalog_store
from app.stores import pii as store
from app.stores import policies as policy_store

log = logging.getLogger("uvicorn.error")

DEFAULT_THRESHOLD = 0.5
DEFAULT_SAMPLE = 500
MAX_SAMPLE = 5000
DEFAULT_RATIO = 0.2
DEFAULT_MAX_COLUMNS = 50
MAX_COLUMNS = 200
VALUE_CAP = 500  # characters of a value that are analysed
MAX_CELLS = 100_000  # sampled values held in memory at once (rows times columns); wider tables are sampled in several statements
CERTAIN_HITS = 3  # hits that classify a column for entities with a checksum or strict pattern, whatever the ratio
NOTIFY_EVERY_MS = 24 * 3600 * 1000

# id -> (label, tag key, suggested mask kind, why that mask, validated by pattern or checksum, on by default)
_ENTITY_ROWS: list[tuple[str, str, str, str, str, bool, bool]] = [
    ("EMAIL_ADDRESS", "Email address", "pii.email", "email", "Keeps the first letter and the domain.", True, True),
    ("PHONE_NUMBER", "Phone number", "pii.phone", "partial", "Keeps the first and last digit.", False, True),
    ("US_SSN", "US social security number", "pii.ssn", "partial", "Keeps the first and last digit.", True, True),
    ("CREDIT_CARD", "Credit card number", "pii.credit_card", "partial", "Keeps the first and last digit; the number passes a Luhn check.", True, True),
    ("IBAN_CODE", "IBAN", "pii.iban", "partial", "Keeps the country code start and the last character.", True, True),
    ("IP_ADDRESS", "IP address", "pii.ip", "hash", "Hashed values still join and group.", False, True),
    ("PERSON", "Person name", "pii.person_name", "partial", "Keeps the first and last letter; names are found by a language model, so check the result.", False, True),
    ("LOCATION", "Location", "pii.location", "partial", "Places and addresses; found by a language model, expect false positives.", False, False),
    ("URL", "URL", "pii.url", "hash", "Web addresses can carry identifiers.", False, False),
    ("NRP", "Nationality, religion or political group", "pii.nrp", "redact", "Special category data; found by a language model.", False, False),
    ("CRYPTO", "Crypto wallet", "pii.crypto", "hash", "Bitcoin addresses.", True, False),
    ("MAC_ADDRESS", "MAC address", "pii.mac_address", "hash", "Device identifiers.", False, False),
    ("MEDICAL_LICENSE", "Medical license", "pii.medical_license", "redact", "US DEA numbers.", True, False),
    ("UK_NHS", "UK NHS number", "pii.nhs", "redact", "Health identifier.", True, False),
    ("US_BANK_NUMBER", "US bank account number", "pii.bank_account", "partial", "Keeps the first and last digit.", False, False),
    ("US_DRIVER_LICENSE", "US driver license", "pii.driver_license", "partial", "Keeps the first and last character.", False, False),
    ("US_ITIN", "US taxpayer identification number", "pii.itin", "partial", "Keeps the first and last digit.", True, False),
    ("US_PASSPORT", "US passport number", "pii.passport", "partial", "Keeps the first and last character.", False, False),
]
ENTITIES: dict[str, dict[str, Any]] = {
    r[0]: {"id": r[0], "label": r[1], "tag": r[2], "mask": r[3], "mask_note": r[4], "validated": r[5], "default": r[6]} for r in _ENTITY_ROWS
}
DEFAULT_ENTITIES = [e for e, v in ENTITIES.items() if v["default"]]

_TEXT_TYPE = re.compile(r"^(VARCHAR|TEXT|STRING|CHAR|BPCHAR|CHARACTER|NVARCHAR|NCHAR|CITEXT|CLOB)\b", re.I)
_WORDS = re.compile(r"[A-Za-z][a-z]*|[A-Z]+(?![a-z])")

_analyzer: Any = None
_analyzer_lock = threading.Lock()
_run_lock = threading.Lock()  # spaCy pipelines are not safe to share between threads: one analysis at a time


# ---------------------------------------------------------------- options

def options() -> dict[str, Any]:
    return {
        "entities": list(ENTITIES.values()),
        "defaults": {"entities": DEFAULT_ENTITIES, "threshold": DEFAULT_THRESHOLD, "sample_size": DEFAULT_SAMPLE, "ratio": DEFAULT_RATIO, "max_columns": DEFAULT_MAX_COLUMNS},
        "limits": {"max_sample_size": MAX_SAMPLE, "max_columns": MAX_COLUMNS, "value_cap": VALUE_CAP, "certain_hits": CERTAIN_HITS},
    }


def normalize(raw: dict[str, Any]) -> dict[str, Any]:
    """Scan settings with defaults filled in and every number clamped, or QualityError for an unknown entity."""
    entities = raw.get("entities") or DEFAULT_ENTITIES
    unknown = [e for e in entities if e not in ENTITIES]
    if unknown:
        raise QualityError(f"unknown entity type: {', '.join(str(u)[:40] for u in unknown)}")

    def num(key: str, default: float, lo: float, hi: float) -> float:
        v = raw.get(key)
        try:
            return min(hi, max(lo, float(v))) if v is not None else default
        except (TypeError, ValueError) as e:
            raise QualityError(f"{key} must be a number") from e

    return {
        "entities": [e for e in ENTITIES if e in set(entities)],
        "threshold": round(num("threshold", DEFAULT_THRESHOLD, 0.1, 1.0), 3),
        "sample_size": int(num("sample_size", DEFAULT_SAMPLE, 1, MAX_SAMPLE)),
        "ratio": round(num("ratio", DEFAULT_RATIO, 0.01, 1.0), 3),
        "max_columns": int(num("max_columns", DEFAULT_MAX_COLUMNS, 1, MAX_COLUMNS)),
    }


# ---------------------------------------------------------------- Presidio

def _engine():
    """The analyzer, built on first use. Raises QualityError when the language model is not installed instead of letting Presidio download it."""
    global _analyzer
    with _analyzer_lock:
        if _analyzer is not None:
            return _analyzer
        import spacy.util
        if not spacy.util.is_package("en_core_web_sm"):
            raise QualityError("the spaCy model en_core_web_sm is not installed", 503)
        import tldextract.tldextract as tld
        tld.TLD_EXTRACTOR = tld.TLDExtract(suffix_list_urls=(), cache_dir=None)  # bundled snapshot only, never fetch the list
        logging.getLogger("presidio-analyzer").setLevel(logging.ERROR)
        from presidio_analyzer import AnalyzerEngine, BatchAnalyzerEngine, RecognizerRegistry
        from presidio_analyzer.nlp_engine import NlpEngineProvider

        nlp = NlpEngineProvider(nlp_configuration={"nlp_engine_name": "spacy", "models": [{"lang_code": "en", "model_name": "en_core_web_sm"}]}).create_engine()
        registry = RecognizerRegistry(supported_languages=["en"])
        registry.load_predefined_recognizers(nlp_engine=nlp, languages=["en"])
        _analyzer = BatchAnalyzerEngine(AnalyzerEngine(nlp_engine=nlp, registry=registry, supported_languages=["en"]))
        return _analyzer


def _context_words(column: str) -> list[str]:
    """Words of the column name (`customer_phone`, `ssnNumber`), which Presidio uses to raise confidence for fitting entity types."""
    return [w.lower() for w in _WORDS.findall(column)][:8]


def _count_hits(column: str, values: Iterable[str], entities: list[str], threshold: float) -> dict[str, list[float]]:
    """{entity: [values with a hit, highest score, sum of best scores]} for one column. Detected text is dropped inside this function."""
    counts = Counter(v for v in values if v)
    if not counts:
        return {}
    texts = list(counts)
    out: dict[str, list[float]] = {}
    with _run_lock:
        results = _engine().analyze_iterator(texts, language="en", batch_size=32, entities=entities, score_threshold=threshold, context=_context_words(column))
    for text, found in zip(texts, results):
        best: dict[str, float] = {}
        for r in found:
            best[r.entity_type] = max(best.get(r.entity_type, 0.0), float(r.score))
        for entity, score in best.items():
            acc = out.setdefault(entity, [0.0, 0.0, 0.0])
            acc[0] += counts[text]
            acc[1] = max(acc[1], score)
            acc[2] += score * counts[text]
    return out


# ---------------------------------------------------------------- scanning

def is_text(type_name: str) -> bool:
    return bool(_TEXT_TYPE.match(type_name.strip()))


def _band(ratio: float, validated_hits: bool) -> str:
    if ratio >= 0.6:
        return "high"
    if ratio >= 0.3 or validated_hits:
        return "medium"
    return "low"


def _classify(entity: str, hits: int, checked: int, ratio_min: float) -> tuple[bool, str]:
    ratio = hits / checked if checked else 0.0
    certain = ENTITIES[entity]["validated"] and hits >= CERTAIN_HITS
    return (ratio >= ratio_min or certain), _band(ratio, certain)


def _sample_sql(eng: Any, fqn: str, cols: list[str], n: int) -> list[str]:
    select = ", ".join(f"substr({common.quote(c)}, 1, {VALUE_CAP})" for c in cols)
    base = f"select {select} from {common.table_ref(fqn)}"
    if getattr(eng, "name", "") == "duckdb":
        return [f"{base} using sample {n} rows", f"{base} limit {n}"]
    return [f"{base} limit {n}"]


def _sample(eng: Any, fqn: str, cols: list[str], n: int):
    last: Exception | None = None
    for sql in _sample_sql(eng, fqn, cols, n):
        try:
            return eng.execute(sql, n)
        except EngineError as e:
            last = e
    raise last  # type: ignore[misc]


def start(fqn: str, engine: str | None, settings: dict[str, Any], trigger: str, run_by: str | None) -> int:
    """Record a running scan after checking the table exists for the current principal and that no row filter or column mask limits them on it: a scan of a masked
    or filtered view would be stored as what the table holds. The caller then runs `run` on a worker."""
    eng = common.engine(engine)
    common.table_kind(eng, fqn)
    common.require_whole_table(fqn, "a scan")
    scan_id = store.start_scan(fqn, engine or "", trigger, run_by, settings, common.now_ms())
    if scan_id is None:
        raise QualityError("a scan of this table is already running", 409)
    return scan_id


def run(scan_id: int, fqn: str, engine: str | None, settings: dict[str, Any]) -> None:
    """Execute a scan recorded by `start` as the current principal and store its counts. Never raises."""
    try:
        eng = common.engine(engine)
        cols = common.require_columns(eng, fqn)
        text_cols = [c for c in cols if is_text(c["type"])]
        skipped = [{"name": c["name"], "type": c["type"], "reason": "not a text column"} for c in cols if not is_text(c["type"])]
        for c in text_cols[settings["max_columns"]:]:
            skipped.append({"name": c["name"], "type": c["type"], "reason": "over the column limit"})
        text_cols = text_cols[: settings["max_columns"]]
        if not text_cols:
            store.finish_scan(scan_id, status="success", now=common.now_ms(), skipped=skipped)
            return
        findings: list[dict[str, Any]] = []
        scanned: list[dict[str, Any]] = []
        rows_sampled, governed = 0, False
        per_query = max(1, MAX_CELLS // settings["sample_size"])  # columns per sampling statement: the sample held in memory stays at MAX_CELLS values
        for start in range(0, len(text_cols), per_query):
            batch = text_cols[start:start + per_query]
            res = _sample(eng, fqn, [c["name"] for c in batch], settings["sample_size"])
            rows_sampled, governed = max(rows_sampled, len(res.rows)), governed or res.governed
            for i, c in enumerate(batch):
                values = [str(r[i]).strip() for r in res.rows if r[i] is not None and str(r[i]).strip()]
                hits = _count_hits(c["name"], values, settings["entities"], settings["threshold"])
                scanned.append({"name": c["name"], "type": c["type"], "values": len(values)})
                for entity, (n, top, total) in hits.items():
                    classified, band = _classify(entity, int(n), len(values), settings["ratio"])
                    findings.append({"column": c["name"], "entity": entity, "hit_count": int(n), "sample_size": len(values), "max_score": round(top, 3),
                                     "avg_score": round(total / n, 3), "classified": classified, "band": band})
        store.finish_scan(scan_id, status="success", now=common.now_ms(), rows_sampled=rows_sampled, governed=governed, columns=scanned, skipped=skipped, findings=findings)
    except (QualityError, EngineError, LookupError) as e:
        store.finish_scan(scan_id, status="failed", now=common.now_ms(), error=str(e)[:300])
    except Exception as e:  # noqa: BLE001 - the message of a library error could quote the text being analysed, so only its type is kept
        diagnostics.capture("background", f"Personal data scan failed ({type(e).__name__})", source="quality.run", group=f"pii-scan:{fqn}", context={"scan_id": scan_id, "kind": "pii"})
        log.warning("personal data scan %s failed: %s", scan_id, type(e).__name__)
        store.finish_scan(scan_id, status="failed", now=common.now_ms(), error=f"scan failed ({type(e).__name__})")


# ---------------------------------------------------------------- reading results

def _pairs(scan: dict[str, Any] | None) -> set[tuple[str, str]]:
    return {(f["column"], f["entity"]) for f in (scan or {}).get("findings", []) if f["classified"]}


def diff(current: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any] | None:
    """What changed between two scans of one table, as (column, entity) pairs."""
    if previous is None:
        return None
    now, before = _pairs(current), _pairs(previous)
    cols_before = {c for c, _ in before}
    cols_now = {c for c, _ in now}
    return {
        "previous_id": previous["id"],
        "new": [{"column": c, "entity": e, "new_column": c not in cols_before} for c, e in sorted(now - before)],
        "gone": [{"column": c, "entity": e, "gone_column": c not in cols_now} for c, e in sorted(before - now)],
    }


def hide_stats(scan: dict[str, Any]) -> dict[str, Any]:
    """The scan without the counts and confidences: for a caller a mask or row filter applies to, who must not learn values from a stored aggregate."""
    return {**scan, "findings": [{**f, "hit_count": None, "sample_size": None, "max_score": None, "avg_score": None} for f in scan["findings"]],
            "columns": [{**c, "values": None} for c in scan["columns"]], "rows_sampled": None, "stats_hidden": True}


def view(fqn: str, scan: dict[str, Any], principal: dict[str, Any]) -> dict[str, Any]:
    d = diff(scan, store.latest_scan(fqn, before=scan["id"]))
    hidden = common.numbers_hidden(principal, fqn)  # the counts and values come from the data: they need SELECT and no policy on the table
    out = hide_stats(scan) if hidden else {**scan, "stats_hidden": False}
    return {**out, "diff": d}


def policies_link(fqn: str) -> str:
    c, s, t = common.split_fqn(fqn)
    from urllib.parse import quote
    return f"/catalog?obj={quote('/'.join((c, s, t)), safe='')}&tab=policies"


def table_tags(fqn: str) -> dict[str, dict[str, str]]:
    """{column: {tag key: value}} of the pii.* column tags of a table."""
    out: dict[str, dict[str, str]] = {}
    for col, tags in catalog_store.column_tags(fqn).items():
        mine = {t["key"]: t["value"] for t in tags if t["key"].startswith("pii.")}
        if mine:
            out[col] = mine
    return out


def suggestions(fqn: str, scan: dict[str, Any] | None) -> dict[str, Any]:
    """Tags to apply and masks to create, from the classified findings of a scan. Masks are advice with a link, never created here."""
    if not scan:
        return {"tags": [], "masks": [], "policies_link": policies_link(fqn)}
    tagged = table_tags(fqn)
    tags = []
    for f in scan["findings"]:
        if not f["classified"]:
            continue
        key = ENTITIES[f["entity"]]["tag"]
        tags.append({"column": f["column"], "entity": f["entity"], "tag_key": key, "tag_value": f["band"], "applied": tagged.get(f["column"], {}).get(key) == f["band"]})
    by_tag: dict[str, dict[str, Any]] = {}
    masks = policy_store.list_column_masks()
    for t in tags:
        e = ENTITIES[t["entity"]]
        m = by_tag.setdefault(t["tag_key"], {"entity": t["entity"], "tag_key": t["tag_key"], "mask_kind": e["mask"], "why": e["mask_note"], "columns": [], "existing": None})
        m["columns"].append(t["column"])
        if m["existing"] is None:
            for pol in masks:
                direct = pol["target"] == "column" and pol["fqn"].lower() == fqn.lower() and pol["column"] == t["column"]
                by_tagged = pol["target"] == "tag" and pol["tag_key"] == t["tag_key"] and pol["tag_value"] in ("", t["tag_value"])
                if direct or by_tagged:
                    m["existing"] = {"id": pol["id"], "name": pol["name"], "enabled": pol["enabled"], "scope": "tag" if by_tagged else "column", "kind": pol["mask"].get("kind")}
                    break
    return {"tags": tags, "masks": list(by_tag.values()), "policies_link": policies_link(fqn)}


# ---------------------------------------------------------------- apply tags

def apply_tags(fqn: str, scan: dict[str, Any], columns: list[str]) -> list[dict[str, Any]]:
    """Merge `pii.<entity>` tags (value: confidence band) for the classified findings of `columns` into their existing column tags.
    The catalog replaces every tag of a target on write, so the current tags are read first."""
    from app.governance import data_policy

    by_col: dict[str, dict[str, str]] = {}
    for f in scan["findings"]:
        if f["classified"] and f["column"] in columns:
            by_col.setdefault(f["column"], {})[ENTITIES[f["entity"]]["tag"]] = f["band"]
    missing = [c for c in columns if c not in by_col]
    if missing:
        raise QualityError(f"no classified findings for column {missing[0][:80]} in scan {scan['id']}")
    current = catalog_store.column_tags(fqn)
    data_policy.check_governed_values({k: v for tags in by_col.values() for k, v in tags.items()})
    applied = []
    for col, new in by_col.items():
        merged = {t["key"]: t["value"] for t in current.get(col, [])}
        merged.update(new)
        catalog_store.set_tags(f"{fqn}#{col}", [{"key": k, "value": v} for k, v in merged.items()])
        applied.append({"column": col, "tags": new})
    data_policy.forget_tags()
    return applied


# ---------------------------------------------------------------- schedule

def next_run(cron: str | None, timezone: str, enabled: bool, after_ms: int) -> int | None:
    return scheduler.next_fire(cron, timezone, after_ms) if cron and enabled else None


def _untagged_new(fqn: str, scan: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, list[str]]:
    """{column: [entity tag keys]} classified in this scan, not classified in the one before and not carrying a pii.* tag yet."""
    before = {c for c, _ in _pairs(previous)}
    tagged = table_tags(fqn)
    out: dict[str, list[str]] = {}
    for col, entity in sorted(_pairs(scan)):
        if col not in before and col not in tagged:
            out.setdefault(col, []).append(ENTITIES[entity]["tag"].removeprefix("pii."))
    return out


def scheduled_scan(fqn: str, engine: str | None, settings: dict[str, Any], owner: str | None) -> None:
    """One scheduled rescan; runs as the table's owner on the scheduler pool."""
    try:
        scan_id = start(fqn, engine, settings, "schedule", owner)
    except QualityError as e:
        if e.status == 404:  # the table was dropped or renamed: its schedule has nothing left to scan
            store.delete_config(fqn)
            log.info("personal data schedule of %s removed: the table no longer exists", fqn)
        elif e.status != 409:  # 409: the previous scan of this table is still running; anything else (a data policy now limits the owner) shows in the scan history
            _record_failed(fqn, engine, settings, owner, str(e))
        return
    run(scan_id, fqn, engine, settings)
    scan = store.get_scan(scan_id)
    if not scan or scan["status"] != "success":
        return
    new = _untagged_new(fqn, scan, store.latest_scan(fqn, before=scan_id))
    cfg = store.get_config(fqn)
    now = common.now_ms()
    if not new or (cfg and cfg.get("last_notified_at") and now - cfg["last_notified_at"] < NOTIFY_EVERY_MS):
        return
    names = ", ".join(f"{c} ({'/'.join(e)})" for c, e in list(new.items())[:10])
    more = f" and {len(new) - 10} more" if len(new) > 10 else ""
    common.notify("pii.found", f"Sensitive data found in {fqn}", f"{len(new)} column(s) look like personal data and carry no tag yet: {names}{more}.",
                  f"/quality/pii?table={fqn}", common.owner_of(fqn) or owner, kind="warning")
    store.mark_notified(fqn, now)


def _record_failed(fqn: str, engine: str | None, settings: dict[str, Any], owner: str | None, message: str) -> None:
    """A scheduled scan that could not start is recorded as a failed scan with that message; nothing was read."""
    now = common.now_ms()
    scan_id = store.start_scan(fqn, engine or "", "schedule", owner, settings, now)
    if scan_id is not None:
        store.finish_scan(scan_id, status="failed", now=now, error=message[:300])


def _record_gone(cfg: dict[str, Any], settings: dict[str, Any], message: str) -> None:
    """A scheduled scan whose owner no longer exists is recorded as a failed scan with that message."""
    _record_failed(cfg["fqn"], cfg["engine"], settings, cfg["owner"], message)


_BOOT = common.now_ms()
_recovered = False


def tick(now: int) -> None:
    global _recovered
    if not _recovered:
        _recovered = True
        store.fail_interrupted(_BOOT)  # scans left running by a previous process can never finish
    for cfg in store.due_configs(now):
        fqn = cfg["fqn"]
        nxt = scheduler.next_fire(cfg["cron"], cfg["timezone"], now)
        store.set_next_run(fqn, nxt)  # advance first so a slow scan is never started twice for one slot
        if scheduler.is_stale(cfg["next_run_at"], now):
            continue
        settings = {k: cfg[k] for k in ("entities", "threshold", "sample_size", "ratio", "max_columns")}
        scheduler.submit(cfg["owner"], scheduled_scan, fqn, cfg["engine"] or None, settings, cfg["owner"], gone=lambda message, c=cfg, s=settings: _record_gone(c, s, message))


def init() -> None:
    scheduler.register("pii", tick)
