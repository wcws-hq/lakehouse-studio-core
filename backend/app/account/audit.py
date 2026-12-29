# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The account audit log: every audit trail of the installation in one list, read-only.

Sources, each a table in a SQLite file that is opened read-only (so a stopped environment still shows its history):
    <environment slug>   `audit` in the environment's own `settings.sqlite` (who changed what inside the workspace)
    control              `env_audit` in `control/control.sqlite` (environment lifecycle, settings, access and promotion events)
    account              `account_audit` in `control/account.sqlite` (workspace assignments, account settings, admins, policies)
    sign-in              `audit` in `control/settings.sqlite`, written by the control-plane proxy for everything it serves itself: sign-in and sign-out
                         (successes and failures), setup, password reset links and resets, second factor resets, sessions, SSO and invitations

Promotions are recorded in the control trail (`promotion.apply`, `promotion.dry_run`, `promotion.rollback`) and in both environments'
trails, so they are not read a second time from the promotions table.
"""
import csv
import io
import json
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.account.usage import Unavailable, open_ro, parse_ts, rows
from app.paths import control_dir
from app.stores import environments as control

EXPORT_MAX = 50_000
SIGN_IN = "sign-in"  # a source label that is also in `environments.RESERVED_SLUGS`, so no workspace can be called that

# logical column -> SQL expression, per kind of table
_COLUMNS: dict[str, tuple[str, dict[str, str]]] = {
    "workspace": ("audit", {"id": "id", "ts": "ts", "actor": "actor", "action": "action", "target_type": "target_type", "target_id": "target_id",
                            "target_name": "target_name", "details": "details", "outcome": "outcome"}),
    "control": ("env_audit", {"id": "id", "ts": "ts", "actor": "actor", "action": "action", "target_type": "case when env is null then null else 'environment' end",
                              "target_id": "env", "target_name": "env", "details": "details", "outcome": "outcome"}),
    "account": ("account_audit", {"id": "id", "ts": "ts", "actor": "actor", "action": "action", "target_type": "target_type", "target_id": "target",
                                  "target_name": "target", "details": "details", "outcome": "outcome"}),
}


def _sources() -> list[tuple[str, str, Path]]:
    """(source label, column kind, file) for every audit trail, in the order the facet lists them."""
    out = [("account", "account", control_dir() / "account.sqlite"), ("control", "control", control_dir() / "control.sqlite"),
           (SIGN_IN, "workspace", control_dir() / "settings.sqlite")]
    return out + [(e["slug"], "workspace", Path(e["data_root"]) / "settings.sqlite") for e in control.list_envs()]


def normalise_since(since: str | None) -> str | None:
    """An ISO date or date-time as the UTC timestamp format the stores write; raises ValueError for anything else."""
    if not since:
        return None
    d = datetime.fromisoformat(since)
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _where(cols: dict[str, str], actor: str | None, action: str | None, q: str | None, since: str | None) -> tuple[str, list[Any]]:
    where: list[str] = []
    args: list[Any] = []
    if actor:
        where.append(f"{cols['actor']} = ?")
        args.append(actor)
    if action:
        where.append(f"{cols['action']} = ?")
        args.append(action)
    if since:
        where.append(f"{cols['ts']} >= ?")
        args.append(since)
    if q:
        fields = ("actor", "action", "target_name", "target_id", "details")
        where.append("(" + " or ".join(f"coalesce({cols[f]}, '') like ? escape '\\'" for f in fields) + ")")
        args += [_like(q)] * len(fields)
    return (" where " + " and ".join(where)) if where else "", args


def _entry(source: str, r: Any) -> dict[str, Any]:
    try:
        details = json.loads(r["details"]) if r["details"] else None
    except ValueError:
        details = {"text": r["details"]}
    return {"id": f"{source}:{r['id']}", "ts": r["ts"], "source": source, "actor": r["actor"], "action": r["action"], "target_type": r["target_type"],
            "target": r["target_name"] or r["target_id"] or "", "outcome": r["outcome"], "details": details}


def _key(e: dict[str, Any]) -> tuple[float, str]:
    return parse_ts(e["ts"]), e["id"]


def _merge(*, workspace: str | None, actor: str | None, action: str | None, q: str | None, since: str | None, limit: int, offset: int) -> dict[str, Any]:
    chosen = [s for s in _sources() if not workspace or s[0] == workspace]
    entries: list[dict[str, Any]] = []
    total = 0
    unavailable: list[str] = []
    for label, kind, path in chosen:
        table, cols = _COLUMNS[kind]
        try:
            c = open_ro(path)
            if c is None:
                continue
            with closing(c):
                clause, args = _where(cols, actor, action, q, since)
                found = rows(c, f"select count(*) n from {table}{clause}", tuple(args))
                total += found[0]["n"] if found else 0
                select = ", ".join(f"{expr} as {name}" for name, expr in cols.items())
                for r in rows(c, f"select {select} from {table}{clause} order by {cols['ts']} desc, {cols['id']} desc limit ?", (*args, offset + limit)):
                    entries.append(_entry(label, r))
        except Unavailable:
            unavailable.append(label)
    entries.sort(key=_key, reverse=True)
    return {"items": entries[offset:offset + limit], "total": total, "unavailable": unavailable}


def query(**filters: Any) -> dict[str, Any]:
    """Newest first across every source: {items, total, unavailable, facets: {sources, actors, actions}}. `workspace` is a source label."""
    return {**_merge(**filters), "facets": facets()}


def facets() -> dict[str, list[str]]:
    """Every source, actor and action that appears in any trail (not narrowed by the current filters, so the pickers stay complete)."""
    actors: set[str] = set()
    actions: set[str] = set()
    sources = []
    for label, kind, path in _sources():
        sources.append(label)
        table, cols = _COLUMNS[kind]
        try:
            c = open_ro(path)
            if c is None:
                continue
            with closing(c):
                actors.update(r["v"] for r in rows(c, f"select distinct {cols['actor']} v from {table}"))
                actions.update(r["v"] for r in rows(c, f"select distinct {cols['action']} v from {table}"))
        except Unavailable:
            continue
    return {"sources": sources, "actors": sorted(actors, key=str.lower), "actions": sorted(actions)}


def _safe(value: Any) -> str:
    """A CSV cell that a spreadsheet will not run as a formula."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def export_csv(**filters: Any) -> str:
    """The filtered log (at most EXPORT_MAX newest entries) as CSV text."""
    items = _merge(limit=EXPORT_MAX, offset=0, **filters)["items"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["time", "source", "actor", "action", "target_type", "target", "outcome", "details"])
    for e in items:
        w.writerow([_safe(e["ts"]), _safe(e["source"]), _safe(e["actor"]), _safe(e["action"]), _safe(e["target_type"]), _safe(e["target"]),
                    _safe(e["outcome"]), _safe(json.dumps(e["details"], default=str) if e["details"] is not None else "")])
    return buf.getvalue()
