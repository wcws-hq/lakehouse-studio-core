# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Trace lookup and the "copy for the fixer" report: everything known about one request or one issue, in one place."""
import json
import re
from contextlib import closing
from pathlib import Path
from typing import Any

from app.diagnostics import ingest, scrub, store
from app.diagnostics.failures import stack_text
from app.paths import DEFAULT_DATA_ROOT, env_slug
from app.stores import settings as identity

LOG_TAIL_BYTES = 8 * 1024 * 1024
LOG_MAX_LINES = 200
LOG_MAX_BYTES = 64 * 1024
LOG_CONTINUATION = 30
_RECORD_START = re.compile(r"^(?:INFO|WARNING|ERROR|DEBUG|CRITICAL)[: ]|^\{|^\d{4}-\d\d-\d\d")
_RUN_LINKS = {"job.task": "/jobs/{job_id}/runs/{run_id}", "job.run": "/jobs/{job_id}/runs/{run_id}", "ingestion.run": "/ingestion/{pipeline_id}"}


def _log_path() -> Path | None:
    slug = env_slug()
    return DEFAULT_DATA_ROOT / "logs" / f"{slug}.log" if slug else None


def log_lines(ids: list[str]) -> tuple[list[str], bool]:
    """Lines of this environment's log file that mention one of `ids` (plus the lines of a traceback that follows), scrubbed and bounded. Reads only the file's tail."""
    path = _log_path()
    wanted = [i for i in ids if i]
    if not wanted or path is None or not path.is_file():
        return [], False
    try:
        with path.open("rb") as f:
            size = path.stat().st_size
            f.seek(max(0, size - LOG_TAIL_BYTES))
            raw = f.read().decode("utf-8", "replace")
    except OSError:
        return [], False
    lines = raw.splitlines()
    out: list[str] = []
    total = 0
    truncated = False
    i = 0
    while i < len(lines):
        if any(w in lines[i] for w in wanted):
            j = i
            block = [lines[j]]
            while j + 1 < len(lines) and j - i < LOG_CONTINUATION and not _RECORD_START.match(lines[j + 1]):
                j += 1
                block.append(lines[j])
            for line in block:
                clean = scrub.text(line, 400)
                if len(out) >= LOG_MAX_LINES or total + len(clean) > LOG_MAX_BYTES:
                    truncated = True
                    return out, truncated
                out.append(clean)
                total += len(clean)
            i = j
        i += 1
    return out, truncated


def _runs(occurrence_rows: list[Any]) -> list[dict[str, Any]]:
    runs, seen = [], set()
    for r in occurrence_rows:
        ctx = json.loads(r["context"] or "{}")
        run_id = ctx.get("run_id")
        if run_id is None or (r["source"], run_id) in seen:
            continue
        seen.add((r["source"], run_id))
        template = _RUN_LINKS.get(r["source"])
        try:
            link = template.format(**{k: v for k, v in ctx.items() if isinstance(v, (str, int))}) if template else None
        except (KeyError, IndexError):
            link = None
        runs.append({"kind": r["source"].replace(".", "_"), "id": run_id, "status": "failed", "started_at": store.iso(r["ts"]), "name": ctx.get("job_name") or ctx.get("pipeline") or r["source"],
                     "link": link})
    return runs


def trace(trace_or_request_id: str, users_visible: bool) -> dict[str, Any]:
    tid = trace_or_request_id.strip()
    if not (re.fullmatch(r"[0-9a-fA-F]{32}", tid) or ingest.REQUEST_ID.match(tid)):
        raise store.Invalid("Use an X-Trace-Id (32 hex characters) or an X-Request-Id (8 to 64 letters, digits, dots, dashes or underscores)")
    with closing(store.open_ro()) as c:
        reqs = c.execute("select * from activity where kind='request' and (trace_id=? or request_id=?) order by id limit 50", (tid, tid)).fetchall()
        occs = c.execute("select o.*, i.title, i.source from occurrences o join issues i on i.id=o.issue_id where o.trace_id=? or o.request_id=? order by o.id desc limit 50", (tid, tid)).fetchall()
    trace_ids = list(dict.fromkeys([r["trace_id"] for r in [*reqs, *occs] if r["trace_id"]] + ([tid] if re.fullmatch(r"[0-9a-fA-F]{32}", tid) else [])))
    request_ids = list(dict.fromkeys([r["request_id"] for r in [*reqs, *occs] if r["request_id"]]))
    audit = identity.audit_rows(trace_ids=trace_ids, limit=50) if trace_ids else []
    lines, truncated = log_lines([*trace_ids, *request_ids])
    return {"trace_id": trace_ids[0] if trace_ids else (tid if re.fullmatch(r"[0-9a-fA-F]{32}", tid) else None), "request_id": request_ids[0] if request_ids else None,
            "requests": [store._activity_row(r, users_visible) for r in reqs],
            "occurrences": [{**store._occ_summary(r), "issue_id": r["issue_id"], "title": r["title"]} for r in occs],
            "audit": [store._audit(a) for a in audit], "runs": _runs(occs), "logs": [{"line": line} for line in lines], "truncated": truncated}


def fixer(issue_id: int, occurrence_id: int | None) -> str:
    issue = store.get_issue(issue_id)
    oid = occurrence_id or store.latest_occurrence_id(issue_id)
    occ = store.get_occurrence(issue_id, oid) if oid else None
    L: list[str] = [f"# {issue['short_id']}: {issue['title']}", "",
                    f"- Fingerprint: `{issue['fingerprint']}`",
                    f"- Type: {issue['type']} ({issue['source']}), level {issue['level']}, status {issue['status']}",
                    f"- Where: `{issue['culprit']}`",
                    f"- Seen {issue['count']} time(s) by {issue['users']} user(s) between {issue['first_seen']} and {issue['last_seen']}",
                    f"- Releases: {', '.join(issue['releases']) or 'unknown'}; environments: {', '.join(issue['environments']) or 'unknown'}"]
    if issue["resolved_at"]:
        L.append(f"- Marked resolved {issue['resolved_at']} (release {issue['resolved_release'] or 'unknown'}); regressions since: {issue['regressions']}")
    if issue["fix_ref"]:
        L.append(f"- Fix reference: {issue['fix_ref']}")
    if occ:
        L += ["", f"## Occurrence {occ['id']} at {occ['ts']}", "", f"- Message: {occ['message']}"]
        req = occ["request"]
        L.append(f"- Request: {req.get('method') or '-'} `{req.get('route') or occ['route'] or '-'}` status {req.get('status') or '-'}, {req.get('duration_ms') or '-'} ms")
        L.append(f"- User: {occ['username'] or 'anonymous'}{(' (' + occ['role'] + ')') if occ['role'] else ''}; release {occ['release'] or 'unknown'}; environment {occ['environment'] or 'unknown'}")
        if occ["trace_id"] or occ["request_id"]:
            L.append(f"- Trace id `{occ['trace_id'] or '-'}`, request id `{occ['request_id'] or '-'}`")
        if occ["client"]:
            cl = occ["client"]
            L.append(f"- Browser: {cl.get('browser') or '-'} on {cl.get('os') or '-'}, viewport {cl.get('viewport') or '-'}, theme {cl.get('theme') or '-'}, online {cl.get('online')}")
        if occ["context"]:
            L.append(f"- Context: `{json.dumps(occ['context'], sort_keys=True)[:400]}`")
        if occ["stack"]:
            frames = occ["stack"]
            L += ["", "### Stack (innermost last; `*` marks application code)", "", "```", stack_text(frames[-20:]), "```"]
        if occ["breadcrumbs"]:
            end = max((b.get("ts") or 0) for b in occ["breadcrumbs"]) or 0
            L += ["", "### What the user did (oldest first)", ""]
            for b in occ["breadcrumbs"][-50:]:
                d = b.get("data") or {}
                api = f" {d.get('method', '')} {d.get('route', '')} -> {d.get('status', '')} in {d.get('duration_ms', '')} ms" + (f" trace {d['trace_id']}" if d.get("trace_id") else "") if d else ""
                offset = f"{(b.get('ts') or 0) - end:+.0f} ms" if end and b.get("ts") else ""
                L.append(f"- {offset} {b.get('type')}: {b.get('message')}{api}".replace("  ", " "))
    if issue["trace_ids"]:
        L += ["", "### Trace ids of recent occurrences", ""] + [f"- `{t}`" for t in issue["trace_ids"][:5]]
        L += ["", f"Look one up with `lakehouse diagnostics trace {issue['trace_ids'][0]}` or on Operations > Diagnostics > Trace."]
    return "\n".join(L) + "\n"
