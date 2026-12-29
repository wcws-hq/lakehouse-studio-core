# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Forget a data subject: find the rows that hold an identifier in the mapped columns, preview counts, delete or null them, certify it.

The identifier (an e-mail address, a customer number) only ever travels in the body of the request. It is put into the statements that run
and nowhere else: the statements shown and stored use the placeholder `<identifier>`, error messages from engines are scrubbed of it before
they leave this module, and the certificate keeps a salted scrypt digest, never the text. Counts and statements are the only output.

Everything that reads rows runs through the governed engine as the caller. A table a row filter or column mask applies to the caller on is
refused: the counts there would be the counts of what the caller may see, not of what the table holds. Delta tables are changed through
`app.lake.delta` (delta-rs), every other table through the governed engine.
"""
import hashlib
import hmac
import re
import secrets
import threading
from typing import Any

from app.auth import rbac
from app.engines import EngineError
from app.lake import delta
from app.quality import common
from app.quality.common import QualityError
from app.stores import catalog as catalog_store
from app.stores import pii as store

PLACEHOLDER = "<identifier>"
PLACEHOLDER_SALT = "<salt>"
PLACEHOLDER_DIGEST = "<digest of identifier>"
MAX_IDENTIFIER = 320
MAX_TABLES = 50
MAX_COLUMNS_PER_TABLE = 20
CONFIRM = "ERASE"
CONFIRM_PURGE = "PURGE HISTORY"
SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}
ALGORITHM = "scrypt-n16384-r8-p1"
ACTIONS = ("null", "delete")
MAX_VERIFY = 200

_execute_lock = threading.Lock()

_TEXT = re.compile(r"^(VARCHAR|TEXT|STRING|CHAR|BPCHAR|CHARACTER|NVARCHAR|NCHAR|CITEXT)\b", re.I)
_NUMERIC = re.compile(r"^(TINYINT|SMALLINT|INTEGER|INT|BIGINT|HUGEINT|UTINYINT|USMALLINT|UINTEGER|UBIGINT|DECIMAL|NUMERIC|DOUBLE|FLOAT|REAL)\b", re.I)
_INTEGER = re.compile(r"^(TINYINT|SMALLINT|INTEGER|INT|BIGINT|HUGEINT|UTINYINT|USMALLINT|UINTEGER|UBIGINT|LONG|SHORT)\b", re.I)
_INTEGER_TEXT = re.compile(r"^-?\d{1,38}$")
_NUMBER = re.compile(r"^-?\d{1,38}(\.\d{1,18})?$")


# ---------------------------------------------------------------- identifier handling

def clean_identifier(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise QualityError("enter the identifier to look for")
    text = raw.strip()
    if len(text) > MAX_IDENTIFIER or re.search(r"[\x00-\x1f]", text):
        raise QualityError(f"the identifier is at most {MAX_IDENTIFIER} characters and has no control characters")
    return text


def scrub(text: str, ident: str) -> str:
    """`text` with every form of the identifier (as typed, with quotes doubled, in any case) replaced by the placeholder."""
    out = str(text)
    for form in {ident, ident.replace("'", "''"), ident.replace('"', '""')}:
        if form:
            out = re.sub(re.escape(form), PLACEHOLDER, out, flags=re.I)
    return out[:400]


def digest(ident: str, salt: bytes) -> str:
    """scrypt of the trimmed, case-folded identifier under a per-certificate salt."""
    return hashlib.scrypt(ident.strip().casefold().encode(), salt=salt, **SCRYPT).hex()


# ---------------------------------------------------------------- targets

def targets_by_tag(p: dict[str, Any], tag_key: str) -> list[dict[str, str]]:
    """[{table, column}] for every column carrying the tag, in every table `p` may see."""
    key = tag_key.strip()
    if not key:
        raise QualityError("choose a tag key")
    return [{"table": t, "column": c} for t, c, k, _v in catalog_store.all_column_tags() if k == key and rbac.can_object(p["id"], "table", t, "CAN_VIEW")]


def tag_keys(p: dict[str, Any]) -> list[dict[str, Any]]:
    """Column tag keys in use with the number of columns carrying each, in the tables `p` may see."""
    counts: dict[str, int] = {}
    for t, _c, k, _v in catalog_store.all_column_tags():
        if rbac.can_object(p["id"], "table", t, "CAN_VIEW"):
            counts[k] = counts.get(k, 0) + 1
    return [{"key": k, "columns": n} for k, n in sorted(counts.items(), key=lambda kv: (not kv[0].startswith("pii."), kv[0]))]


def normalize_targets(raw: Any) -> list[dict[str, Any]]:
    """[{table, columns, action}] from the request: one entry per table, columns de-duplicated, action `null` or `delete` (default null)."""
    if not isinstance(raw, list) or not raw:
        raise QualityError("map at least one table and column")
    out: dict[str, dict[str, Any]] = {}
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("table"), str):
            raise QualityError("each mapping needs a table")
        fqn = item["table"].strip()
        common.split_fqn(fqn)
        cols = item.get("columns") if item.get("columns") is not None else [item.get("column")]
        if not isinstance(cols, list) or not all(isinstance(c, str) and c for c in cols):
            raise QualityError(f"choose the columns of {fqn}")
        action = item.get("action") or "null"
        if action not in ACTIONS:
            raise QualityError("the action is null or delete")
        t = out.setdefault(fqn, {"table": fqn, "columns": [], "action": action})
        t["action"] = action
        t["columns"].extend(c for c in cols if c not in t["columns"])
    if len(out) > MAX_TABLES or any(len(t["columns"]) > MAX_COLUMNS_PER_TABLE for t in out.values()):
        raise QualityError(f"at most {MAX_TABLES} tables and {MAX_COLUMNS_PER_TABLE} columns per table")
    return list(out.values())


# ---------------------------------------------------------------- statements

def _literal_predicate(col: dict[str, Any], ident: str | None, ci: bool, engine: str) -> str | None:
    """`column holds the identifier` for a governed engine (counts and non-Delta changes), with the placeholder when `ident` is None.
    None when the column's type cannot hold this identifier."""
    q = common.quote(col["name"])
    if _TEXT.match(col["type"]):
        lit = PLACEHOLDER if ident is None else common.literal(ident, engine)
        return f"lower(trim({q})) = lower(trim({lit}))" if ci else f"{q} = {lit}"
    if _NUMERIC.match(col["type"]):
        if ident is None:
            return f"{q} = {PLACEHOLDER}"
        return f"{q} = {ident}" if _NUMBER.match(ident) else None
    return None


def _hashed_predicate(col: dict[str, Any], ident: str | None, ci: bool, salt: str) -> str | None:
    """`column holds the identifier` for a Delta table. delta-rs writes the predicate into the table's transaction log, so the identifier is
    matched by a salted SHA-256 of the value instead of being written there in clear. Text and integer columns only."""
    q = common.quote(col["name"])
    if _TEXT.match(col["type"]):
        expr, norm = (f"lower(btrim({q}))", ident.strip().lower() if ident else ident) if ci else (q, ident)
    elif _INTEGER.match(col["type"]):
        expr, norm = f"cast({q} as varchar)", (str(int(ident)) if ident and _INTEGER_TEXT.match(ident) else None)
        if ident is not None and norm is None:
            return None
    else:
        return None
    if ident is None:
        return f"sha256(concat({PLACEHOLDER_SALT}, {expr})) = {PLACEHOLDER_DIGEST}"
    digest_hex = hashlib.sha256((salt + str(norm)).encode()).hexdigest()
    return f"sha256(concat('{salt}', {expr})) = decode('{digest_hex}', 'hex')"

def _table_info(eng: Any, p: dict[str, Any], fqn: str) -> dict[str, Any]:
    """Facts about one mapped table: kind, columns and the reason it cannot be erased from (empty when it can)."""
    info: dict[str, Any] = {"table": fqn, "kind": "table", "engine": eng.name, "columns": [], "reason": ""}
    if not (decision := rbac.decide_object(p["id"], "table", fqn, "CAN_EDIT")).allowed:  # the Delta path writes the table files directly, outside the SQL checks
        return {**info, "reason": decision.steps[-1]["text"]}
    cols = common.columns(eng, fqn)
    if not cols:
        return {**info, "kind": "missing", "reason": "the table does not exist"}
    info["columns"] = cols
    c, s, n = common.split_fqn(fqn)
    if eng.name == "duckdb" and delta.is_delta(c, s, n):
        info["kind"] = "delta"  # registered as a view over the Delta files, but it is a table
    else:
        try:
            if common.table_kind(eng, fqn) == "VIEW":
                return {**info, "kind": "view", "reason": "views cannot be changed; map the table behind the view instead"}
        except QualityError:
            return {**info, "kind": "missing", "reason": "the table does not exist"}
        if eng.name != "duckdb" and not eng.name.startswith("postgres"):
            return {**info, "reason": f"erasure does not support the {eng.name} engine"}
    if common.restricted_for(p, fqn):
        return {**info, "reason": "a row filter or column mask applies to you on this table, so the matching rows cannot be counted or verified; "
                                  "ask someone the policy does not cover to run the erasure"}
    return info


def _where(info: dict[str, Any], names: list[str], ci: bool, ident: str | None, salt: str | None = None) -> tuple[str, list[str]]:
    """(condition over the named columns, reasons columns were left out). With `salt` the condition is the hashed form for a Delta table."""
    by_name = {c["name"]: c for c in info["columns"]}
    parts: list[str] = []
    notes: list[str] = []
    for name in names:
        col = by_name.get(name)
        if col is None:
            notes.append(f"column {name} does not exist")
            continue
        pred = _hashed_predicate(col, ident, ci, salt) if salt is not None else _literal_predicate(col, ident, ci, info["engine"])
        if pred is None:
            notes.append(f"column {name} ({col['type']}) cannot be matched against this identifier"
                         + (" in a Delta table (text and integer columns only)" if salt is not None else ""))
            continue
        parts.append(f"({pred})")
    return " OR ".join(parts), notes


def _statements(info: dict[str, Any], names: list[str], action: str, ci: bool, ident: str | None, salt: str = "") -> tuple[list[dict[str, Any]], list[str]]:
    """The statements of one table as [{sql, where, set}]: with the real identifier when `ident` is given, with placeholders otherwise.
    Delta tables get the hashed condition (see `_hashed_predicate`); `salt` is the random salt of this run."""
    by_name = {c["name"]: c for c in info["columns"]}
    ref = common.table_ref(info["table"])
    hashed = salt if info["kind"] == "delta" else None
    stmts: list[dict[str, Any]] = []
    notes: list[str] = []
    if action == "delete":
        where, notes = _where(info, names, ci, ident, hashed)
        if where:
            stmts.append({"sql": f"DELETE FROM {ref} WHERE {where}", "where": where, "set": None, "column": None})
        return stmts, notes
    for name in names:
        where, note = _where(info, [name], ci, ident, hashed)
        notes += note
        if not where:
            continue
        if not by_name[name]["nullable"]:
            notes.append(f"column {name} is not nullable, so it cannot be set to NULL; choose delete for this table")
            continue
        stmts.append({"sql": f"UPDATE {ref} SET {common.quote(name)} = NULL WHERE {where}", "where": where, "set": name, "column": name})
    return stmts, notes


def _count(eng: Any, info: dict[str, Any], names: list[str], ci: bool, ident: str) -> tuple[int, dict[str, int]]:
    """(rows matching any mapped column, rows matching each column), through the governed engine."""
    per: dict[str, str] = {}
    for name in names:
        where, _ = _where(info, [name], ci, ident)
        if where:
            per[name] = where
    if not per:
        return 0, {}
    any_where = " OR ".join(f"({w})" for w in per.values())
    select = ", ".join([f"count(*) filter (where {any_where})"] + [f"count(*) filter (where {w})" for w in per.values()])
    row = eng.execute(f"select {select} from {common.table_ref(info['table'])}", 1).rows[0]
    return int(row[0] or 0), {n: int(v or 0) for n, v in zip(per, row[1:])}


_RESIDUE = {
    "duckdb": "The rows are gone from the table. DuckDB can keep removed values in unused space of its database file until that space is overwritten, and it has no purge; "
              "backups made before the erasure still hold them.",
    "postgres": "The rows are gone from the table. PostgreSQL keeps removed rows as dead tuples until VACUUM and in its write-ahead log and backups.",
}


def _residue(info: dict[str, Any], engine: str) -> str:
    """What a certificate says about bytes the engine may still hold after a successful erasure. A Delta table says nothing: its purge removes old versions."""
    return "" if info["kind"] == "delta" else next((v for k, v in _RESIDUE.items() if engine.startswith(k)), "")


# ---------------------------------------------------------------- plan and preview

def _describe(eng: Any, p: dict[str, Any], t: dict[str, Any], ci: bool) -> dict[str, Any]:
    info = _table_info(eng, p, t["table"])
    action = t["action"]
    if info["reason"] or info["kind"] in ("missing", "view"):
        return {"table": t["table"], "kind": info["kind"], "engine": info["engine"], "columns": t["columns"], "action": action, "eligible": False,
                "reason": info["reason"], "statements": [], "notes": [], "info": info}
    stmts, notes = _statements(info, t["columns"], action, ci, None)
    reason = "" if stmts else ("no mapped column can hold an identifier" if not notes else notes[0])
    return {"table": t["table"], "kind": info["kind"], "engine": info["engine"], "columns": t["columns"], "action": action, "eligible": bool(stmts),
            "reason": reason, "statements": [s["sql"] for s in stmts], "notes": notes, "info": info}


def plan(p: dict[str, Any], targets: list[dict[str, Any]], ci: bool, engine: str | None) -> list[dict[str, Any]]:
    eng = common.engine(engine)
    out = []
    for t in targets:
        d = _describe(eng, p, t, ci)
        d.pop("info")
        out.append(d)
    return out


def preview(p: dict[str, Any], targets: list[dict[str, Any]], ci: bool, ident: str, engine: str | None) -> list[dict[str, Any]]:
    """Per table: how many rows hold the identifier (and per column), or why the table is skipped. Counts only."""
    eng = common.engine(engine)
    out = []
    for t in targets:
        d = _describe(eng, p, t, ci)
        info = d.pop("info")
        d["matches"] = None
        d["by_column"] = {}
        if d["eligible"]:
            try:
                d["matches"], d["by_column"] = _count(eng, info, t["columns"], ci, ident)
                if not d["by_column"]:
                    d.update(eligible=False, reason="this identifier cannot be matched against the mapped columns (a number is needed for numeric columns)")
            except (EngineError, QualityError, LookupError) as e:
                d.update(eligible=False, reason=scrub(str(e), ident))
        d["statements"] = d["statements"] if d["eligible"] else []
        out.append(d)
    return out


# ---------------------------------------------------------------- execution

def _affected(result: Any) -> int | None:
    if isinstance(result, dict):
        for k in ("num_deleted_rows", "num_updated_rows"):
            if k in result:
                return int(result[k])
        return None
    rows = getattr(result, "rows", None)
    if rows and getattr(result, "columns", None) in (["Count"], ["count"]) and isinstance(rows[0][0], int):
        return rows[0][0]
    return None


def _run_statement(eng: Any, info: dict[str, Any], stmt: dict[str, Any], username: str) -> int | None:
    if info["kind"] == "delta":
        c, s, n = common.split_fqn(info["table"])
        with delta.acting_as(username):
            if stmt["set"] is None:
                return _affected(delta.delete_where(c, s, n, stmt["where"]))
            return _affected(delta.update_where(c, s, n, {stmt["set"]: "NULL"}, stmt["where"]))
    return _affected(eng.execute(stmt["sql"], 1))


def execute(p: dict[str, Any], targets: list[dict[str, Any]], ci: bool, ident: str, engine: str | None, reason: str, tag_key: str | None) -> dict[str, Any]:
    """Erase and certify. Returns the stored certificate (without its digest). Each table is independent: one failing does not undo another. One erasure runs at a time:
    a second request for the same identifier (a double click, a retry) waits, finds nothing left to erase and is refused, so it issues no second certificate."""
    with _execute_lock:
        return _execute(p, targets, ci, ident, engine, reason, tag_key)


def _execute(p: dict[str, Any], targets: list[dict[str, Any]], ci: bool, ident: str, engine: str | None, reason: str, tag_key: str | None) -> dict[str, Any]:
    eng = common.engine(engine)
    steps: list[dict[str, Any]] = []
    for t in targets:
        d = _describe(eng, p, t, ci)
        info = d.pop("info")
        step: dict[str, Any] = {"table": t["table"], "kind": d["kind"], "columns": t["columns"], "action": t["action"], "statements": d["statements"],
                                "status": "skipped", "reason": d["reason"], "rows_before": None, "rows_after": None, "rows_affected": None}
        steps.append(step)
        if not d["eligible"]:
            continue
        try:
            before, _ = _count(eng, info, t["columns"], ci, ident)
            step["rows_before"] = before
            if before == 0:
                step.update(status="no_matches", reason="no row held the identifier")
                continue
            stmts, _notes = _statements(info, t["columns"], t["action"], ci, ident, secrets.token_hex(8))
            affected = 0
            for stmt in stmts:
                n = _run_statement(eng, info, stmt, p["username"])
                affected += n or 0
            after, _ = _count(eng, info, t["columns"], ci, ident)
            step.update(rows_after=after, rows_affected=affected if affected else before - after, status="erased" if after == 0 else "incomplete",
                        reason=_residue(info, eng.name) if after == 0 else f"{after} matching row(s) remain")
        except (EngineError, QualityError, LookupError) as e:
            step.update(status="failed", reason=scrub(str(e), ident))
        except Exception as e:  # noqa: BLE001 - a library message could quote the statement, so only the type is reported
            step.update(status="failed", reason=f"unexpected error ({type(e).__name__})")
    done = [s for s in steps if s["status"] in ("erased", "incomplete", "failed")]
    if not done:
        raise QualityError("nothing was erased: no mapped table holds the identifier, or every table was skipped (run the preview to see why)", 409)
    status = "complete" if all(s["status"] == "erased" for s in done) else "partial"
    salt = secrets.token_bytes(16)
    cid = store.add_certificate({"requested_by": p["username"], "reason": reason, "tag_key": tag_key, "case_insensitive": ci, "tables": steps,
                                 "algorithm": ALGORITHM, "salt": salt.hex(), "digest": digest(ident, salt), "status": status}, common.now_ms())
    return store.get_certificate(cid)  # type: ignore[return-value]


# ---------------------------------------------------------------- verify and purge

def verify(ident: str, certificate_id: str | None) -> tuple[list[dict[str, Any]], int, int]:
    """(certificates whose stored digest matches the identifier, how many were compared, how many exist). Each digest is recomputed with its own salt; without a
    `certificate_id` only the newest MAX_VERIFY are compared (every comparison is a scrypt), so a caller must be told when older ones were not."""
    if certificate_id:
        c = store.get_certificate(certificate_id, secret=True)
        if c is None:
            raise QualityError("certificate not found", 404)
        candidates = [c]
    else:
        candidates = store.certificate_secrets(MAX_VERIFY)
    matches = [{"id": c["id"], "created_at": c["created_at"]} for c in candidates if hmac.compare_digest(digest(ident, bytes.fromhex(c["salt"])), c["digest"])]
    return matches, len(candidates), (1 if certificate_id else store.certificate_count())


def _expire_log(catalog: str, schema: str, name: str) -> int:
    """Delete the table's older transaction log entries (the log keeps per-file minimum and maximum values and the predicates of earlier commits).
    A checkpoint is written at the current version, the log retention is set to zero just long enough to clean up, then restored.
    Returns how many earlier versions were removed. Time travel and restore to those versions end."""
    dt = delta.open_table(catalog, schema, name, "write")
    before = dt.version()
    keep = dt.metadata().configuration.get("delta.logRetentionDuration") or "interval 30 days"
    try:
        dt.alter.set_table_properties({"delta.logRetentionDuration": "interval 0 seconds"})
        dt = delta.open_table(catalog, schema, name, "write")
        dt.create_checkpoint()
        dt.cleanup_metadata()
    except Exception as e:  # noqa: BLE001 - delta-rs messages carry paths, not row values
        raise EngineError(f"could not clean the transaction log: {e}") from e
    finally:
        try:
            delta.open_table(catalog, schema, name, "write").alter.set_table_properties({"delta.logRetentionDuration": keep})
        except Exception:  # noqa: BLE001 - restoring is best effort; the failure above, if any, is the one to report
            pass
    return before


def purge(p: dict[str, Any], certificate_id: str, dry_run: bool, expire_log: bool) -> dict[str, Any]:
    """VACUUM with retention 0 on every Delta table the certificate erased from, so older table versions stop holding the identifier, and
    optionally delete the older transaction log entries. A dry run lists how many files would go. A real run removes them for good: time travel
    and restore to earlier versions stop working."""
    cert = store.get_certificate(certificate_id)
    steps = [s for s in cert["tables"] if rbac.can_object(p["id"], "table", s["table"], "CAN_VIEW")] if cert else []
    if not steps:  # a certificate whose tables the caller may not even see is as unknown as one that does not exist
        raise QualityError("certificate not found", 404)
    eng = common.engine(None)
    results = []
    for step in steps:
        if step["kind"] != "delta" or step["status"] not in ("erased", "incomplete"):
            continue
        c, s, n = common.split_fqn(step["table"])
        entry: dict[str, Any] = {"table": step["table"], "files": None, "log_versions": None, "error": ""}
        try:
            if not (decision := rbac.decide_object(p["id"], "table", step["table"], "CAN_EDIT")).allowed:
                raise QualityError(decision.steps[-1]["text"])
            if common.restricted_for(p, step["table"]):
                raise QualityError("a data policy applies to you on this table")
            common.table_kind(eng, step["table"])
            with delta.acting_as(p["username"]):
                out = delta.vacuum(c, s, n, retention_hours=0, dry_run=dry_run, enforce=False)
                entry["files"] = out["count"]
                if expire_log:
                    entry["log_versions"] = delta.open_table(c, s, n, "write").version() if dry_run else _expire_log(c, s, n)
        except (EngineError, QualityError, LookupError) as e:
            entry["error"] = str(e)[:300]
        results.append(entry)
    if not results:
        raise QualityError("this certificate erased from no Delta table, so there is no table history to purge")
    if not dry_run:
        store.add_purge(certificate_id, {"at": common.now_ms(), "by": p["username"], "expire_log": expire_log, "tables": results})
    return {"dry_run": dry_run, "expire_log": expire_log, "tables": results}
