# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Data contracts: validation, versioning, schema drift classification, freshness and expectation checks, consumers and the scheduled check.

A contract describes what a table promises its readers: ordered columns (name, type, nullable), expectations, a freshness SLA, an owner.
Every content change is an immutable version; `bump` decides the semantic version from what changed. `compare` classifies how the live
table differs from the contract. All SQL goes through the governed engine, so row filters and masks apply to the running principal
(the caller for requests, the table owner for scheduled checks). Stored reports never hold cell values; the aggregates they do hold
(latest timestamp, observed expectation values) are hidden at read time from principals a data policy restricts (`redact`).

Breaking-change rules (documented in the UI too):
* removed column, table gone, nullable flag differs (either direction), non-widening type change: breaking
* widening type change (see `type_relation`): drift. New column not in the contract: drift (info when the contract allows additional columns)
* column order change among the shared columns: info
* freshness SLA exceeded and failed `error` expectations: breaking; failed `warn` expectations: drift
Versions: a contract edit that removes a column or an expectation, changes a column type non-widening, flips nullability, or removes or loosens
the freshness SLA is a major bump; adding a column or expectation, a widening type change, changing an expectation or tightening or adding
the SLA is minor; everything else (description, owner, status, schedule, consumers, pii flags, column notes) is patch.
"""
import logging
import re
from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import quote as urlquote

from app import lineagegraph
from app.engines import EngineError
from app.governance.rewrite import DataPolicyDenied
from app.quality import common, expectations, runner, scheduler
from app.quality.common import QualityError
from app.stores import catalog as catalog_store
from app.stores import contracts as store

log = logging.getLogger("uvicorn.error")

STATUSES = ("draft", "active", "deprecated")
DEFAULT_SCHEDULE = "0 6 * * *"
DAY_MS = 86_400_000
CONSUMER_DEPTH = 3
MAX_CONSUMERS = 100
MAX_COLUMNS = 2000
MAX_EXPECTATIONS = 500
MAX_TEXT = 2000
FAIL_ON = ("breaking", "drift", "any")
SEVERITY_RANK = {"info": 0, "drift": 1, "breaking": 2}
BUMP_RANK = {"patch": 0, "minor": 1, "major": 2}


# ---------------------------------------------------------------- column types

_INT = ["TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT"]
_UINT = ["UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT", "UHUGEINT"]
_TS = ["TIMESTAMP_S", "TIMESTAMP_MS", "TIMESTAMP", "TIMESTAMP_NS"]
_ALIAS = {"INT": "INTEGER", "INT4": "INTEGER", "SIGNED": "INTEGER", "INT2": "SMALLINT", "SHORT": "SMALLINT", "INT1": "TINYINT", "INT8": "BIGINT",
          "LONG": "BIGINT", "FLOAT4": "FLOAT", "REAL": "FLOAT", "FLOAT8": "DOUBLE", "DOUBLE PRECISION": "DOUBLE", "STRING": "VARCHAR",
          "TEXT": "VARCHAR", "CHARACTER VARYING": "VARCHAR", "NUMERIC": "DECIMAL", "BOOL": "BOOLEAN", "DATETIME": "TIMESTAMP"}
_SHAPE = re.compile(r"^([A-Z_ ]+?)\s*(?:\(\s*([0-9, ]*)\s*\))?$")


def _parse_type(t: str) -> tuple[str, list[int]] | None:
    m = _SHAPE.match(" ".join(t.upper().split()))
    if not m:
        return None
    base = _ALIAS.get(m.group(1).strip(), m.group(1).strip())
    params = [int(x) for x in re.findall(r"\d+", m.group(2) or "")]
    return base, params


def _decimal(params: list[int]) -> tuple[int, int]:
    """(precision, scale) of DECIMAL parameters; a bare DECIMAL is DECIMAL(18,3) as in DuckDB."""
    return (params[0], params[1]) if len(params) >= 2 else (params[0], 0) if params else (18, 3)


def type_relation(old: str, new: str) -> str:
    """How a column type changed: `same`, `widening` (every old value still fits and means the same) or `breaking`.

    Widening: wider integer (signed ladder TINYINT..HUGEINT, unsigned ladder, unsigned to a strictly larger signed type), FLOAT to DOUBLE,
    integers up to INTEGER to DOUBLE, DECIMAL with at least the same scale and integer digits, longer or unbounded VARCHAR, DATE to a
    timestamp, and finer timestamp precision (TIMESTAMP_S to MS to TIMESTAMP to NS). Anything else, including narrowing and nested types, is breaking.
    """
    a, b = _parse_type(old), _parse_type(new)
    if " ".join(old.upper().split()) == " ".join(new.upper().split()) or (a is not None and a == b):
        return "same"
    if a is None or b is None:
        return "breaking"
    (ab, ap), (bb, bp) = a, b
    if ab == bb:
        if ab == "DECIMAL":
            p1, s1 = _decimal(ap)
            p2, s2 = _decimal(bp)
            return "widening" if s2 >= s1 and p2 - s2 >= p1 - s1 else "breaking"
        if ab == "VARCHAR":
            n1, n2 = (ap[0] if ap else None), (bp[0] if bp else None)
            return "widening" if n2 is None or (n1 is not None and n2 >= n1) else "breaking"
        return "breaking"
    for ladder in (_INT, _UINT, _TS):
        if ab in ladder and bb in ladder:
            return "widening" if ladder.index(bb) > ladder.index(ab) else "breaking"
    if ab in _UINT and bb in _INT and _INT.index(bb) > _UINT.index(ab):
        return "widening"
    if bb == "DOUBLE" and (ab == "FLOAT" or ab in _INT[:3]):
        return "widening"
    if ab == "DATE" and bb in _TS:
        return "widening"
    return "breaking"


# ---------------------------------------------------------------- validation

def _text(value: Any, label: str, limit: int = MAX_TEXT) -> str:
    text = str(value or "").strip()
    if len(text) > limit:
        raise QualityError(f"{label} is longer than {limit} characters")
    return text


def normalize(body: dict[str, Any], engine: str) -> dict[str, Any]:
    """The content of a contract from request fields, validated; QualityError says what to fix. `body` keys: schema, expectations,
    freshness_sla, owner, description, status, schedule, timezone, allow_additional_columns, consumers_manual."""
    cols_in = body.get("schema") or []
    if not isinstance(cols_in, list) or not cols_in:
        raise QualityError("A contract needs at least one column")
    if len(cols_in) > MAX_COLUMNS:
        raise QualityError(f"A contract holds at most {MAX_COLUMNS} columns")
    columns: list[dict[str, Any]] = []
    seen: set[str] = set()
    for c in cols_in:
        name = _text(c.get("name"), "Column name", 200)
        ctype = _text(c.get("type"), f"Type of {name or 'column'}", 200)
        if not name or not ctype:
            raise QualityError("Every column needs a name and a type")
        if name in seen:
            raise QualityError(f"Column {name} appears twice")
        seen.add(name)
        columns.append({"name": name, "type": ctype, "nullable": bool(c.get("nullable", True)),
                        "description": _text(c.get("description"), f"Description of {name}", 500), "pii": bool(c.get("pii", False))})
    exps_in = body.get("expectations") or []
    if len(exps_in) > MAX_EXPECTATIONS:
        raise QualityError(f"A contract holds at most {MAX_EXPECTATIONS} expectations")
    exps = [expectations.validate(e, columns, engine) for e in exps_in]
    ids = [e["id"] for e in exps]
    if len(set(ids)) != len(ids):
        raise QualityError("Two expectations share an id")
    sla = body.get("freshness_sla")
    if sla:
        column = _text(sla.get("column"), "Freshness column", 200)
        if column not in seen:
            raise QualityError("Choose the date or timestamp column for the freshness SLA" if not column else f"The freshness column {column} is not a column of the contract")
        ctype = next(c["type"] for c in columns if c["name"] == column)
        if not (expectations.is_time(ctype) or expectations.is_text(ctype)):
            raise QualityError(f"The freshness column {column} is {ctype}: use a date or timestamp column (or text holding ISO dates)")
        try:
            hours = float(sla.get("max_age_hours"))
        except (TypeError, ValueError):
            raise QualityError("The freshness SLA needs max_age_hours as a number") from None
        if not 0 < hours <= 24 * 3650:
            raise QualityError("max_age_hours must be greater than 0 and at most 87600")
        sla = {"column": column, "max_age_hours": hours}
    else:
        sla = None
    status = body.get("status") or "draft"
    if status not in STATUSES:
        raise QualityError(f"status must be one of {', '.join(STATUSES)}")
    schedule = " ".join(str(body.get("schedule") or "").split()) or None
    tz = str(body.get("timezone") or "UTC")
    if schedule:
        try:
            scheduler.validate(schedule, tz, firing=status == "active")  # only an active contract is checked on its schedule
        except ValueError as e:
            raise QualityError(f"Schedule: {e}") from e
    consumers = []
    for m in body.get("consumers_manual") or []:
        name = _text(m.get("name"), "Consumer name", 200)
        if not name:
            raise QualityError("Every consumer needs a name")
        consumers.append({"name": name, "contact": _text(m.get("contact"), "Consumer contact", 200), "note": _text(m.get("note"), "Consumer note", 500)})
    return {"description": _text(body.get("description"), "Description"), "owner": _text(body.get("owner"), "Owner", 200), "status": status,
            "schedule": schedule, "timezone": tz, "allow_additional": bool(body.get("allow_additional_columns", False)), "columns": columns,
            "expectations": exps, "freshness_sla": sla, "consumers_manual": consumers}


# ---------------------------------------------------------------- versions

def _by_name(columns: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {c["name"]: c for c in columns}


def changes_between(old: dict[str, Any] | None, new: dict[str, Any]) -> list[dict[str, Any]]:
    """What differs between two contract contents: [{kind, severity (major|minor|patch), subject, detail}]. `old` None is the first version."""
    if old is None:
        return [{"kind": "created", "severity": "major", "subject": "contract", "detail": f"Created with {len(new['columns'])} columns and {len(new['expectations'])} expectations"}]
    out: list[dict[str, Any]] = []

    def add(kind: str, severity: str, subject: str, detail: str) -> None:
        out.append({"kind": kind, "severity": severity, "subject": subject, "detail": detail})

    oc, nc = _by_name(old["columns"]), _by_name(new["columns"])
    for name, c in oc.items():
        if name not in nc:
            add("column_removed", "major", name, f"Column {name} ({c['type']}) removed")
    for name, c in nc.items():
        if name not in oc:
            add("column_added", "minor", name, f"Column {name} ({c['type']}) added")
            continue
        o = oc[name]
        rel = type_relation(o["type"], c["type"])
        if rel != "same":
            add("type_widened" if rel == "widening" else "type_changed", "minor" if rel == "widening" else "major", name, f"Type of {name}: {o['type']} to {c['type']}")
        if o["nullable"] != c["nullable"]:
            add("nullability_changed", "major", name, f"{name} is now {'nullable' if c['nullable'] else 'NOT NULL'}")
        if o.get("description", "") != c.get("description", "") or bool(o.get("pii")) != bool(c.get("pii")):
            add("column_notes", "patch", name, f"Notes or PII flag of {name} changed")
    shared_old = [n for n in oc if n in nc]
    if shared_old != [n for n in nc if n in oc]:
        add("column_order", "patch", "schema", "Column order changed")
    oe, ne = {e["id"]: e for e in old["expectations"]}, {e["id"]: e for e in new["expectations"]}

    def label(e: dict[str, Any]) -> str:
        return f"{e['type']}" + (f" on {e['column']}" if e.get("column") else "")

    for eid, e in oe.items():
        if eid not in ne:
            add("expectation_removed", "major", label(e), f"Expectation {label(e)} removed")
    for eid, e in ne.items():
        if eid not in oe:
            add("expectation_added", "minor", label(e), f"Expectation {label(e)} added")
        elif oe[eid] != e:
            add("expectation_changed", "minor", label(e), f"Expectation {label(e)} changed")
    a, b = old.get("freshness_sla"), new.get("freshness_sla")
    if a != b:
        if a and not b:
            add("freshness_removed", "major", a["column"], "Freshness SLA removed")
        elif b and not a:
            add("freshness_added", "minor", b["column"], f"Freshness SLA of {b['max_age_hours']:g} h on {b['column']} added")
        elif a and b:
            loosened = a["column"] != b["column"] or b["max_age_hours"] > a["max_age_hours"]
            add("freshness_changed", "major" if loosened else "minor", b["column"],
                f"Freshness SLA {a['max_age_hours']:g} h on {a['column']} to {b['max_age_hours']:g} h on {b['column']}")
    for key, label_text in (("description", "Description"), ("owner", "Owner"), ("status", "Status"), ("schedule", "Check schedule"),
                            ("timezone", "Check time zone"), ("allow_additional", "Additional columns rule"), ("consumers_manual", "Consumers")):
        if old.get(key) != new.get(key):
            add(f"{key}_changed", "patch", key, f"{label_text} changed" + (f": {old[key]} to {new[key]}" if key in ("owner", "status", "schedule", "timezone") else ""))
    return out


def bump_of(changes: list[dict[str, Any]]) -> str | None:
    """major, minor or patch from the changes, None when nothing changed."""
    if not changes:
        return None
    return max((c["severity"] for c in changes), key=lambda s: BUMP_RANK[s])


def next_version(current: str, bump: str) -> str:
    major, minor, patch = (int(x) for x in current.split("."))
    if bump == "major":
        return f"{major + 1}.0.0"
    if bump == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def diff(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Structured difference from snapshot `a` to snapshot `b` (any two versions, in either order)."""
    changes = changes_between(a, b)
    return {"changes": changes, "bump": bump_of(changes)}


# ---------------------------------------------------------------- consumers

def consumers(fqn: str, refresh: bool = False) -> list[dict[str, Any]]:
    """Everything downstream of the table in the lineage graph: dbt models, views, tables built from it, dashboards, notebooks and saved queries.
    The list is stored with the contract for everyone, so it is read as the workspace owner sees lineage, not as the person who saved the contract.
    Empty when lineage does not know the table (another engine, or created after the cached model was built; `refresh` rebuilds it)."""
    try:
        gate = lineagegraph.owner_gate()
        if refresh:
            lineagegraph.get_model(force=True)
        try:
            graph = lineagegraph.explore(fqn, "down", CONSUMER_DEPTH, None, gate)
        except KeyError:
            if refresh:
                return []
            lineagegraph.get_model(force=True)
            graph = lineagegraph.explore(fqn, "down", CONSUMER_DEPTH, None, gate)
    except KeyError:
        return []
    except Exception:  # noqa: BLE001 - a broken lineage source must not block saving or checking a contract
        log.exception("lineage lookup for contract consumers of %s failed", fqn)
        return []
    via: dict[str, list[str]] = {}
    for e in graph["edges"]:
        via.setdefault(e["target"], []).extend(e["kinds"])
    out = []
    for n in sorted((n for n in graph["nodes"] if n["distance"] > 0), key=lambda n: (n["distance"], n["name"].lower())):
        kinds = sorted(set(via.get(n["id"], [])))
        kind = "dbt model" if n["kind"] in ("table", "view") and "dbt" in kinds else n["kind"]
        out.append({"id": n["id"], "kind": kind, "name": n["name"], "path": n["fqn"], "owner": n["owner"], "href": n["href"], "distance": n["distance"], "via": kinds})
    return out[:MAX_CONSUMERS]


# ---------------------------------------------------------------- compare

def _violation(kind: str, column: str | None, expected: Any, actual: Any, severity: str) -> dict[str, Any]:
    return {"kind": kind, "column": column, "expected": expected, "actual": actual, "severity": severity}


def _schema_violations(contract: dict[str, Any], actual: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    have = _by_name(actual)
    want = _by_name(contract["columns"])
    for name, c in want.items():
        a = have.get(name)
        if a is None:
            out.append(_violation("removed_column", name, f"{c['type']}{'' if c['nullable'] else ' NOT NULL'}", "missing", "breaking"))
            continue
        rel = type_relation(c["type"], a["type"])
        if rel != "same":
            out.append(_violation("type_widened" if rel == "widening" else "type_change", name, c["type"], a["type"], "drift" if rel == "widening" else "breaking"))
        if bool(c["nullable"]) != bool(a["nullable"]):
            out.append(_violation("nullability_changed", name, "nullable" if c["nullable"] else "NOT NULL", "nullable" if a["nullable"] else "NOT NULL", "breaking"))
    for name, a in have.items():
        if name not in want:
            out.append(_violation("added_column", name, "not in contract", a["type"], "info" if contract["allow_additional"] else "drift"))
    if [n for n in want if n in have] != [n for n in have if n in want]:
        out.append(_violation("column_order", None, ", ".join(n for n in want if n in have), ", ".join(n for n in have if n in want), "info"))
    return out


def _as_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def check_freshness(eng: Any, fqn: str, sla: dict[str, Any], now_ms: int) -> dict[str, Any]:
    """Age of the newest value of the SLA column against max_age_hours (naive timestamps are read as UTC). `latest` and `age_hours` are
    aggregates of table data and are hidden for restricted principals when read back from a stored report."""
    out: dict[str, Any] = {"column": sla["column"], "max_age_hours": sla["max_age_hours"], "latest": None, "age_hours": None, "stale": False, "error": None}
    try:
        latest = common.scalar(eng, f"select max({common.quote(sla['column'])}) from {common.table_ref(fqn)}")
    except Exception as e:  # noqa: BLE001 - reported in the result, the rest of the check still runs
        out.update(stale=True, error=f"Could not read {sla['column']}: {e}")
        return out
    if latest is None:
        out.update(stale=True, error="The table has no rows with a value in the freshness column")
        return out
    moment = _as_datetime(latest)
    if moment is None:
        out.update(stale=True, error=f"{sla['column']} is not a date or timestamp column")
        return out
    age = (now_ms - moment.timestamp() * 1000) / 3_600_000
    out.update(latest=moment.isoformat(), age_hours=round(age, 2), stale=age > sla["max_age_hours"])
    return out


def _run_expectations(eng: Any, fqn: str, contract: dict[str, Any], actual_names: set[str]) -> dict[str, Any]:
    runnable, skipped = [], []
    for e in contract["expectations"]:
        if e.get("column") and e["column"] not in actual_names:
            skipped.append({"id": e["id"], "type": e["type"], "column": e["column"], "reason": "column missing from the table"})
        else:
            runnable.append(e)
    out: dict[str, Any] = {"ran": False, "success": True, "evaluated": 0, "failed": 0, "error_failed": 0, "rows_checked": None, "sampled": False,
                           "total_rows": None, "results": [], "skipped": skipped, "error": None}
    if not runnable:
        return out
    try:
        r = runner.run_expectations(fqn, runnable, engine=eng.name)
    except (QualityError, LookupError) as e:
        out["error"] = str(e).strip("'\"")
        return out
    except Exception as e:  # noqa: BLE001 - engine, policy and runner failures are reported, not raised
        out["error"] = str(e)
        return out
    out.update({k: r.get(k) for k in ("success", "evaluated", "failed", "error_failed", "rows_checked", "sampled", "total_rows")}, ran=True, results=r.get("results", []))
    return out


def compare(contract: dict[str, Any], eng: Any, now_ms: int | None = None, with_expectations: bool = True) -> dict[str, Any]:
    """Check the live table against the contract: {status, violations, freshness, expectations, checked_at, version, table}."""
    now = now_ms or common.now_ms()
    fqn = contract["fqn"]
    actual = common.columns(eng, fqn)
    report: dict[str, Any] = {"table": fqn, "engine": contract["engine"], "version": contract["version"], "checked_at": now, "violations": [],
                              "freshness": None, "expectations": None}
    if not actual:
        report["violations"].append(_violation("table_missing", None, fqn, "does not exist", "breaking"))
        report["status"] = "breaking"
        return report
    violations = _schema_violations(contract, actual)
    sla = contract.get("freshness_sla")
    if sla:
        if sla["column"] not in {c["name"] for c in actual}:
            report["freshness"] = {"column": sla["column"], "max_age_hours": sla["max_age_hours"], "latest": None, "age_hours": None, "stale": True,
                                   "error": f"Column {sla['column']} is missing from the table"}
        else:
            report["freshness"] = check_freshness(eng, fqn, sla, now)
        f = report["freshness"]
        if f["stale"]:
            violations.append(_violation("freshness", sla["column"], f"newest value at most {sla['max_age_hours']:g} h old", f["error"] or "older than the limit", "breaking"))
    if with_expectations and contract["expectations"]:
        ex = report["expectations"] = _run_expectations(eng, fqn, contract, {c["name"] for c in actual})
        if ex["error"]:
            violations.append(_violation("expectation", None, "expectations run", ex["error"], "breaking"))
        defined = {e["id"]: e for e in contract["expectations"]}
        for r in ex["results"]:
            if r.get("success"):
                continue
            e = defined.get(r["id"], {})
            counted = r.get("unexpected_count") is not None
            detail = r.get("error") or (f"{r['unexpected_count']} unexpected ({r.get('unexpected_percent')}%)" if counted else "outside the expected range")
            violations.append(_violation("expectation", r.get("column"), expectations.describe(e) if e else r.get("type"), detail,
                                         "breaking" if e.get("severity", r.get("severity")) == "error" else "drift"))
    report["violations"] = violations
    top = max((SEVERITY_RANK[v["severity"]] for v in violations), default=0)
    report["status"] = "breaking" if top == 2 else "drift" if top == 1 else "compatible"
    return report


_COUNTED = re.compile(r"\d+ unexpected \([^)]*%\)")


def redact(report: dict[str, Any], hidden: bool) -> dict[str, Any]:
    """The report without the numbers derived from table rows (latest value and age, row counts, observed values, how many rows broke a check) when `hidden`:
    a data policy applies to the reader, or they hold no SELECT. Which checks broke stays."""
    if not hidden:
        return report
    out = dict(report)
    if out.get("freshness"):
        out["freshness"] = {**out["freshness"], "latest": None, "age_hours": None}
    if out.get("expectations"):
        ex = out["expectations"]
        out["expectations"] = {**ex, "rows_checked": None, "total_rows": None,
                               "results": [{**r, "observed_value": None, "unexpected_count": None, "unexpected_percent": None} for r in ex.get("results", [])]}
    out["violations"] = [{**v, "actual": "outside the expected range"} if v["kind"] == "expectation" and _COUNTED.fullmatch(str(v["actual"])) else v for v in out["violations"]]
    return out


# ---------------------------------------------------------------- checks, CI

def contract_page(fqn: str) -> str:
    return f"/quality/contracts?table={urlquote(fqn, safe='')}"


def summary(report: dict[str, Any]) -> dict[str, int]:
    counts = {"breaking": 0, "drift": 0, "info": 0}
    for v in report["violations"]:
        counts[v["severity"]] += 1
    return counts


def record(contract: dict[str, Any], report: dict[str, Any], trigger: str, actor: str | None) -> None:
    """Store a check result, refresh the consumer snapshot and notify the owner when the contract turned breaking (once per 24 h while it stays so)."""
    now = report["checked_at"]
    store.record_check(contract["id"], now, trigger, actor, report["status"], report["version"], report)
    store.set_consumers(contract["id"], consumers(contract["fqn"]))
    if report["status"] != "breaking":
        store.set_notified(contract["id"], None)
        return
    if contract["status"] != "active":
        return
    notified = contract.get("broken_notified_at")
    if contract.get("last_status") == "breaking" and notified is not None and now - notified < DAY_MS:
        return
    store.set_notified(contract["id"], now)
    kinds = sorted({v["kind"] for v in report["violations"] if v["severity"] == "breaking"})
    common.notify("contract.broken", f"Data contract broken: {contract['fqn']}",
                  f"{contract['fqn']} no longer matches contract v{contract['version']} ({', '.join(kinds)}).",
                  contract_page(contract["fqn"]), common.owner_of(contract["fqn"]) or contract["created_by"], "failure")


def run_check(contract: dict[str, Any], trigger: str, actor: str | None) -> dict[str, Any]:
    """Compare as the running principal, store the result and raise the notification when due. Returns the report. QualityError (403) when a data policy limits
    the running principal on the table: the stored result is shown to everyone who may read the table, so it must be measured on the whole table."""
    common.require_whole_table(contract["fqn"], "a check")
    eng = common.engine(contract["engine"])
    report = compare(contract, eng)
    record(contract, report, trigger, actor)
    return report


def fails(report: dict[str, Any], fail_on: str) -> bool:
    """Whether a check result makes the CI check fail: `breaking` only breaking violations, `drift` also drift, `any` every violation (info too)."""
    threshold = {"breaking": 2, "drift": 1, "any": 0}[fail_on]
    return any(SEVERITY_RANK[v["severity"]] >= threshold for v in report["violations"])


def render_text(results: list[dict[str, Any]], fail_on: str, ok: bool) -> str:
    lines = []
    for r in results:
        s = r["summary"]
        lines.append(f"{r['status'].upper():<10} {r['table']}  v{r['version']}  breaking={s['breaking']} drift={s['drift']} info={s['info']}")
        for v in r["violations"]:
            where = f".{v['column']}" if v.get("column") else ""
            lines.append(f"    [{v['severity']}] {v['kind']}{where}: expected {v['expected']}, found {v['actual']}")
    lines.append(f"{'OK' if ok else 'FAILED'}: {len(results)} contract(s) checked, failing on {fail_on}")
    return "\n".join(lines)


# ---------------------------------------------------------------- proposal

def propose(eng: Any, fqn: str) -> dict[str, Any]:
    """A draft contract from the table's live schema, documented with the catalog comments, dbt column docs and PII tags that exist."""
    from app.dbtsync import load_synced

    kind = common.table_kind(eng, fqn)
    live = common.require_columns(eng, fqn)
    comments = catalog_store.comments_for(fqn)
    tags = catalog_store.column_tags(fqn)
    description = comments.get("") or ""
    dbt_cols: dict[str, Any] = {}
    try:
        g, _ = load_synced()
        uid = g.by_fqn.get(fqn) if g else None
        if g and uid:
            dbt_cols = g.columns_of(uid)
            description = description or (g.nodes[uid].get("description") or "")
    except Exception:  # noqa: BLE001 - dbt documentation is optional
        log.exception("dbt column docs for %s unavailable", fqn)
    columns = []
    for c in live:
        doc = comments.get(c["name"]) or (dbt_cols.get(c["name"]) or {}).get("description") or ""
        pii = any(t.get("key", "").lower() == "pii" or str(t.get("value", "")).lower() == "pii" for t in tags.get(c["name"], []))
        columns.append({"name": c["name"], "type": c["type"], "nullable": c["nullable"], "description": doc, "pii": pii})
    return {"table": fqn, "engine": eng.name, "kind": kind, "description": description, "owner": common.owner_of(fqn) or "", "status": "draft",
            "schema": columns, "expectations": [], "freshness_sla": None, "schedule": DEFAULT_SCHEDULE, "timezone": "UTC",
            "allow_additional_columns": False, "consumers_manual": []}


# ---------------------------------------------------------------- scheduling

def next_check_for(content: dict[str, Any], after_ms: int) -> int | None:
    return scheduler.next_fire(content["schedule"], content["timezone"], after_ms) if content["status"] == "active" else None


def error_report(contract: dict[str, Any], message: str) -> dict[str, Any]:
    """The report of a check that could not run, as a breaking result so a CI run fails instead of passing silently."""
    return {"table": contract["fqn"], "engine": contract["engine"], "version": contract["version"], "checked_at": common.now_ms(), "status": "breaking", "freshness": None,
            "expectations": None, "violations": [{"kind": "check_failed", "column": None, "expected": "check runs", "actual": message, "severity": "breaking"}]}


def _scheduled(contract_id: int) -> None:
    contract = store.get(contract_id)
    if contract is None or contract["status"] != "active":
        return
    try:
        run_check(contract, "scheduled", None)
    except (QualityError, EngineError, DataPolicyDenied, LookupError) as e:  # a check that could not run is a result too: a dropped table, a data policy on the owner
        record(contract, error_report(contract, str(e).strip("'\"")), "scheduled", None)


def _scheduled_gone(contract_id: int, message: str) -> None:
    """The owner the scheduled check runs as no longer exists: the check is recorded as failed with that message."""
    contract = store.get(contract_id)
    if contract is not None and contract["status"] == "active":
        record(contract, error_report(contract, message), "scheduled", None)


def tick(now: int) -> None:
    for c in store.due(now):
        due_at = c["next_check_at"]
        store.set_next_check(c["id"], scheduler.next_fire(c["schedule"], c["timezone"], now))
        if scheduler.is_stale(due_at, now):
            continue
        scheduler.submit(c["run_as"] or common.owner_of(c["fqn"]) or c["created_by"], _scheduled, c["id"], gone=lambda message, cid=c["id"]: _scheduled_gone(cid, message))


scheduler.register("contracts", tick)


def public(contract: dict[str, Any]) -> dict[str, Any]:
    """The API shape of a contract row."""
    c = dict(contract)
    c["table"] = c.pop("fqn")
    c["schema"] = c.pop("columns")
    c["allow_additional_columns"] = c.pop("allow_additional")
    c["consumers"] = c.pop("consumers_auto")
    c.pop("broken_notified_at", None)
    return c
