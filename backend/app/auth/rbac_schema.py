# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tables of the role model (in the identity database) and the one-time move from the old role maps.

Before: `principal_roles` and `group_roles` (global roles), `env_role_overrides` (a per-environment list that REPLACED a person's roles), and
`account_admins`. After: one table, `role_assignments(principal, role, scope_type, scope_id, effect)`. `ensure` is called by the settings store every
time it opens the identity database for the first time in a process. It is idempotent and safe when several processes start at once (the whole
migration is one immediate transaction that re-checks the `migrated` flag).

How the old data maps (nothing a person could do before is lost, nothing is added):
* a global role of a person or group becomes an account-scope assignment ("default role in every workspace");
* a person with per-environment overrides gets their global roles assigned in each workspace WITHOUT an override instead of at account scope, plus their
  override roles in the others; roles they would still inherit from groups there are cancelled with a deny assignment of a generated role that holds
  exactly the permissions the override does not give (name `Migrated deny <hash>`, kind `migrated`), which reproduces "the override replaces everything";
* the workspace owner (the oldest active administrator) gets the Owner role; account admins get the Account Admin role.

Entitlements (workspace-access, databricks-sql-access, allow-cluster-create, allow-instance-pool-create) are four hidden roles of kind `entitlement`, seeded by `seed_roles`
like the other protected roles. Nothing else migrates: an entitlement is held when a person's permissions cover its bundle, so everyone keeps exactly the permissions and
the entitlements their roles already give, and only explicit grants (assignments with source `entitlement`) are stored. `scripts/check_entitlements.py` proves it with a before and after matrix.
"""
import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app.auth import permissions as perms
from app.paths import control_dir

SCHEMA = """
create table if not exists role_versions (role_id text not null, version integer not null, name text not null, description text not null,
  permissions text not null, changed_by text not null, changed_at text not null, note text not null default '', primary key (role_id, version));
create table if not exists role_assignments (id text primary key, principal_kind text not null, principal_id text not null, role_id text not null,
  scope_type text not null, scope_id text not null, effect text not null default 'allow', expires_at text, created_by text not null,
  created_at text not null, source text not null default 'manual', note text not null default '',
  unique (principal_id, role_id, scope_type, scope_id, effect));
create index if not exists role_assignments_principal on role_assignments (principal_id);
create index if not exists role_assignments_role on role_assignments (role_id);
create table if not exists group_owners (group_id text not null, principal_id text not null, primary key (group_id, principal_id));
create table if not exists rbac_meta (key text primary key, value text not null);
create table if not exists rbac_settings (key text primary key, value text not null);
create table if not exists rbac_approvals (id text primary key, created_at text not null, requested_by text not null, requested_by_id text not null,
  summary text not null, payload text not null, status text not null default 'pending', decided_by text, decided_at text, reason text not null default '');
"""

_ROLE_COLUMNS = (("kind", "text not null default 'custom'"), ("version", "integer not null default 1"), ("updated_at", "text"), ("updated_by", "text"))
_GROUP_COLUMNS = (("external_id", "text"), ("source", "text not null default 'manual'"), ("updated_at", "text"))
_PRINCIPAL_COLUMNS = (("external_id", "text"),)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def uid() -> str:
    return uuid.uuid4().hex[:12]


def _cols(c: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in c.execute(f"pragma table_info({table})")}


def _has(c: sqlite3.Connection, table: str) -> bool:
    return c.execute("select 1 from sqlite_master where type='table' and name=?", (table,)).fetchone() is not None


def get_meta(c: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    r = c.execute("select value from rbac_meta where key=?", (key,)).fetchone()
    return r[0] if r else default


def set_meta(c: sqlite3.Connection, key: str, value: str) -> None:
    c.execute("insert into rbac_meta (key,value) values (?,?) on conflict(key) do update set value=excluded.value", (key, value))


def bump(c: sqlite3.Connection) -> None:
    """Tell every process that identity data changed (the resolver reloads when this number differs from the one it holds)."""
    c.execute("insert into rbac_meta (key,value) values ('gen','1') on conflict(key) do update set value=cast(value as integer)+1")


def add_column(c: sqlite3.Connection, table: str, col: str, ddl: str) -> None:
    """`alter table add column`, for a column that may be missing. Every process runs its schema check on its first open of the shared file, so two of them can both find the
    column missing and both add it: the one that loses the race has what it wanted."""
    try:
        c.execute(f"alter table {table} add column {col} {ddl}")
    except sqlite3.OperationalError as e:
        if "duplicate column name" not in str(e):
            raise


def ensure(c: sqlite3.Connection) -> None:
    """Create the tables, add columns, seed the protected roles and migrate legacy data. `c` is the identity database, row_factory sqlite3.Row."""
    c.executescript(SCHEMA)
    for col, ddl in _ROLE_COLUMNS:
        if col not in _cols(c, "roles"):
            add_column(c, "roles", col, ddl)
    for col, ddl in _GROUP_COLUMNS:
        if col not in _cols(c, "groups"):
            add_column(c, "groups", col, ddl)
    for col, ddl in _PRINCIPAL_COLUMNS:
        if col not in _cols(c, "principals"):
            add_column(c, "principals", col, ddl)
    _rebuild_group_members(c)
    c.commit()
    c.execute("begin immediate")
    try:
        seed_roles(c)
        if get_meta(c, "migrated") is None:
            legacy = _legacy_sources(c)
            migrate_legacy(c, legacy)
            set_meta(c, "migrated", now())
            bump(c)
            c.commit()
            _drop_legacy_external(legacy)
        else:
            c.commit()
    except Exception:
        c.rollback()
        raise


def _rebuild_group_members(c: sqlite3.Connection) -> None:
    """group_members gains `member_kind` (a member can be a group: nesting), `source` (manual, or sso for what a sign-in claim manages) and who added it."""
    if "source" in _cols(c, "group_members"):
        return
    c.executescript("""
        alter table group_members rename to group_members_old;
        create table group_members (group_id text not null, principal_id text not null, member_kind text not null default 'principal',
          source text not null default 'manual', added_by text not null default '', added_at text not null default '', primary key (group_id, principal_id, source));
        drop index if exists group_members_member;
        create index group_members_member on group_members (principal_id);
        insert into group_members (group_id, principal_id, member_kind, source, added_by, added_at)
          select group_id, principal_id, 'principal', 'manual', 'migration', '' from group_members_old;
        drop table group_members_old;
    """)


def seed_roles(c: sqlite3.Connection) -> None:
    """The protected roles (Owner, Admin, Editor, Viewer, Account Admin, the presets and the hidden entitlement roles) exist with their current definition. A custom role that already
    uses one of these names is renamed first so nothing is overwritten."""
    for d in (*perms.SYSTEM_ROLES, *perms.PRESET_ROLES, *perms.ENTITLEMENT_ROLES):
        row = c.execute("select id, kind, permissions, description, builtin, version from roles where name=?", (d.name,)).fetchone()
        packed = json.dumps(sorted(d.permissions))
        if row is None:
            rid = uid()
            c.execute("insert into roles (id,name,description,permissions,builtin,kind,version,updated_at,updated_by) values (?,?,?,?,1,?,1,?,'system')",
                      (rid, d.name, d.description, packed, d.kind, now()))
            c.execute("insert into role_versions values (?,?,?,?,?,?,?,?)", (rid, 1, d.name, d.description, packed, "system", now(), "created"))
            continue
        if not row["builtin"]:
            n = 1
            while c.execute("select 1 from roles where name=?", (f"{d.name} (custom {n})",)).fetchone():
                n += 1
            c.execute("update roles set name=? where id=?", (f"{d.name} (custom {n})", row["id"]))
            rid = uid()
            c.execute("insert into roles (id,name,description,permissions,builtin,kind,version,updated_at,updated_by) values (?,?,?,?,1,?,1,?,'system')",
                      (rid, d.name, d.description, packed, d.kind, now()))
            c.execute("insert into role_versions values (?,?,?,?,?,?,?,?)", (rid, 1, d.name, d.description, packed, "system", now(), "created"))
            continue
        if json.loads(row["permissions"]) != sorted(d.permissions) or row["description"] != d.description or row["kind"] != d.kind:
            version = row["version"] + 1
            c.execute("update roles set description=?, permissions=?, kind=?, version=?, updated_at=?, updated_by='system' where id=?",
                      (d.description, packed, d.kind, version, now(), row["id"]))
            c.execute("insert or replace into role_versions values (?,?,?,?,?,?,?,?)", (row["id"], version, d.name, d.description, packed, "system", now(), "definition updated"))
    # Roles saved before versions existed get their first version row.
    for r in c.execute("select id, name, description, permissions, version from roles where id not in (select role_id from role_versions)").fetchall():
        c.execute("insert into role_versions values (?,?,?,?,?,?,?,?)", (r["id"], r["version"], r["name"], r["description"], r["permissions"], "migration", now(), "first recorded version"))


def role_id(c: sqlite3.Connection, name: str) -> str:
    return c.execute("select id from roles where name=?", (name,)).fetchone()["id"]


def role_id_by_name(name: str) -> str:
    """Id of a role by name, from the live identity database (for callers outside a transaction)."""
    from app.stores import settings as store  # local: the settings store imports this module
    with store._idb() as c:
        return role_id(c, name)


def assign_row(c: sqlite3.Connection, principal_kind: str, principal_id: str, rid: str, scope_type: str, scope_id: str, *, effect: str = "allow",
               source: str = "manual", by: str = "system", expires_at: str | None = None, note: str = "") -> None:
    c.execute("insert or ignore into role_assignments (id,principal_kind,principal_id,role_id,scope_type,scope_id,effect,expires_at,created_by,created_at,source,note) "
              "values (?,?,?,?,?,?,?,?,?,?,?,?)", (uid(), principal_kind, principal_id, rid, scope_type, scope_id, effect, expires_at, by, now(), source, note))


def seed_owner(c: sqlite3.Connection, owner_id: str) -> None:
    assign_row(c, "user", owner_id, role_id(c, perms.OWNER_ROLE), "account", perms.ACCOUNT_SCOPE_ID, source="owner")
    set_meta(c, "owner_id", owner_id)
    bump(c)


# ---------------------------------------------------------------------------------------------------------------------------- legacy data


class Legacy:
    """What the old stores held, read once. Every part is empty when the store does not exist (a new installation, or already migrated)."""

    def __init__(self) -> None:
        self.envs: list[str] = []
        self.overrides: dict[str, dict[str, list[str]]] = {}  # slug -> principal id -> role names
        self.account_admins: list[str] = []
        self.paths: list[tuple[Path, str]] = []  # (database, table to drop after the move)


def _legacy_sources(c: sqlite3.Connection) -> Legacy:
    out = Legacy()
    control = control_dir()
    db = control / "control.sqlite"
    if db.exists():
        k = sqlite3.connect(db, timeout=15)
        try:
            if _has(k, "environments"):
                out.envs = [r[0] for r in k.execute("select slug from environments order by position")]
            if _has(k, "env_role_overrides"):
                for slug, pid, roles in k.execute("select slug, principal_id, roles from env_role_overrides"):
                    out.overrides.setdefault(slug, {})[pid] = json.loads(roles)
                out.paths.append((db, "env_role_overrides"))
        finally:
            k.close()
    acc = control / "account.sqlite"
    if acc.exists():
        k = sqlite3.connect(acc, timeout=15)
        try:
            if _has(k, "account_admins"):
                out.account_admins = [r[0] for r in k.execute("select principal_id from account_admins")]
                out.paths.append((acc, "account_admins"))
        finally:
            k.close()
    return out


def _drop_legacy_external(legacy: Legacy) -> None:
    for path, table in legacy.paths:
        try:
            k = sqlite3.connect(path, timeout=15)
            try:
                k.execute(f"drop table if exists {table}")
                k.commit()
            finally:
                k.close()
        except sqlite3.Error:
            pass  # a locked file leaves an unused table; the move is recorded as done, nothing reads it any more


def _perm_set(roles: dict[str, set[str]], ids: set[str]) -> set[str]:
    out: set[str] = set()
    for i in ids:
        out |= roles.get(i, set())
    return out


def migrate_legacy(c: sqlite3.Connection, legacy: Legacy) -> None:
    has_pr, has_gr = _has(c, "principal_roles"), _has(c, "group_roles")
    rows = c.execute("select id, name, permissions from roles").fetchall()
    role_perms = {r["id"]: set(json.loads(r["permissions"])) for r in rows}
    by_name = {r["name"]: r["id"] for r in rows}
    principals = c.execute("select id, kind, active from principals order by created_at, rowid").fetchall()
    direct: dict[str, set[str]] = {}
    via_groups: dict[str, set[str]] = {}
    if has_pr:
        for r in c.execute("select principal_id, role_id from principal_roles"):
            direct.setdefault(r[0], set()).add(r[1])
    group_roles: dict[str, set[str]] = {}
    if has_gr:
        for r in c.execute("select group_id, role_id from group_roles"):
            group_roles.setdefault(r[0], set()).add(r[1])
    for r in c.execute("select group_id, principal_id from group_members where member_kind='principal'"):
        via_groups.setdefault(r[1], set()).update(group_roles.get(r[0], set()))
    for gid, ids in group_roles.items():
        for rid in ids:
            assign_row(c, "group", gid, rid, "account", perms.ACCOUNT_SCOPE_ID, source="migrated", by="migration")
    envs = set(legacy.envs)
    for p in principals:
        pid, kind = p["id"], p["kind"]
        mine = {slug: [by_name[n] for n in names.get(pid, []) if n in by_name] for slug, names in legacy.overrides.items() if pid in names and slug in envs}
        own = direct.get(pid, set())
        if not mine:
            for rid in own:
                assign_row(c, kind, pid, rid, "account", perms.ACCOUNT_SCOPE_ID, source="migrated", by="migration")
            continue
        inherited = own | via_groups.get(pid, set())
        for slug in envs:
            if slug in mine:
                for rid in mine[slug]:
                    assign_row(c, kind, pid, rid, "workspace", slug, source="migrated", by="migration")
                extra = _perm_set(role_perms, inherited) - _perm_set(role_perms, set(mine[slug]))
                if extra:
                    digest = hashlib.sha1(json.dumps(sorted(extra)).encode()).hexdigest()[:6]
                    name = f"Migrated deny {digest}"
                    row = c.execute("select id from roles where name=?", (name,)).fetchone()
                    if row is None:
                        rid = uid()
                        packed = json.dumps(sorted(extra))
                        desc = "Created by the move to role assignments: removes the permissions a person would still inherit from groups in a workspace where they had their own role list."
                        c.execute("insert into roles (id,name,description,permissions,builtin,kind,version,updated_at,updated_by) values (?,?,?,?,1,'migrated',1,?,'migration')",
                                  (rid, name, desc, packed, now()))
                        c.execute("insert into role_versions values (?,?,?,?,?,?,?,?)", (rid, 1, name, desc, packed, "migration", now(), "created"))
                    else:
                        rid = row["id"]
                    assign_row(c, kind, pid, rid, "workspace", slug, effect="deny", source="migrated", by="migration")
            else:
                for rid in own:
                    assign_row(c, kind, pid, rid, "workspace", slug, source="migrated", by="migration")
    # The owner: the oldest active user whose legacy roles gave admin.manage.
    admin_roles = {rid for rid, ps in role_perms.items() if "admin.manage" in ps}
    owner = next((p["id"] for p in principals if p["kind"] == "user" and p["active"] and (direct.get(p["id"], set()) | via_groups.get(p["id"], set())) & admin_roles), None)
    if owner is None:  # a database with no administrator at all gets one the first time the store seeds itself; nothing to mark here
        owner = get_meta(c, "owner_id")
    if owner:
        seed_owner(c, owner)
    for pid in legacy.account_admins:
        if pid != owner and c.execute("select 1 from principals where id=?", (pid,)).fetchone():
            assign_row(c, "user", pid, by_name[perms.ACCOUNT_ADMIN_ROLE], "account", perms.ACCOUNT_SCOPE_ID, source="migrated", by="migration")
    for table in ("principal_roles", "group_roles"):
        c.execute(f"drop table if exists {table}")

