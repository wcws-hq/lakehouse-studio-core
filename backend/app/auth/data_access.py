# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What the resolver (`auth/rbac.py`) reads to decide who may use a catalog, schema or table.

Two things live here and nothing else decides them:

* The workspace setting `table_access_mode`. `open`: a table nobody restricted is readable by every member who holds `catalog.read`; a grant, access-list
  entry or allow rule on it, its schema or its catalog closes it to everyone not named. `grants`: a table is readable only with a grant or access-list entry
  on it, its schema or its catalog, or by owning it or a container of it. Workspace administrators and holders of `catalog.admin` pass in both modes.
  A workspace that existed before the setting keeps `open`; a new one starts in `grants` (see `stores/settings.py`).
* A snapshot of the grants (Catalog > Permissions), the access-list entries and the owners of every catalog, schema and table, loaded with one query each and
  rebuilt when a writer bumps `catalog.GEN` or `ml.ACL_GEN` (5 seconds at most for writers in another process). The resolver asks the snapshot instead of
  the stores, so a list of 5,000 tables costs no database queries.

A `Source` is where grants, owners and the mode come from. The workspace's own catalog store is `local()`; a shared metastore (Unity Catalog attached to the
workspace, `lake/uc_access.py`) is `MetastoreSource`, which uses the same decision with its own grants and owners and always works in `grants` mode.
"""
import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

from app.stores import settings as settings_store

MODES = ("open", "grants")
DATA_KINDS = ("catalog", "schema", "table")
ALL_USERS = "account users"  # a grant to this name reaches every signed-in person, like Databricks' `account users` group
_TTL = 5.0

# Catalog > Permissions privileges mapped to the levels of the object kinds (CAN_VIEW < CAN_READ < CAN_EDIT < CAN_MANAGE). ALL PRIVILEGES stops short of MANAGE, as in
# Databricks ("ALL PRIVILEGES does not include the MANAGE privilege"): its holder reads, changes and creates, but cannot drop, rename, grant or change the owner.
PRIVILEGE_LEVEL = {"BROWSE": "CAN_VIEW", "READ METADATA": "CAN_VIEW", "USE CATALOG": "CAN_VIEW", "USE SCHEMA": "CAN_VIEW", "APPLY TAG": "CAN_VIEW",
                   "SELECT": "CAN_READ", "EXECUTE": "CAN_READ", "READ VOLUME": "CAN_READ",
                   "MODIFY": "CAN_EDIT", "INSERT": "CAN_EDIT", "UPDATE": "CAN_EDIT", "DELETE": "CAN_EDIT", "WRITE VOLUME": "CAN_EDIT",
                   "CREATE TABLE": "CAN_EDIT", "CREATE SCHEMA": "CAN_EDIT", "CREATE VOLUME": "CAN_EDIT", "CREATE FUNCTION": "CAN_EDIT",
                   "MANAGE": "CAN_MANAGE", "ALL PRIVILEGES": "CAN_EDIT", "OWNER": "CAN_MANAGE"}
# CREATE lets a person add objects to a container; it says nothing about the objects already inside, so it never flows down to them.
CONTAINER_ONLY = frozenset(p for p in PRIVILEGE_LEVEL if p.startswith("CREATE "))
# Each of these says something about one kind of object only, as in Databricks where SELECT is not READ VOLUME and EXECUTE is not SELECT. `domain_for` names it: a person
# who holds READ VOLUME on a schema reads its volumes' files and never its tables. Everything else (MANAGE, ALL PRIVILEGES, BROWSE, READ METADATA, the usage privileges,
# the entries of a Share dialog) is not tied to one kind.
_DOMAIN = {"SELECT": "table", "MODIFY": "table", "INSERT": "table", "UPDATE": "table", "DELETE": "table", "READ VOLUME": "volume", "WRITE VOLUME": "volume", "EXECUTE": "function",
           **{p: p for p in CONTAINER_ONLY}}
# USE CATALOG and USE SCHEMA are the usage privileges: they describe the container itself and are a prerequisite for working inside it, they never reach what it holds.
USAGE = {"catalog": "USE CATALOG", "schema": "USE SCHEMA"}
DATA_PRIVILEGES = frozenset(_DOMAIN)
# What a missing level is called in an error message, per kind.
_LEVEL_PRIVILEGE = {"CAN_VIEW": {"catalog": "USE CATALOG", "schema": "USE SCHEMA", "table": "BROWSE"}, "CAN_READ": "SELECT", "CAN_EDIT": "MODIFY", "CAN_MANAGE": "MANAGE"}


def domain_for(privilege: str | None) -> str:
    """The kind of use a check stands for: the privilege it names (`READ VOLUME`, `EXECUTE`, `CREATE TABLE` ...) decides which grants count; none means the data of a table."""
    return _DOMAIN.get(privilege or "", "table")


def applies(entry_privilege: str | None, domain: str) -> bool:
    """Does a grant of `entry_privilege` say anything about a use of kind `domain`? (An access-list entry has no privilege and applies to all.)"""
    own = _DOMAIN.get(entry_privilege or "")
    return own is None or own == domain


def privilege_for(kind: str, level: str) -> str:
    p = _LEVEL_PRIVILEGE.get(level, level)
    return p[kind] if isinstance(p, dict) else p


def kind_of(fqn: str) -> str:
    return DATA_KINDS[min(fqn.count("."), 2)]


def level_for(privileges: tuple[str, ...]) -> str:
    """The level that holds any of the privileges (the weakest of their levels); no privilege means the right to manage."""
    levels = [PRIVILEGE_LEVEL[p] for p in privileges if p in PRIVILEGE_LEVEL]
    return min(levels, key=("CAN_VIEW", "CAN_READ", "CAN_EDIT", "CAN_MANAGE").index) if levels else "CAN_MANAGE"


def _ancestors(fqn: str) -> Iterable[tuple[str, str]]:
    parts = fqn.split(".")
    for i in range(1, len(parts)):
        yield DATA_KINDS[i - 1], ".".join(parts[:i])


# ------------------------------------------------------------------------------------------------------------------------------------ the mode

_mode_cache: tuple[float, int, str] | None = None
_mode_gen = 0


def mode() -> str:
    """`open` or `grants` for this workspace."""
    global _mode_cache
    hit = _mode_cache
    now = time.monotonic()
    if hit is not None and hit[1] == _mode_gen and now - hit[0] < _TTL:
        return hit[2]
    with settings_store._db() as c:
        row = c.execute("select value from settings where key='table_access_mode'").fetchone()
    value = json.loads(row["value"]) if row else "open"
    _mode_cache = (now, _mode_gen, value if value in MODES else "open")
    return _mode_cache[2]


def set_mode(value: str) -> None:
    global _mode_gen
    if value not in MODES:
        raise settings_store.Invalid("table_access_mode must be open or grants")
    with settings_store._db() as c:
        c.execute("insert into settings (key,value) values ('table_access_mode', ?) on conflict(key) do update set value=excluded.value", (json.dumps(value),))
    _mode_gen += 1
    invalidate()


# --------------------------------------------------------------------------------------------------------------------------------- the snapshot


@dataclass
class Snap:
    gen: tuple[int, int, int]
    loaded: float
    mode: str
    entries: dict[tuple[str, str], list[dict[str, Any]]]  # (kind, lower-cased name) -> entries
    owners: dict[str, str]  # lower-cased name -> lower-cased owner
    below: dict[tuple[str, str], list[dict[str, Any]]]  # a catalog or schema -> every entry on the objects inside it
    owners_below: dict[tuple[str, str], list[str]]
    memo: dict[Any, Any] = field(default_factory=dict)
    memo_key: Any = None


_lock = threading.RLock()
_snap: Snap | None = None


def invalidate() -> None:
    global _snap
    with _lock:
        _snap = None


def _gen() -> tuple[int, int, int]:
    from app.stores import catalog, ml
    return catalog.GEN, ml.ACL_GEN, _mode_gen


def _load(gen: tuple[int, int, int]) -> Snap:
    from app.stores import catalog, ml
    entries: dict[tuple[str, str], list[dict[str, Any]]] = {}
    below: dict[tuple[str, str], list[dict[str, Any]]] = {}

    def add(kind: str, name: str, e: dict[str, Any]) -> None:
        entries.setdefault((kind, name), []).append(e)
        for k, a in _ancestors(name):
            below.setdefault((k, a), []).append(e)

    for g in catalog.all_grants():
        privilege = str(g["privilege"]).upper().replace("_", " ")
        level = PRIVILEGE_LEVEL.get(privilege)
        if level is None:
            continue
        name = g["fqn"].lower()
        who = str(g["principal"]).lower()
        add(kind_of(name), name, {"principal_kind": "all" if who == ALL_USERS else "name", "principal_id": who, "level": level, "privilege": privilege,
                                  "container_only": privilege in CONTAINER_ONLY})
    for a in ml.all_acl(DATA_KINDS):
        if a["kind"] in DATA_KINDS:
            add(a["kind"], a["object"].lower(), {"principal_kind": a["principal_kind"], "principal_id": a["principal_id"], "level": a["level"], "privilege": None,
                                                 "container_only": False})
    owners = {fqn.lower(): str(o).lower() for fqn, o in catalog.all_owners().items() if o != catalog.DEFAULT_OWNER}
    owners_below: dict[tuple[str, str], list[str]] = {}
    for name, o in owners.items():
        for k, a in _ancestors(name):
            owners_below.setdefault((k, a), []).append(o)
    return Snap(gen, time.monotonic(), mode(), entries, owners, below, owners_below)


def snapshot() -> Snap:
    global _snap
    s = _snap
    gen = _gen()
    if s is not None and s.gen == gen and time.monotonic() - s.loaded < _TTL:
        return s
    with _lock:
        gen = _gen()
        s = _snap
        if s is not None and s.gen == gen and time.monotonic() - s.loaded < _TTL:
            return s
        _snap = _load(gen)
        return _snap


# ----------------------------------------------------------------------------------------------------------------------------------- sources


class LocalSource:
    """This workspace's own grants, access lists and owners, in the workspace's mode."""

    def __init__(self, snap: Snap) -> None:
        self.snap = snap
        self.mode = snap.mode
        self.memoizable = True

    def entries(self, kind: str, obj: str) -> list[dict[str, Any]]:
        return self.snap.entries.get((kind, obj.lower()), [])

    def owned(self, chain: list[tuple[str, str]], names: frozenset[str]) -> bool:
        owners = self.snap.owners
        return any(owners.get(o.lower()) in names for _, o in chain if o.lower() in owners)

    def below(self, kind: str, obj: str) -> tuple[list[dict[str, Any]], list[str]]:
        key = (kind, obj.lower())
        return self.snap.below.get(key, []), self.snap.owners_below.get(key, [])


class MetastoreSource:
    """The grants and owners of a shared metastore: of one object chain (`fqn` given: two small queries, for a single check) or of the whole metastore (for
    listing). Always `grants` mode: a shared metastore never reads as open."""

    memoizable = False
    mode = "grants"

    def __init__(self, metastore_id: str, fqn: str | None = None) -> None:
        from app.stores import metastores as store
        if fqn is None:
            grants, owners = store.all_grants(metastore_id), store.owners(metastore_id)
        else:
            parts = fqn.split(".")
            objects = [".".join(parts[:i]) for i in range(1, len(parts) + 1)]
            grants, owners = store.grants_on(metastore_id, objects), store.owners_on(metastore_id, objects)
        self._entries: dict[str, list[dict[str, Any]]] = {}
        self._below: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for g in grants:
            privilege = str(g["privilege"]).upper().replace("_", " ")
            level = PRIVILEGE_LEVEL.get(privilege)
            if level is None:
                continue
            who = str(g["principal"]).lower()
            entry = {"principal_kind": "all" if who == ALL_USERS else "name", "principal_id": who, "level": level, "privilege": privilege, "container_only": privilege in CONTAINER_ONLY}
            name = g["fqn"].lower()
            self._entries.setdefault(name, []).append(entry)
            for k, a in _ancestors(name):
                self._below.setdefault((k, a), []).append(entry)
        self._owners = {o.lower(): str(n).lower() for o, n in owners.items()}
        self._owners_below: dict[tuple[str, str], list[str]] = {}
        for name, owner in self._owners.items():
            for k, a in _ancestors(name):
                self._owners_below.setdefault((k, a), []).append(owner)

    def entries(self, kind: str, obj: str) -> list[dict[str, Any]]:
        return self._entries.get(obj.lower(), [])

    def owned(self, chain: list[tuple[str, str]], names: frozenset[str]) -> bool:
        return any(self._owners.get(o.lower()) in names for _, o in chain)

    def below(self, kind: str, obj: str) -> tuple[list[dict[str, Any]], list[str]]:
        key = (kind, obj.lower())
        return self._below.get(key, []), self._owners_below.get(key, [])


def local() -> LocalSource:
    return LocalSource(snapshot())


def restricting() -> bool:
    """True when some grant or access-list entry exists on a catalog, schema or table (the `open` mode then has something to enforce)."""
    return bool(snapshot().entries)


def entry_matches(e: dict[str, Any], pid: str, groups: frozenset[str], names: frozenset[str]) -> bool:
    """Does this grant or access-list entry name the person (`pid`, with `groups` ids and lower-cased `names`: their user name and every group name)?"""
    kind = e["principal_kind"]
    if kind == "all":
        return True
    if kind == "name":
        return e["principal_id"] in names
    return e["principal_id"] == pid if kind == "user" else e["principal_id"] in groups
