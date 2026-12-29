# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL row level security and column privileges generated from the same policies (defence in depth).

The application rewrite in rewrite.py is the primary control. These statements make PostgreSQL enforce the same rules for
sessions that reach the database without going through the application, as long as those sessions use the generated
NOLOGIN roles (grant them to your login roles). Differences from the application rewrite are deliberate and listed in the
README: PostgreSQL column privileges can hide a column but not mask it, and superusers and the table owner bypass RLS.
"""
import re
from typing import Any

import sqlglot
from sqlglot import exp

from app.governance import data_policy as dp
from app.stores import policies as store


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _lit(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def role_name(kind: str, name: str) -> str:
    return f"lh_{kind}_" + (re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "x")[:40]


def _principal_roles(cond: dict[str, Any]) -> list[str]:
    return ([role_name("g", g) for g in cond["groups"]] + [role_name("r", r) for r in cond["roles"]] + [role_name("u", u) for u in cond["users"]])


def _pg_predicate(text: str) -> str:
    node = dp.parse_condition_sql(text, "postgres")

    def visit(n: exp.Expression) -> exp.Expression:
        if isinstance(n, exp.CurrentUser):
            return exp.Anonymous(this="current_user")
        if isinstance(n, exp.Anonymous):
            fn = n.name.lower()
            if fn in ("is_account_group_member", "is_member") and n.expressions and isinstance(n.expressions[0], exp.Literal):
                return sqlglot.parse_one(f"pg_has_role(current_user, {_lit(role_name('g', n.expressions[0].name))}, 'member')", read="postgres")
            if fn == "has_role" and n.expressions and isinstance(n.expressions[0], exp.Literal):
                return sqlglot.parse_one(f"pg_has_role(current_user, {_lit(role_name('r', n.expressions[0].name))}, 'member')", read="postgres")
        return n

    return node.copy().transform(visit).sql(dialect="postgres")


def generate(fqn: str, columns: list[str], revert: bool = False) -> dict[str, Any]:
    """Script for one table. `columns` are its current columns (needed for column privileges)."""
    _cat, schema, table = fqn.split(".", 2)
    rel = f"{_ident(schema)}.{_ident(table)}"
    snap = store.snapshot()
    filters = [f for f in snap["filters"] if f["fqn"].lower() == fqn.lower()]
    tagged = dp.tagged_columns().get(fqn.lower(), {})
    masks: list[tuple[dict[str, Any], str]] = []
    for m in snap["masks"]:
        if m["target"] == "column" and m["fqn"].lower() == fqn.lower():
            masks.append((m, m["column"]))
        elif m["target"] == "tag":
            masks += [(m, c) for c, tags in tagged.items() if dp.tag_matches(m, tags)]
    roles = sorted({r for f in filters for r in _principal_roles(f["condition"])} | {r for m, _ in masks for r in _principal_roles(m["condition"])})
    notes: list[str] = []
    out: list[str] = [f"-- Lakehouse Studio data policies for {fqn}", "-- Defence in depth: the application rewrite remains the primary control."]
    if revert:
        for f in filters:
            out.append(f"DROP POLICY IF EXISTS {_ident('lh_rf_' + f['id'])} ON {rel};")
        out.append(f"DROP POLICY IF EXISTS lh_allow_all ON {rel};")
        out.append(f"ALTER TABLE {rel} DISABLE ROW LEVEL SECURITY;")
        for r in roles:
            out.append(f"GRANT SELECT ON {rel} TO {_ident(r)};")
        return {"sql": "\n".join(out) + "\n", "roles": roles, "notes": notes}
    for r in roles:
        out.append(f"DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = {_lit(r)}) THEN CREATE ROLE {_ident(r)} NOLOGIN; END IF; END $$;")
    if filters:
        out += [f"ALTER TABLE {rel} ENABLE ROW LEVEL SECURITY;", f"DROP POLICY IF EXISTS lh_allow_all ON {rel};",
                f"CREATE POLICY lh_allow_all ON {rel} AS PERMISSIVE FOR SELECT USING (true);"]
        for f in filters:
            cond, pred = f["condition"], _pg_predicate(f["predicate"])
            name = _ident("lh_rf_" + f["id"])
            out.append(f"-- row filter: {f['name']}")
            out.append(f"DROP POLICY IF EXISTS {name} ON {rel};")
            if cond["mode"] == "apply_to":
                out.append(f"CREATE POLICY {name} ON {rel} AS RESTRICTIVE FOR SELECT TO {', '.join(_ident(r) for r in _principal_roles(cond))} USING ({pred});")
            else:
                exempt = " OR ".join(f"pg_has_role(current_user, {_lit(r)}, 'member')" for r in _principal_roles(cond)) or "false"
                out.append(f"CREATE POLICY {name} ON {rel} AS RESTRICTIVE FOR SELECT TO PUBLIC USING (({exempt}) OR ({pred}));")
    hidden: dict[str, set[str]] = {}
    for m, col in masks:
        if m["condition"]["mode"] == "exempt":
            notes.append(f"Mask '{m['name']}' applies to everyone except named principals; PostgreSQL column privileges cannot express that, so it is only enforced by the application.")
            continue
        for r in _principal_roles(m["condition"]):
            hidden.setdefault(r, set()).add(col.lower())
    for r, cols in sorted(hidden.items()):
        allowed = [c for c in columns if c.lower() not in cols]
        out.append(f"-- {r} cannot read: {', '.join(sorted(cols))}")
        out.append(f"REVOKE SELECT ON {rel} FROM {_ident(r)};")
        if allowed:
            out.append(f"GRANT SELECT ({', '.join(_ident(c) for c in allowed)}) ON {rel} TO {_ident(r)};")
    if roles:
        out.append("-- Grant the roles above to the database logins that should be restricted, for example: GRANT " + roles[0] + " TO some_login;")
    if len(out) <= 2:
        notes.append("No data policies are attached to this table.")
    return {"sql": "\n".join(out) + "\n", "roles": roles, "notes": notes}
