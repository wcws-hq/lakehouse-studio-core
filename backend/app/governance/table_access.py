# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Table grants on the SQL path.

`rewrite.plan` parses every statement for people whom data policies or table access limit; this module answers the table half: which tables the statement
reads, changes, creates or drops, and whether the person holds the matching privilege on each (SELECT, MODIFY, CREATE on the schema, MANAGE) according to the
resolver (`auth/rbac.py`, so the answer is the one Catalog > Permissions, the catalog API and the Delta endpoints give). Workspace administrators and holders of
`catalog.admin` are not limited. It returns a refusal text; `rewrite` raises it as a data policy denial, so every caller that already reports one reports this.
"""
from typing import Any, Callable

from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope

from app.auth import data_access, rbac
from app.governance.context import Identity

# Pseudo levels for an object that is about to exist or is a schema named like a table: (level needed on the container, privilege shown).
# REPLACE is CREATE OR REPLACE of a table that already exists: it rewrites that table, so the table itself needs MODIFY.
_PSEUDO = {"CREATE": ("CAN_EDIT", "CREATE TABLE"), "CREATE_SCHEMA": ("CAN_EDIT", "CREATE SCHEMA"), "DROP_SCHEMA": ("CAN_MANAGE", None), "REPLACE": ("CAN_EDIT", "MODIFY")}

_SYSTEM_CATALOGS = {"system", "temp"}
_SYSTEM_SCHEMAS = {"information_schema", "pg_catalog"}
_SAFE_COMMANDS = {"set", "use", "show", "describe", "pragma", "reset", "begin", "commit", "rollback", "explain"}


class Guard:
    """The person a statement runs for, when table access limits them. `for_identity` returns None for everyone it does not limit."""

    def __init__(self, ident: Identity) -> None:
        self.ident = ident

    @staticmethod
    def for_identity(ident: Identity, engine_name: str | None = None) -> "Guard | None":
        if ident.admin or (ident.principal_id is None and not ident.anonymous):
            return None  # administrators, and the synthetic group members of a policy preview
        if engine_name == "uc":
            from app.lake import uc_access
            if uc_access.metastore():
                return None  # a shared metastore's privileges are decided by the same resolver with the metastore's own grants, inside the engine (lake/uc_access.py)
        if data_access.local().mode != "grants" and not data_access.restricting() and not _denies_data():
            return None
        if ident.principal_id and rbac.has_permission(ident.principal_id, "catalog.admin"):
            return None
        return Guard(ident)

    def can_view(self, kind: str, fqn: str) -> bool:
        """May the person see that this catalog, schema or table exists (any privilege on it, a container, or something inside)?"""
        return self._decide(kind, fqn, "CAN_VIEW").allowed

    def refusal_for(self, kind: str, fqn: str, level: str, privilege: str | None = None, label: str | None = None) -> str | None:
        """None when the person holds `level` on the catalog, schema or table `fqn`, else the refusal text a statement would have got (for the writes that do not run SQL).
        `privilege` is what the check stands for when it is not the data of a table (READ VOLUME, CREATE TABLE ...), so only a grant of it counts. `label` names the object in
        the text when it is not the kind: a volume is decided like a table."""
        d = self._decide(kind, fqn, level, privilege)
        return None if d.allowed else self._text(kind, fqn, level, privilege, label, d)

    # -- the statement --

    def refusal(self, stmt: exp.Expression, res: Any, exists: Callable[[str], bool]) -> str | None:
        """None when the person may run `stmt`, else why not (names the missing privilege and who can grant it)."""
        if isinstance(stmt, exp.Command) and (str(stmt.this or "").lower().split() or [""])[0] not in _SAFE_COMMANDS:
            return "this statement could not be checked against table access, so only administrators and data stewards may run it"
        needs = self._needs(stmt)
        if needs is None:
            return "this statement could not be analysed, so it cannot be checked against table access"
        seen: set[tuple[str, str]] = set()
        for t, level in needs:
            try:
                names = self._names(t, level, res)
            except _Unresolved as e:
                return f"the name {e} cannot be resolved after a change of search path, so it cannot be checked against table access"
            need = _PSEUDO[level][0] if level in _PSEUDO else level
            for fqn, kind in names:
                if (fqn, level) in seen or self._skip(fqn):
                    continue
                seen.add((fqn, level))
                if not (d := self._decide(kind, fqn, need, _PSEUDO[level][1] if level in _PSEUDO else None)).allowed:
                    if (level == "REPLACE" or (t.args.get("db") is None and level not in _PSEUDO)) and not exists(fqn):
                        continue  # a REPLACE of a table that does not exist yet creates it; an unqualified name that is no table of the default schema (a temporary table, a typo): the engine reports it
                    return self._text(kind, fqn, need, _PSEUDO[level][1] if level in _PSEUDO else None, None, d)
        return None

    def _decide(self, kind: str, fqn: str, level: str, privilege: str | None = None) -> rbac.ObjectDecision:
        pid = self.ident.principal_id
        return rbac.decide_object(pid, kind, fqn, level, privilege=privilege) if pid else rbac.ObjectDecision(False, "No signed-in person.", [])

    def _text(self, kind: str, fqn: str, level: str, privilege: str | None, label: str | None, d: rbac.ObjectDecision) -> str:
        if d.missing:  # a usage privilege of a container is missing: say which, and who can give it
            want, ck, cn = d.missing
            owners = rbac.grantors(ck, cn)
            who = (", ".join(owners[:3]) + " or a workspace administrator") if owners else "a workspace administrator"
            return (f"you need {want} on {ck} {cn} to use {label or kind} {fqn}: {privilege or data_access.privilege_for(kind, level)} alone is not enough. "
                    f"Table access is {data_access.local().mode}: ask {who} to grant it in Catalog > Permissions")
        owners = rbac.grantors(kind, fqn)
        who = (", ".join(owners[:3]) + " or a workspace administrator") if owners else "a workspace administrator"
        return (f"you need {privilege or data_access.privilege_for(kind, level)} on {label or kind} {fqn}. Table access is {data_access.local().mode}: "
                f"ask {who} to grant it in Catalog > Permissions")

    @staticmethod
    def _skip(fqn: str) -> bool:
        parts = fqn.split(".")
        return parts[0] in _SYSTEM_CATALOGS or (len(parts) > 1 and parts[1] in _SYSTEM_SCHEMAS)

    # -- which tables, at which level --

    def _needs(self, stmt: exp.Expression) -> list[tuple[exp.Table, str]] | None:
        targets: dict[int, str] = {}
        create_in: list[tuple[exp.Table, str]] = []  # an object about to exist: the container must allow creating it
        if isinstance(stmt, (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Comment)):
            node = stmt.this.this if isinstance(stmt.this, exp.Schema) else stmt.this
            if isinstance(node, exp.Table):
                targets[id(node)] = "CAN_EDIT"
        elif isinstance(stmt, exp.TruncateTable):
            for node in stmt.expressions:
                if isinstance(node, exp.Table):
                    targets[id(node)] = "CAN_EDIT"
        elif isinstance(stmt, exp.Create):
            kind = str(stmt.args.get("kind") or "").upper()
            node = stmt.this.this if isinstance(stmt.this, exp.Schema) else stmt.this
            if isinstance(node, exp.Table) and kind in ("TABLE", "VIEW", "TEMPORARY TABLE") and not _temporary(stmt):
                targets[id(node)] = "SKIP"
                create_in.append((node, "CREATE"))
                if stmt.args.get("replace"):
                    create_in.append((node, "REPLACE"))
            elif isinstance(node, exp.Table) and kind in ("SCHEMA", "DATABASE"):
                targets[id(node)] = "SKIP"
                create_in.append((node, "CREATE_SCHEMA"))
            elif isinstance(node, exp.Table):
                targets[id(node)] = "CAN_EDIT"
            else:
                for t in stmt.find_all(exp.Table):  # CREATE INDEX and the like: changes the table it names
                    targets[id(t)] = "CAN_EDIT"
        elif isinstance(stmt, exp.Drop):
            schema = str(stmt.args.get("kind") or "").upper() in ("SCHEMA", "DATABASE")
            for node in stmt.args.get("tables") or []:
                if isinstance(node, exp.Table):
                    targets[id(node)] = "SKIP" if schema else "CAN_MANAGE"
                    if schema:
                        create_in.append((node, "DROP_SCHEMA"))
        elif isinstance(stmt, exp.Alter):
            node = stmt.this
            if isinstance(node, exp.Table):
                targets[id(node)] = "CAN_MANAGE"
        elif isinstance(stmt, exp.Describe):
            node = stmt.this
            if isinstance(node, exp.Table):
                targets[id(node)] = "CAN_VIEW"
        cte_refs = _cte_refs(stmt)
        if cte_refs is None:
            return None
        out: list[tuple[exp.Table, str]] = []
        for t in stmt.find_all(exp.Table):
            if not isinstance(t.this, exp.Identifier) or id(t) in cte_refs:
                continue
            level = targets.get(id(t), "CAN_READ")
            if level != "SKIP":
                out.append((t, level))
        return [*create_in, *out]

    def _names(self, t: exp.Table, level: str, res: Any) -> list[tuple[str, str]]:
        """[(fqn, kind)] a table reference may stand for. Creating a table or schema is checked on its container."""
        parts = [p.lower() for p in (t.catalog, t.db, t.name) if p]
        if level == "CREATE_SCHEMA":
            cat = parts[-2] if len(parts) > 1 else res.catalog
            return [(cat, "catalog")] if cat else []
        if level == "DROP_SCHEMA":
            fqn = ".".join(parts[-2:]) if len(parts) > 1 else (f"{res.catalog}.{parts[0]}" if res.catalog else "")
            return [(fqn, "schema")] if fqn else []
        if res.unknown and len(parts) < 3:
            raise _Unresolved(".".join(parts))
        if level == "CREATE":
            schema = ".".join(parts[:-1]) if len(parts) == 3 else (f"{res.catalog}.{parts[0]}" if len(parts) == 2 else (f"{res.catalog}.{res.schemas[0]}" if res.catalog and res.schemas else ""))
            return [(schema, "schema")] if schema else []
        if len(parts) == 3:
            return [(".".join(parts), "table")]
        if res.catalog is None or not res.schemas:
            return []
        if len(parts) == 2:
            out = [(f"{res.catalog}.{parts[0]}.{parts[1]}", "table")]
            if res.dialect == "duckdb" and parts[0] in res.defaults.catalogs:
                out.append((f"{parts[0]}.main.{parts[1]}", "table"))
            return out
        return [(f"{res.catalog}.{s}.{parts[0]}", "table") for s in res.schemas]


class _Unresolved(Exception):
    pass


def _temporary(stmt: exp.Create) -> bool:
    props = stmt.args.get("properties")
    return bool(props and any(isinstance(p, exp.TemporaryProperty) for p in props.expressions))


def _denies_data() -> bool:
    """Is there a deny rule on a catalog, schema or table? (Deny rules apply in both modes.)"""
    from app.stores import policies
    return any(r["effect"] == "deny" and r["kind"] in data_access.DATA_KINDS for r in policies.snapshot()["model_rules"])


def _cte_refs(stmt: exp.Expression) -> set[int] | None:
    """ids of the Table nodes that name a WITH clause of their own scope rather than a stored table; None when sqlglot cannot scope the statement."""
    roots: list[exp.Expression] = [stmt] if isinstance(stmt, exp.Query) else [q for q in (stmt.args.get("expression"),) if isinstance(q, exp.Query)]
    refs: set[int] = set()
    if not roots:
        names = {c.alias_or_name.lower() for c in stmt.find_all(exp.CTE)}
        return {id(t) for t in stmt.find_all(exp.Table) if not t.db and not t.catalog and t.name.lower() in names}
    for root in roots:
        try:
            for scope in traverse_scope(root):
                refs |= {id(t) for t in scope.tables if not t.db and not t.catalog and isinstance(scope.sources.get(t.name), Scope)}
        except Exception:  # noqa: BLE001 - sqlglot raises several unrelated types on constructs it cannot scope
            return None
    return refs
