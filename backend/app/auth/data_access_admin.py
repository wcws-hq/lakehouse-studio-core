# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Switching a workspace between the table access modes (`app/auth/data_access.py`), with a dry run and a migration that keeps today's access.

`open` -> `grants` would close every table nobody granted. The migration first grants SELECT and MODIFY to `account users` on the widest object that holds
no restriction of its own (a catalog, else a schema, else a table), so everyone who can read a table today still can afterwards; objects that already have a
grant, an access-list entry or an allow rule stay as closed as they are. Narrowing from there is then a normal revoke in Catalog > Permissions. `grants` ->
`open` opens the tables nobody granted to every member who holds `catalog.read`; objects with grants stay restricted to the people named.

In `grants` mode, as in Databricks, a grant on a table or schema is not enough without USE CATALOG on its catalog and USE SCHEMA on its schema. `usage_to_add` works out the usage
grants that keep every existing grant working (the migration and the switch to `grants` add them), and `seed_defaults` gives a brand new workspace what Databricks gives
the workspace catalog: every member may use it and make tables, volumes and functions in its `main` schema.

Everything here takes the inventory ({catalog: {schema: [table, ...]}}) as an argument, so it is decided without touching an engine.
"""
from typing import Any, Iterable

from app.auth import data_access, rbac
from app.stores import catalog as catalog_store
from app.stores import settings as settings_store

MIGRATION_PRIVILEGES = ["SELECT", "MODIFY"]
Inventory = dict[str, dict[str, list[str]]]


def _rule_restricted(kind: str, name: str, rules: list[dict[str, Any]]) -> bool:
    return any(r["effect"] == "allow" and r["kind"] == kind and r["object"] in (name, "*") for r in rules)


def _own_restriction(snap: data_access.Snap, kind: str, name: str, rules: list[dict[str, Any]]) -> bool:
    """Does the object itself carry a grant, an access-list entry or an allow rule that limits who may read it? (A create-only grant, CREATE TABLE and the like,
    says nothing about the tables already inside, so it does not count, and neither does a usage privilege: it names who may come in, not what is readable.)"""
    return any(not e["container_only"] and e["privilege"] not in data_access.USAGE.values() for e in snap.entries.get((kind, name.lower()), [])) or _rule_restricted(kind, name, rules)


def _restricted_beneath(snap: data_access.Snap, kind: str, name: str, rules: list[dict[str, Any]]) -> bool:
    if any(not e["container_only"] and e["privilege"] not in data_access.USAGE.values() for e in snap.below.get((kind, name.lower()), [])):
        return True
    prefix = f"{name}."
    return any(r["effect"] == "allow" and r["object"].startswith(prefix) for r in rules)


def _rules() -> list[dict[str, Any]]:
    from app.stores import policies
    return [r for r in policies.snapshot()["model_rules"] if r["kind"] in data_access.DATA_KINDS]


def counts(inv: Inventory) -> dict[str, int]:
    """How many tables are open and how many carry a restriction (of their own or of a container) in the current state."""
    snap, rules = data_access.snapshot(), _rules()
    open_tables = restricted = 0
    for cat, schemas in inv.items():
        cat_r = _own_restriction(snap, "catalog", cat, rules)
        for sch, tables in schemas.items():
            sch_r = cat_r or _own_restriction(snap, "schema", f"{cat}.{sch}", rules)
            for t in tables:
                if sch_r or _own_restriction(snap, "table", f"{cat}.{sch}.{t}", rules):
                    restricted += 1
                else:
                    open_tables += 1
    return {"catalogs": len(inv), "schemas": sum(len(s) for s in inv.values()), "tables": open_tables + restricted, "tables_without_restriction": open_tables,
            "tables_with_restriction": restricted}


def migration_plan(inv: Inventory) -> list[dict[str, Any]]:
    """The grants that keep everything readable that is readable now: [{object, kind, principal, privileges}], widest objects first. Each comes with the usage privileges
    it needs (USE CATALOG, USE SCHEMA) so the people who read today still can once usage is enforced."""
    snap, rules = data_access.snapshot(), _rules()
    plan: list[dict[str, Any]] = []
    usage: dict[str, list[str]] = {}  # object -> usage privileges to add on it

    def grant(kind: str, name: str) -> None:
        plan.append({"object": name, "kind": kind, "principal": data_access.ALL_USERS, "privileges": list(MIGRATION_PRIVILEGES)})
        parts = name.split(".")
        if len(parts) == 1:
            usage.setdefault(name, []).extend(["USE CATALOG", "USE SCHEMA"])
        else:
            usage.setdefault(parts[0], []).append("USE CATALOG")
            usage.setdefault(".".join(parts[:2]), []).append("USE SCHEMA")

    for cat, schemas in sorted(inv.items()):
        if _own_restriction(snap, "catalog", cat, rules):
            continue
        if not _restricted_beneath(snap, "catalog", cat, rules):
            grant("catalog", cat)
            continue
        for sch, tables in sorted(schemas.items()):
            name = f"{cat}.{sch}"
            if _own_restriction(snap, "schema", name, rules):
                continue
            if not _restricted_beneath(snap, "schema", name, rules):
                grant("schema", name)
                continue
            for t in sorted(tables):
                if not _own_restriction(snap, "table", f"{name}.{t}", rules):
                    grant("table", f"{name}.{t}")
    for obj, privileges in usage.items():
        plan.append({"object": obj, "kind": "catalog" if "." not in obj else "schema", "principal": data_access.ALL_USERS, "privileges": list(dict.fromkeys(privileges))})
    return _merge(plan)


def _merge(plan: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per object and principal, privileges together, in the order the objects first appear."""
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for g in plan:
        key = (g["object"], g["principal"])
        if key in merged:
            merged[key]["privileges"] = list(dict.fromkeys([*merged[key]["privileges"], *g["privileges"]]))
        else:
            merged[key] = {**g, "privileges": list(g["privileges"])}
    return list(merged.values())


def usage_to_add(grants: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The USE CATALOG and USE SCHEMA grants that keep every existing grant working once usage is enforced: [{object, principal, privileges}]. A grant on a table needs both
    above it, on a schema USE CATALOG (and USE SCHEMA on itself unless it is MANAGE), on a catalog both unless it is MANAGE; MANAGE and ALL PRIVILEGES on the container or above
    stand in for the usage privilege, and USE SCHEMA on a catalog covers every schema in it."""
    rows = [(str(g["principal"]), str(g["fqn"]), str(g["privilege"]).upper().replace("_", " ")) for g in grants]
    held = {(who, fqn.lower(), priv) for who, fqn, priv in rows}

    def stands_in(who: str, obj: str) -> bool:
        parts = obj.lower().split(".")
        return any((who, ".".join(parts[:i]), priv) in held for i in range(1, len(parts) + 1) for priv in ("MANAGE", "ALL PRIVILEGES"))

    wanted: dict[tuple[str, str], list[str]] = {}
    for who, fqn, priv in rows:
        if priv in ("USE CATALOG", "USE SCHEMA", "BROWSE", "READ METADATA", "OWNER"):
            continue
        parts = fqn.split(".")
        if len(parts) == 1:
            needs = [] if priv == "MANAGE" else [(fqn, "USE CATALOG"), (fqn, "USE SCHEMA")]
        elif len(parts) == 2:
            needs = [(parts[0], "USE CATALOG")] + ([] if priv == "MANAGE" else [(fqn, "USE SCHEMA")])  # MANAGE needs usage only of what is above the object it is held on
        else:
            needs = [(parts[0], "USE CATALOG"), (".".join(parts[:2]), "USE SCHEMA")]
        for obj, want in needs:
            if (who, obj.lower(), want) in held or stands_in(who, obj) or (want == "USE SCHEMA" and (who, obj.split(".")[0].lower(), want) in held):
                continue
            wanted.setdefault((obj, who), []).append(want)
    return [{"object": obj, "principal": who, "privileges": list(dict.fromkeys(privs))} for (obj, who), privs in sorted(wanted.items())]


def add_usage_grants(grants: Iterable[dict[str, Any]], add: Any) -> int:
    """Make the missing usage grants; `add(object, principal, privileges)` writes them to a store. Returns how many privileges were added. Safe to repeat."""
    n = 0
    for g in usage_to_add(grants):
        add(g["object"], g["principal"], g["privileges"])
        n += len(g["privileges"])
    return n


def seed_defaults(catalog: str) -> None:
    """What Databricks gives every user of a new workspace's own catalog: USE CATALOG on it, and USE SCHEMA, CREATE TABLE, CREATE VOLUME and CREATE FUNCTION on its `main` schema,
    so a person who signs in first can create their own tables without asking an administrator. Granted to `account users`; an administrator narrows it with a revoke."""
    catalog_store.add_grants(catalog, data_access.ALL_USERS, ["USE CATALOG"])
    catalog_store.add_grants(f"{catalog}.main", data_access.ALL_USERS, ["USE SCHEMA", "CREATE TABLE", "CREATE VOLUME", "CREATE FUNCTION"])


USAGE_FLAG = "catalog.usage_privileges_seeded"  # set once the startup step below has looked at the workspace: a later revoke of a usage grant is never undone


def seed_at_startup(catalog: str) -> None:
    """Run once per workspace, at startup. A workspace in `grants` mode that already holds grants gets the usage grants that keep them working now that USE CATALOG and USE SCHEMA
    are enforced; a brand new one (no grants, no owners) gets Databricks' defaults for the workspace catalog. A workspace in `open` mode is left alone: switching to `grants`
    adds the usage grants (`apply`). Idempotent."""
    from app.stores import metastores, ml
    for m in metastores.list_metastores():  # shared metastores are always in grants mode; the first workspace to start after the upgrade gives their grants the usage grants they need
        if metastores.claim_flag(m["id"], USAGE_FLAG):
            add_usage_grants(metastores.all_grants(m["id"]), lambda obj, who, privs, mid=m["id"]: metastores.add_grants(mid, obj, who, privs, "usage migration"))
    if ml.get_flag(USAGE_FLAG) is not None:
        return
    if data_access.mode() == "grants":
        if not catalog_store.all_grants() and not catalog_store.all_owners():
            seed_defaults(catalog)
        else:
            add_usage_grants(catalog_store.all_grants(), catalog_store.add_grants)
    ml.set_flag(USAGE_FLAG, "1")


def preview(target: str, inv: Inventory) -> dict[str, Any]:
    """What switching to `target` would change, without changing anything."""
    if target not in data_access.MODES:
        raise settings_store.Invalid("mode must be open or grants")
    current = data_access.mode()
    c = counts(inv)
    out: dict[str, Any] = {"current": current, "target": target, "changes": target != current, **c, "people_with_data_access": len(rbac.holders("catalog.read"))}
    if target == current:
        out.update({"becomes_restricted": 0, "becomes_open": 0, "grants_to_create": [], "restricted_after_migration": c["tables_with_restriction"]})
        out["summary"] = f"Table access is already {current}. Nothing changes."
    elif target == "grants":
        plan = migration_plan(inv)
        n = c["tables_without_restriction"]
        out.update({"becomes_restricted": n, "becomes_open": 0, "grants_to_create": plan, "restricted_after_migration": c["tables_with_restriction"],
                    "summary": f"{n} table{'s' if n != 1 else ''} {'become' if n != 1 else 'becomes'} restricted: only people with a grant or ownership could read them. With migration, "
                               f"{len(plan)} grant{'s' if len(plan) != 1 else ''} to account users {'are' if len(plan) != 1 else 'is'} created first, so nobody loses the access they have now."})
    else:
        n = c["tables_without_restriction"]
        out.update({"becomes_restricted": 0, "becomes_open": n, "grants_to_create": [], "restricted_after_migration": c["tables_with_restriction"],
                    "summary": f"{n} table{'s' if n != 1 else ''} without a grant {'become' if n != 1 else 'becomes'} readable by every member who holds catalog.read. Tables with grants stay limited to the people named."})
    return out


def apply(actor: dict[str, Any], target: str, inv: Inventory, *, migrate: bool = True, dry_run: bool = False) -> dict[str, Any]:
    """Switch the mode. Moving to `grants` first creates the migration grants when `migrate` is set. A dry run changes nothing and returns the preview."""
    result = preview(target, inv)
    if dry_run or not result["changes"]:
        return {**result, "applied": False}
    created = 0
    if target == "grants":
        if migrate:
            for g in result["grants_to_create"]:
                catalog_store.add_grants(g["object"], g["principal"], g["privileges"])
                catalog_store.add_event(g["object"], "GRANT", actor["username"], f"{', '.join(g['privileges'])} to {g['principal']} (table access migration)")
                created += 1
        created += add_usage_grants(catalog_store.all_grants(), catalog_store.add_grants)  # people who hold a grant keep it working once usage is enforced
    data_access.set_mode(target)
    settings_store.record_audit(actor["username"], "data_access.mode", "workspace", None, None,
                                {"from": result["current"], "to": target, "migrated_grants": created, "tables_without_restriction": result["tables_without_restriction"]},
                                actor_id=actor["id"])
    return {**result, "applied": True, "grants_created": created, "mode": target}
