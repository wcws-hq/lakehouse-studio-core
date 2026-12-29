# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The one place that decides who may do what.

Every permission check in the application ends here: route gates, routers, agent and MCP tools, kernels, jobs, the proxy and the account console. Nothing
else reads role tables, group membership or access lists to decide access.

Model
-----
* A **role** is a named set of permissions from the registry (`permissions.py`).
* A **role assignment** gives a role to a user, service principal or group at a **scope**: `account` (everywhere) or `workspace:<slug>` (one environment). An
  assignment may expire and may be an `allow` or a `deny`.
* **Groups** nest (a group can be a member of a group; cycles are ignored) and a person holds every assignment of every group they are in, however deep.
* An **object access list** gives a level (CAN_VIEW ... CAN_MANAGE) on one object to a user or group. A container's list (folder, catalog, schema) applies to
  what is inside it.

Workspace permissions
---------------------
`effective = union(role permissions of every allow assignment at account scope and at this workspace, direct or through groups, not expired)
             minus union(role permissions of every deny assignment at those scopes)`, then capped by the API token of the running request. Account permissions
(`account.*`) only ever come from account-scope assignments. The workspace owner (break-glass) always holds everything and no deny reaches them.

Object levels
-------------
A person holds `needed` on an object when, in this order: the token's scopes allow it; they administer the workspace (`admin.manage`: always allowed); no deny
rule on the object or a container takes it away (deny beats every grant, nested groups included); the object and its containers have no access list
and no allow rule (open to every signed-in user up to the kind's `shared` level, which is never CAN_EDIT or CAN_MANAGE for the ML and AI kinds; closed for kinds with no
`shared` level, such as secrets; and for the kinds the workspace setting `workspace_items_visibility` governs, in `private` mode such an object is for its creator and
administrators only, see `workspace_visibility.py`; in `open` mode workspace items follow Databricks: only the personal folders, Users/<name> and Unassigned, are private); or some access-list entry or allow rule on the object or a container gives the person, or a group they belong to, `needed` or stronger. Workspace permission and object level are both needed; they are
checked by the route (`has_permission`) and by `can_object` and explained together by `explain`.

Caching
-------
One snapshot of the identity tables (roles, assignments, group graph, principals) is held per process and rebuilt when the identity database changes:
SQLite triggers bump `rbac_meta.gen` on every change and a stat of the database and its WAL file detects another process' write in microseconds, so a revoke applies
at once in every process. Per `(principal, workspace)` results are memoised inside the snapshot, so a repeated check is a dict lookup. Assignments that
expire are ignored the moment they do (the snapshot also expires with the next expiry).
"""
import json
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import Any, Iterator

from app.auth import data_access
from app.auth import permissions as perms
from app.auth import scopes as token_scopes
from app.auth import workspace_visibility
from app.stores import settings as settings_store

WRITE_PERMISSIONS = frozenset({"catalog.write", "sql.execute"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# ----------------------------------------------------------------------------------------------------------------------- active workspace

_request_slug: ContextVar[str | None] = ContextVar("rbac_workspace", default=None)


def active_slug() -> str | None:
    """The workspace (environment) a check applies to: the request's, else this process' own (`LAKEHOUSE_ENV`), else none (a plain single-workspace run)."""
    return _request_slug.get() or os.environ.get("LAKEHOUSE_ENV") or None


@contextmanager
def use_environment(slug: str | None) -> Iterator[None]:
    """Make checks inside the block apply to workspace `slug` (the control-plane proxy sets it per request; `None` means account scope only)."""
    token = _request_slug.set(slug)
    try:
        yield
    finally:
        _request_slug.reset(token)


# ------------------------------------------------------------------------------------------------------------------------------ snapshot


@dataclass(frozen=True)
class Role:
    id: str
    name: str
    kind: str
    permissions: frozenset[str]


@dataclass(frozen=True)
class Assignment:
    id: str
    principal_kind: str
    principal_id: str
    role_id: str
    scope_type: str
    scope_id: str
    effect: str
    expires_at: float | None  # epoch seconds
    expires_iso: str | None
    created_by: str
    created_at: str
    source: str
    note: str


@dataclass(frozen=True)
class Contribution:
    """One assignment that applies to a person here, and how it reaches them."""
    assignment: Assignment
    role: Role
    via: tuple[str, ...]  # group ids from the person up to the group that holds the assignment; empty when assigned directly
    permissions: frozenset[str]  # what it contributes at this scope (account permissions only count at account scope)


@dataclass(frozen=True)
class Access:
    active: bool
    permissions: frozenset[str]
    roles: tuple[tuple[str, str], ...]  # (role id, name) of every allow role that applies, in name order
    groups: frozenset[str]  # every group the person is in, nested ones included
    contributions: tuple[Contribution, ...]
    owner: bool = False
    entitlements: tuple[str, ...] = ()  # the entitlements whose whole bundle is among `permissions` (explicit grants, roles and groups alike)


@dataclass
class Snapshot:
    gen: int
    sig: tuple[Any, ...]
    loaded: float
    roles: dict[str, Role]
    role_by_name: dict[str, Role]
    principals: dict[str, dict[str, Any]]
    group_names: dict[str, str]
    parents: dict[str, set[str]]  # member id (person or group) -> groups it is a direct member of
    assignments: dict[str, list[Assignment]]
    owner_id: str | None
    next_expiry: float | None
    memo: dict[tuple[str, str | None], Access] = field(default_factory=dict)
    closure_memo: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)
    names: dict[str, tuple[str, str]] | None = None  # lower-cased user or group name -> (kind, id), built on first use (grants made by name)
    principal_memo: dict[tuple[str, str | None], dict[str, Any]] = field(default_factory=dict)  # `settings.get_principal` answers for this snapshot: the proxy and the instance each ask for the caller on every request


_lock = threading.RLock()
_snap: Snapshot | None = None
_MAX_AGE = 30.0  # seconds: the stat signature is the fast path, this is the backstop
_RECHECK = 0.005  # seconds: a snapshot whose signature was just checked is not stat'ed again (a list of thousands of objects asks thousands of times)
_checked = 0.0


def _sig() -> tuple[Any, ...]:
    path = settings_store.IDENTITY_PATH
    out: list[Any] = []
    for suffix in ("", "-wal"):
        try:
            st = os.stat(f"{path}{suffix}")
            # A write-ahead log with no frames in it is only what an open connection leaves behind: it appears and disappears with every connection the process opens
            # (including the one `_load` reads through), carries no data, and must not look like a change, or every check reloads the whole snapshot.
            out.append(None if suffix and st.st_size == 0 else (st.st_mtime_ns, st.st_size))
        except OSError:
            out.append(None)
    out.append(str(path))
    return tuple(out)


def _epoch(iso: str | None) -> float | None:
    if not iso:
        return None
    from datetime import datetime, timezone
    d = datetime.fromisoformat(iso)
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


def _load(sig: tuple[Any, ...]) -> Snapshot:
    with settings_store._idb() as c:
        return _read(c, sig)


def _read(c: sqlite3.Connection, sig: tuple[Any, ...], *, permanent_only: bool = False) -> Snapshot:
    """Build a snapshot from an identity connection (uncommitted changes of that connection included). `permanent_only` leaves out assignments that expire."""
    now = time.time()
    gen = int((c.execute("select value from rbac_meta where key='gen'").fetchone() or ["0"])[0])
    roles = {r["id"]: Role(r["id"], r["name"], r["kind"], frozenset(json.loads(r["permissions"]))) for r in c.execute("select * from roles")}
    principals = {r["id"]: {"id": r["id"], "kind": r["kind"], "username": r["username"], "display_name": r["display_name"], "active": bool(r["active"]),
                            "created_at": r["created_at"]} for r in c.execute("select * from principals")}
    group_names = {r["id"]: r["name"] for r in c.execute("select id, name from groups")}
    parents: dict[str, set[str]] = {}
    for r in c.execute("select group_id, principal_id from group_members"):
        if r["group_id"] in group_names:
            parents.setdefault(r["principal_id"], set()).add(r["group_id"])
    assignments: dict[str, list[Assignment]] = {}
    next_expiry: float | None = None
    for r in c.execute("select * from role_assignments"):
        exp = _epoch(r["expires_at"])
        if (exp is not None and (exp <= now or permanent_only)) or r["role_id"] not in roles:
            continue
        if exp is not None and (next_expiry is None or exp < next_expiry):
            next_expiry = exp
        assignments.setdefault(r["principal_id"], []).append(Assignment(
            r["id"], r["principal_kind"], r["principal_id"], r["role_id"], r["scope_type"], r["scope_id"], r["effect"], exp, r["expires_at"],
            r["created_by"], r["created_at"], r["source"], r["note"]))
    meta_owner = c.execute("select value from rbac_meta where key='owner_id'").fetchone()
    snap = Snapshot(gen, sig, now, roles, {r.name: r for r in roles.values()}, principals, group_names, parents, assignments, None, next_expiry)
    snap.owner_id = _find_owner(snap, meta_owner[0] if meta_owner else None)
    return snap


def standing_admin_exists(c: sqlite3.Connection) -> bool:
    """With the changes `c` has made so far (not yet committed): does an active user hold admin.manage through assignments that do not expire? The last-admin rule."""
    s = _read(c, (), permanent_only=True)
    return any(p["kind"] == "user" and p["active"] and "admin.manage" in _access(s, p["id"], None).permissions for p in s.principals.values())


def _find_owner(snap: Snapshot, recorded: str | None) -> str | None:
    """The break-glass owner: the recorded one while they are an active user, else the oldest active user who administers through an account-scope allow."""
    p = snap.principals.get(recorded or "")
    if p and p["active"] and p["kind"] == "user":
        return recorded
    for p in sorted((x for x in snap.principals.values() if x["kind"] == "user" and x["active"]), key=lambda x: x["created_at"]):
        for a in snap.assignments.get(p["id"], ()):
            if a.scope_type == "account" and a.effect == "allow" and "admin.manage" in snap.roles[a.role_id].permissions:
                return p["id"]
    return None


def snapshot() -> Snapshot:
    global _snap, _checked
    s = _snap
    now = time.time()
    if s is not None and now - _checked < _RECHECK and now - s.loaded < _MAX_AGE and (s.next_expiry is None or now < s.next_expiry):
        return s
    if s is not None and s.sig == _sig() and now - s.loaded < _MAX_AGE and (s.next_expiry is None or now < s.next_expiry):
        _checked = now
        return s
    with _lock:
        sig = _sig()
        now = time.time()
        s = _snap
        if s is not None and s.sig == sig and now - s.loaded < _MAX_AGE and (s.next_expiry is None or now < s.next_expiry):
            _checked = now
            return s
        _snap = _load(sig)
        _checked = now
        return _snap


def invalidate() -> None:
    """Drop the snapshot now (same-process changes are seen at once; other processes notice through the database signature)."""
    global _snap, _checked
    with _lock:
        _snap = None
        _checked = 0.0


# ---------------------------------------------------------------------------------------------------------------------- groups and access


def _closure(s: Snapshot, pid: str) -> dict[str, tuple[str, ...]]:
    """Every group `pid` belongs to, directly or through nesting, mapped to the shortest chain of group ids from `pid` up to it. Cycle-safe."""
    hit = s.closure_memo.get(pid)
    if hit is not None:
        return hit
    seen: dict[str, tuple[str, ...]] = {}
    frontier: list[tuple[str, tuple[str, ...]]] = [(pid, ())]
    while frontier:
        nxt: list[tuple[str, tuple[str, ...]]] = []
        for member, path in frontier:
            for g in sorted(s.parents.get(member, ())):
                if g not in seen and g != pid:
                    seen[g] = (*path, g)
                    nxt.append((g, seen[g]))
        frontier = nxt
    s.closure_memo[pid] = seen
    return seen


def _applies(a: Assignment, env: str | None) -> bool:
    return a.scope_type == "account" or (a.scope_type == "workspace" and env is not None and a.scope_id == env)


def _contributions(s: Snapshot, pid: str, env: str | None) -> list[Contribution]:
    """Every assignment that applies to a person, service principal or group here: its own, then those of every group it is in."""
    out: list[Contribution] = []
    for holder, via in ((pid, ()), *_closure(s, pid).items()):
        for a in s.assignments.get(holder, ()):
            if not _applies(a, env):
                continue
            role = s.roles[a.role_id]
            out.append(Contribution(a, role, via, role.permissions if a.scope_type == "account" else role.permissions - perms.ACCOUNT_PERMISSIONS))
    return out


def _net(contributions: list[Contribution] | tuple[Contribution, ...]) -> frozenset[str]:
    """What the contributions amount to: every allow, minus every deny."""
    allow: set[str] = set()
    deny: set[str] = set()
    for c in contributions:
        (allow if c.assignment.effect == "allow" else deny).update(c.permissions)
    return frozenset(allow - deny)


def _access(s: Snapshot, pid: str, env: str | None) -> Access:
    key = (pid, env)
    hit = s.memo.get(key)
    if hit is not None:
        return hit
    p = s.principals.get(pid)
    if p is None or not p["active"]:
        out = Access(False, frozenset(), (), frozenset(), ())
    else:
        contributions = _contributions(s, pid, env)
        owner = pid == s.owner_id
        effective = frozenset(perms.PERMISSIONS) if owner else _net(contributions)
        # the hidden entitlement roles carry explicit grants; they are not roles anyone picked, so they are not listed with the roles (`entitlements` names what they amount to)
        roles = tuple(sorted({(c.role.id, c.role.name) for c in contributions if c.assignment.effect == "allow" and c.role.kind != perms.ENTITLEMENT_ROLE_KIND}, key=lambda r: r[1]))
        out = Access(True, effective, roles, frozenset(_closure(s, pid)), tuple(contributions), owner, tuple(perms.entitlements_covered(effective)))
    s.memo[key] = out
    return out


def group_closure(s: Snapshot, pid: str) -> dict[str, tuple[str, ...]]:
    """Every group `pid` (a person or a group) belongs to, directly or through nesting, with the chain of groups that leads to each."""
    return _closure(s, pid)


def access_in(s: Snapshot, pid: str, env: str | None) -> Access:
    """The principal's access in workspace `env` as of snapshot `s` (None: account scope)."""
    return _access(s, pid, env)


def with_role(s: Snapshot, rid: str, permission_set: frozenset[str] | None) -> Snapshot:
    """A copy of the snapshot in which role `rid` holds `permission_set` (None: the role does not exist), for impact previews. The live snapshot is untouched."""
    roles = {i: r for i, r in s.roles.items() if i != rid}
    if permission_set is not None:
        old = s.roles[rid]
        roles[rid] = Role(rid, old.name, old.kind, permission_set)
    return replace(s, roles=roles, role_by_name={r.name: r for r in roles.values()},
                   assignments={h: [a for a in items if a.role_id in roles] for h, items in s.assignments.items()}, memo={})


def access_of(pid: str, env: str | None = None, *, scoped: bool = True) -> Access:
    """The principal's access in `env` (default: the active workspace)."""
    return _access(snapshot(), pid, active_slug() if env is None and scoped else env)


# ------------------------------------------------------------------------------------------------------------------ permission questions


def own_permissions(pid: str) -> frozenset[str]:
    """What the principal's roles grant in the active workspace, ignoring any API token of the running request (what token scopes are checked against)."""
    return access_of(pid).permissions


def effective_permissions(pid: str) -> list[str]:
    """What the principal may do now: roles in the active workspace, capped by the running request's token."""
    return sorted(token_scopes.restrict(pid, set(own_permissions(pid))))


def has_permission(pid: str, permission: str) -> bool:
    return permission in own_permissions(pid) and permission in token_scopes.restrict(pid, {permission})


def has_any(pid: str, *needed: str) -> bool:
    return any(has_permission(pid, p) for p in needed)


def account_permissions(pid: str) -> frozenset[str]:
    """The principal's account-level permissions (`account.*`): assignments at account scope only, whatever workspace is active. Never through a scope-limited API
    token: account standing is the person's, not a token's (a legacy or all-permissions token, which acts as its owner, and sessions keep it)."""
    if token_scopes.limited(pid):
        return frozenset()
    return _access(snapshot(), pid, None).permissions & perms.ACCOUNT_PERMISSIONS


def has_account_permission(pid: str, permission: str) -> bool:
    return permission in account_permissions(pid)


def is_account_admin(pid: str) -> bool:
    return has_account_permission(pid, "account.admin")


def is_admin(pid: str) -> bool:
    return has_permission(pid, "admin.manage")


def roles_of(pid: str, env: str | None = None) -> list[dict[str, str]]:
    """The roles that apply to the principal in `env` (default: the active workspace), group-inherited ones included."""
    return [{"id": rid, "name": name} for rid, name in access_of(pid, env).roles]


def entitlements_of(pid: str, env: str | None = None) -> list[dict[str, Any]]:
    """The entitlements a person, service principal or group holds in a workspace (default: the active one), each with where it comes from. An entitlement is held when
    the holder's permissions cover its whole bundle, whatever gave them: `direct` (the hidden entitlement role is assigned to the holder), `inherited` (it comes through
    a group, a role or being the owner, so removing it means changing that). Not capped by the running request's token: it describes the holder, not the caller. Empty
    for an unknown or inactive principal."""
    s = snapshot()
    scope = active_slug() if env is None else env
    if pid in s.principals:
        a = _access(s, pid, scope)
        held, contributions, owner = a.permissions, a.contributions, a.owner
        if not a.active:
            return []
    elif pid in s.group_names:
        contributions, owner = _contributions(s, pid, scope), False
        held = _net(contributions)
    else:
        return []
    from_roles = _net([c for c in contributions if c.role.kind != perms.ENTITLEMENT_ROLE_KIND])
    out: list[dict[str, Any]] = []
    for e in perms.ENTITLEMENT_LIST:
        if not set(e.permissions) <= held:
            continue
        sources: list[dict[str, Any]] = []
        for c in contributions:
            if c.assignment.effect == "allow" and c.role.kind == perms.ENTITLEMENT_ROLE_KIND and c.role.name == e.role:
                sources.append({"kind": "group" if c.via else "direct", "via": _group_path(s, c.via), "scope_type": c.assignment.scope_type, "scope_id": c.assignment.scope_id})
        if set(e.permissions) <= from_roles:
            via_roles = sorted({(c.role.name, tuple(_group_path(s, c.via))) for c in contributions
                                if c.assignment.effect == "allow" and c.role.kind != perms.ENTITLEMENT_ROLE_KIND and set(e.permissions) & c.permissions})
            sources.append({"kind": "role", "roles": [{"role": n, "via": list(v)} for n, v in via_roles]})
        if owner:
            sources.append({"kind": "owner"})
        out.append({"name": e.name, "label": e.label, "description": e.description, "sources": sources,
                    "direct": any(x["kind"] == "direct" for x in sources), "inherited": any(x["kind"] != "direct" for x in sources)})
    return out


def group_ids(pid: str) -> frozenset[str]:
    """Every group the principal is in, nested groups included (use this, not the principal's `groups`, for anything that decides access)."""
    return access_of(pid).groups


def group_names(pid: str) -> list[str]:
    s = snapshot()
    return sorted(s.group_names[g] for g in _closure(s, pid) if g in s.group_names)


def owner_id() -> str | None:
    return snapshot().owner_id


def is_owner(pid: str) -> bool:
    return pid == snapshot().owner_id


def principal_exists(pid: str) -> bool:
    return pid in snapshot().principals


def holds_without_group(pid: str, gid: str, permission: str, env: str | None = None) -> bool:
    """Dry run: would `pid` still hold `permission` if group `gid` did not exist (its assignments and every membership of it gone)? For the delete-group guard."""
    s = snapshot()
    alt = replace(s, parents={m: groups - {gid} for m, groups in s.parents.items()}, assignments={h: v for h, v in s.assignments.items() if h != gid}, memo={}, closure_memo={})
    return permission in _access(alt, pid, env).permissions


def has_workspace_assignment(pid: str, slug: str) -> bool:
    """Does the principal hold any role in workspace `slug` (directly or through groups)? That admits them to a workspace restricted to assigned people."""
    return any(c.assignment.scope_type == "workspace" and c.assignment.effect == "allow" for c in _access(snapshot(), pid, slug).contributions)


def account_admin_ids() -> list[str]:
    """Active users holding `account.admin` through account-scope assignments (the owner included)."""
    s = snapshot()
    return [p["id"] for p in s.principals.values() if p["active"] and p["kind"] == "user" and "account.admin" in _access(s, p["id"], None).permissions]


def account_holders(permission: str) -> list[str]:
    """Active users holding the account-level `permission` through account-scope assignments (the owner included): who a notification about the account goes to."""
    s = snapshot()
    return [p["id"] for p in s.principals.values() if p["active"] and p["kind"] == "user" and permission in _access(s, p["id"], None).permissions]


def holders(permission: str, env: str | None = None, *, kinds: tuple[str, ...] = ("user", "service_principal")) -> list[str]:
    """Active principals holding `permission` in `env` (default: the active workspace), for last-admin and review questions."""
    s = snapshot()
    scope = active_slug() if env is None else env
    return [p["id"] for p in s.principals.values() if p["active"] and p["kind"] in kinds and permission in _access(s, p["id"], scope).permissions]


def holds_if_workspace_roles(pid: str, slug: str, role_ids: list[str], permission: str) -> bool:
    """Dry run: would `pid` hold `permission` in workspace `slug` if the roles they hold directly there (manual ones) were exactly `role_ids`? Used by the account console to
    keep a workspace from losing its last administrator, and a person from losing their own access, before anything is written."""
    s = snapshot()
    keep = [a for a in s.assignments.get(pid, ()) if not (a.scope_type == "workspace" and a.scope_id == slug and a.effect == "allow" and a.source in ("manual", "migrated"))]
    extra = [Assignment("dry-run", "user", pid, rid, "workspace", slug, "allow", None, None, "", "", "manual", "") for rid in role_ids if rid in s.roles]
    alt = replace(s, assignments={**s.assignments, pid: [*keep, *extra]}, memo={})
    return permission in _access(alt, pid, slug).permissions


# ----------------------------------------------------------------------------------------------------------------------- request gate

# POSTs that change nothing in the workspace, so read-only roles may send them: choosing the environment to work in.
READ_ONLY_POSTS = frozenset({"/api/environments/switch"})
# Running a dataset of a published dashboard reads data on behalf of the viewer; the dashboards router itself refuses the draft to read-only roles.
# Subscribing yourself to a dashboard schedule (Databricks: CAN VIEW is enough, a consumer may do it) changes only your own email on that schedule; the router checks CAN_VIEW.
# Downloading rows the caller already sees (the grid posts them to be written as Excel or Parquet) reads nothing from the workspace.
# An AI Search query reads an index (the route itself needs catalog.read) and writes nothing.
# MLflow searches (runs, experiments, logged models, traces, latest model versions) are POSTs that read; `app.ml.gateway` filters them to what the caller may read.
# The Recents and Favorites of the Catalog are the person's own list (Databricks lets every user star and re-open objects); the router asks CAN_VIEW on the object it names.
READ_ONLY_POST_PATTERNS = (re.compile(r"^/api/dashboards/[^/]+/datasets/[^/]+/run$"), re.compile(r"^/api/dashboards/[^/]+/insights$"),  # insights read the published dashboard and ask a model; the router asks CAN_VIEW
                           re.compile(r"^/api/dashboards/[^/]+/schedules/[^/]+/subscription$"),
                           re.compile(r"^/api/alerts/[^/]+/subscription$"),  # an alert's CAN_RUN holder subscribes their own address; the router asks CAN_RUN
                           re.compile(r"^/api/catalog/(recents|favorites)$"),
                           re.compile(r"^/api/export/rows$"), re.compile(r"^/api/vector/indexes/[^/]+/query$"), token_scopes.MLFLOW_READ_POSTS)
# (path prefix, permission needed to change anything under it); first match wins.
MANAGE_PERMISSIONS: tuple[tuple[str, str], ...] = (
    ("/api/engines", "engines.manage"),
    ("/api/2.1/clusters", "engines.manage"),
    ("/api/warehouses", "warehouses.manage"),
    ("/api/gateway", "admin.manage"),
    ("/api/git", "catalog.write"),  # Git folders are workspace folders; every non-read route makes the server run git (the router asks again, routers/git.py `_writer`)
)
# Requests that make the server start a process, so they need `code.execute` whatever else the role holds, an administrator included: model serving loads the model's own Python into a
# scoring process, a training run and the feature store's Feast (`feast apply`, materialization, the feature server) are the platform's own processes started on a person's request. The
# feature store's writes also need `catalog.write`, like every other change to the catalog. (methods, path, permission, why). The router asks again with the same wording
# (`routers/ml_permissions.py runner`) and adds the object level (CAN_MANAGE, CAN_EDIT). Stopping, deleting, invoking and reading an endpoint are not here: they stay with the object
# levels, so a manager without `code.execute` can still shut it down; neither are the feature store's lookups (`online`, `historical`) or stopping its server.
_FEATURE_POSTS = re.compile(r"^/api/features/(entities|views|services|apply|materialize)/?$")  # each runs `feast apply` or materializes
_FEATURE_DELETES = re.compile(r"^/api/features/(entities|views|services)/[^/]+/?$")  # each runs `feast apply`
_POST, _DELETE = frozenset({"POST"}), frozenset({"DELETE"})
EXECUTE_ROUTES: tuple[tuple[frozenset[str], re.Pattern[str], str, str], ...] = (
    (_POST, re.compile(r"^/api/serving/?$"), "code.execute", "it runs the model's code on the server"),
    (_POST, re.compile(r"^/api/serving/[^/]+/start/?$"), "code.execute", "it runs the model's code on the server"),
    (frozenset({"PATCH", "PUT"}), re.compile(r"^/api/serving/[^/]+/?$"), "code.execute", "it runs the model's code on the server"),
    (_POST, re.compile(r"^/api/experiments/train/?$"), "code.execute", "it trains a model on the server"),
    (_POST, _FEATURE_POSTS, "code.execute", "it runs the Feast feature store on the server"),
    (_DELETE, _FEATURE_DELETES, "code.execute", "it runs the Feast feature store on the server"),
    (_POST, re.compile(r"^/api/features/server/start/?$"), "code.execute", "it starts the Feast feature server"),
    (_POST, re.compile(r"^/api/evals/runs/?$"), "code.execute", "it starts an evaluation: the agent's tools run as you and its results are recorded by a process of the platform"),
    (_POST, _FEATURE_POSTS, "catalog.write", "it changes the feature store"),
    (_DELETE, _FEATURE_DELETES, "catalog.write", "it changes the feature store"),
)
# Routers that decide every action themselves, by their own permission: the access API (identity.manage), the people, service principal and group routes under
# /api/settings and the SCIM API (identity.manage, identity.read), the AI routers (`ai.governance.manage`, `ai.activity.read`;
# a Security Admin holds no write permission, so the coarse gate must not refuse it), the setup companion (a Viewer keeps their own tour; each action needs the permission of the feature it touches),
# and the notification center and Learn (a Viewer reads, clears and configures their own notifications and keeps their own progress; the mail server needs admin, a dashboard's viewer list a write permission).
SELF_GATED_PREFIXES = ("/api/rbac", "/api/settings/users", "/api/settings/service-principals", "/api/settings/groups", "/api/2.0/preview/scim/v2",
                       "/api/ai-governance", "/api/ai-protection", "/api/diagnostics", "/api/onboarding", "/api/notifications", "/api/learn",
                       "/api/2.0/ip-access-lists")  # the IP access lists API needs the account admin role (app.account.deps), whatever role the caller holds in the active workspace
# The Databricks style account APIs, `/api/2.0/accounts/{account_id}/...` and `/api/2.1/accounts/{account_id}/...`: served by the control plane (the proxy routes them there) next to `/api/account`.
ACCOUNT_API_PREFIXES = ("/api/2.0/accounts/", "/api/2.1/accounts/")


def route_denial(held: set[str] | frozenset[str], method: str, path: str) -> str | None:
    """None when a person holding `held` may send this request, else the reason. The coarse gate: reading is open to every signed-in person, changing
    anything needs a write permission (read-only roles cannot), and a few areas need their own manage permission. Routers refine it per action."""
    if method not in SAFE_METHODS and (held & WRITE_PERMISSIONS or "admin.manage" in held):  # a role that cannot write at all gets the read-only reason below
        for methods, pattern, needed, why in EXECUTE_ROUTES:
            if method in methods and pattern.match(path) and needed not in held:
                return f"This action needs the {needed} permission: {why}."
    if method in SAFE_METHODS or path in READ_ONLY_POSTS or "admin.manage" in held or any(p.match(path) for p in READ_ONLY_POST_PATTERNS):
        return None
    if path == "/api/account" or path.startswith(("/api/account/", *ACCOUNT_API_PREFIXES)):
        return None  # the account console API and the Databricks style account APIs check the account roles themselves (app.account.deps)
    if any(path == p or path.startswith(p + "/") for p in SELF_GATED_PREFIXES):
        return None  # decided per action by the router itself: app.routers.rbac (identity.manage, group ownership) and the AI routers (ai.governance.manage, ai.activity.read)
    if not held & WRITE_PERMISSIONS:
        return "Your role is read-only. Ask an admin for the Editor role to change this."
    for prefix, needed in MANAGE_PERMISSIONS:
        if path == prefix or path.startswith(prefix + "/"):
            if prefix == "/api/warehouses" and path != prefix:
                return None  # one warehouse: its router asks the object's access list (start CAN_USE, stop, edit, delete and share CAN_MANAGE); only creating one needs the permission
            if needed not in held:
                return f"This action needs the {needed} permission."
    return None


def authorize_request(pid: str, method: str, path: str) -> str | None:
    """The request gate for a principal in the active workspace (see `route_denial`); the token's scopes cap what they hold. A refused request still passes when it is on
    the allow-list of asking, invoking and commenting (`object_posts`) and the resolver grants the matching object level (CAN_QUERY, CAN_RUN, CAN_VIEW)."""
    reason = route_denial(set(effective_permissions(pid)), method, path)
    if reason:
        from app.auth import object_posts  # local: it asks this module's resolver
        if object_posts.allows(pid, method, path):
            return None
    return reason


def is_read_only(pid: str) -> bool:
    """True for a person the coarse gate treats as read-only: no write permission and not a workspace administrator. Such a person can still ask a Vyx space or query an
    endpoint they were granted (`object_posts`); what they ask for must never change data."""
    held = set(effective_permissions(pid))
    return not held & WRITE_PERMISSIONS and "admin.manage" not in held


# ------------------------------------------------------------------------------------------------------------------------- object access


def parent_of(kind: str, obj: str) -> tuple[str, str] | None:
    """The container whose access list `obj` inherits: folder for notebooks, queries, dashboards, alerts and folders; catalog for a schema; schema for a table."""
    spec = perms.OBJECT_KINDS.get(kind)
    if spec is None:
        return None
    try:
        if kind in ("schema", "table"):
            head, _, _ = obj.rpartition(".")
            return (spec.parent, head) if head and spec.parent else None
        if kind in perms.WORKSPACE_ITEM_KINDS:
            folder = _parent_folder(kind, obj)
            return ("folder", folder) if folder and folder != _root_id() else None
    except (LookupError, ValueError, KeyError):
        return None
    return None


def _root_id() -> str:
    from app.stores import workspace
    return workspace.ROOT_ID


def _external_owner(kind: str, obj: str) -> str | None:
    """The recorded creator of a dashboard or an alert (stores of their own), from the bulk index when one is open; None when there is no such object."""
    b = _bulk.get()
    if kind == "dashboard":
        from app.stores import dashboards
        return b.dashboard_owners.get(obj) if b is not None else dashboards.owner_of(obj)
    from app.stores import alerts
    return b.alert_owners.get(obj) if b is not None and b.workspace else alerts.owner_of(obj)


def _parent_folder(kind: str, obj: str) -> str | None:
    """The id of the folder a workspace item is filed in (a dashboard or alert is filed by placement), from the bulk index when one is open."""
    from app.stores import workspace
    b = _bulk.get()
    if kind in ("dashboard", "alert"):
        filed = (b.places if b is not None else workspace.placements()).get((kind, obj))
        if filed is None:  # one nobody filed lives in its owner's home, so that folder's access list reaches it
            owner = _external_owner(kind, obj)
            return workspace.default_parent(owner) if owner is not None else None
        return filed
    if b is not None:
        node = b.nodes.get(obj)
        if node is None or (kind == "folder" and node[0] != "folder"):
            raise LookupError("not found")
        return node[1]
    return workspace.item(obj, "folder")["parent_id"] if kind == "folder" else workspace.item(obj)["parent_id"]


def chain_of(kind: str, obj: str) -> list[tuple[str, str]]:
    """The object, then each container up to the top. Cycle-safe and bounded."""
    out = [(kind, obj)]
    seen = {(kind, obj)}
    while len(out) < 40:
        up = parent_of(*out[-1])
        if up is None or up in seen:
            break
        out.append(up)
        seen.add(up)
    return out


def owner_of(kind: str, obj: str) -> str | None:
    """The username of the person who created the object, for every kind whose creator always manages it: the ones that record it in their own store (warehouse, Vyx space,
    app, job, folder, notebook, query, dashboard, alert) and the ones recorded in the owners table of the ML store (`ml.set_owner`: serving and gateway endpoints, registered models,
    experiments, feature views, agents, MCP servers, ingestion pipelines, projects and Document Intelligence objects). Not inherited from a container: owning a folder gives nothing over what is
    filed in it. Catalogs, schemas and tables have owners of their own (`data_access`) and secrets record theirs in the access entry made at creation."""
    try:
        if kind == "warehouse":
            from app.stores import compute
            return compute.get_warehouse(obj)["created_by"]
        if kind == "vyx-space":
            from app.stores import vyx
            space = vyx.get_space(obj)
            return space["owner"] if space else None
        if kind == "app":
            from app.stores import apps
            row = apps.get(obj)
            return row["created_by"] if row else None
        if kind == "job":
            from app.stores import jobs
            b = _bulk.get()
            if b is not None:  # a list asks about every job: one query for all creators, made when the first is needed
                if b.job_owners is None:
                    b.job_owners = jobs.owner_index()
                return b.job_owners.get(obj)
            job = jobs.get_job(int(obj))
            return job["owner"] if job else None
        if kind in ("dashboard", "alert"):
            return _external_owner(kind, obj)
        if kind in ("folder", "notebook", "query", "file"):
            from app.stores import workspace
            b = _bulk.get()
            if b is not None:
                node = b.nodes.get(obj)
                return node[2] if node is not None and node[0] == kind else None
            return workspace.item(obj, kind)["owner"]
    except (LookupError, ValueError, KeyError, settings_store.NotFound):
        return None
    if kind in data_access.DATA_KINDS or kind == "secret" or kind not in perms.OBJECT_KINDS:
        return None
    from app.stores import ml
    b = _bulk.get()
    return b.owners.get((kind, obj)) if b is not None else ml.owner_of(kind, obj)


def is_object_owner(pid: str, kind: str, obj: str) -> bool:
    """True for the person who created the object. A creator that is a placeholder (`workspace`, `unassigned`, `me`) is nobody: no account holds the right through it."""
    from app.stores import workspace
    owner = owner_of(kind, obj)
    person = snapshot().principals.get(pid)
    return bool(owner and owner not in workspace.PLACEHOLDER_OWNERS and person and person["username"] == owner)


@dataclass
class _Bulk:
    nodes: dict[str, tuple[str, str | None, str]]  # workspace node id -> (kind, parent folder, creator)
    places: dict[tuple[str, str], str]  # (kind, id) of a dashboard, alert or prep flow -> the folder it is filed in
    dashboard_owners: dict[str, str]
    acl: dict[tuple[str, str], list[dict[str, str]]]  # (kind, id) -> its access list, for every kind that keeps one in the ML store
    owners: dict[tuple[str, str], str]  # (kind, id) -> creator, for the kinds recorded in the ML store's owners table
    workspace: bool = True  # False: built by `bulk_ml`, which did not read the workspace tree
    alert_owners: dict[str, str] = field(default_factory=dict)  # alert id -> creator
    job_owners: dict[str, str] | None = None  # job id -> creator, read on first use


_bulk: ContextVar[_Bulk | None] = ContextVar("rbac_bulk", default=None)


@contextmanager
def bulk() -> Iterator[None]:
    """Answer the parent, creator and access-list questions of folders, notebooks, queries, dashboards and the ML and AI kinds from a few queries made now, not one or more per
    object. Wrap a loop that asks `can_object` for every row of a list in it (see `visible`). The decisions are the same; only where the answers come from changes. Do not hold
    it across a write to workspace items, their creators or any access list."""
    held = _bulk.get()
    if held is not None and held.workspace:
        yield
        return
    from app.stores import alerts, dashboards, ml, workspace
    nodes = workspace.index()  # first: opening the workspace store also writes the Shared folder's list, which the access lists read next must include
    acl, owners = _acl_and_owners(ml)
    token = _bulk.set(_Bulk(nodes, workspace.placements(), dashboards.owner_index(), acl, owners, alert_owners=alerts.owner_index()))
    try:
        yield
    finally:
        _bulk.reset(token)


_acl_memo: tuple[tuple[Any, ...], dict[tuple[str, str], list[dict[str, str]]], dict[tuple[str, str], str]] | None = None
_acl_memo_lock = threading.Lock()


def _acl_and_owners(ml: Any) -> tuple[dict[tuple[str, str], list[dict[str, str]]], dict[tuple[str, str], str]]:
    """Every access list and every creator of the ML store, indexed by (kind, id). Building it reads every access-list row (190,000 of them took about 250 ms), and every
    filtered list asks for it, so it is kept until the store changes: `ml.ACL_GEN` moves when this process writes an access list or a creator, and `ml.signature()` (the file's
    modification time and size) moves when any other process writes the file. The key is read before the rows are, so a write that lands while they are read is seen next time.
    The index is read-only to its users (`can_object`, `share_entries` only look things up)."""
    global _acl_memo
    key = (ml.ACL_GEN, ml.signature())
    held = _acl_memo
    if held is not None and held[0] == key:
        return held[1], held[2]
    with _acl_memo_lock:
        key = (ml.ACL_GEN, ml.signature())
        held = _acl_memo
        if held is not None and held[0] == key:  # another thread built it while this one waited
            return held[1], held[2]
        acl: dict[tuple[str, str], list[dict[str, str]]] = {}
        for e in ml.all_acl():
            acl.setdefault((e["kind"], e["object"]), []).append({"principal_kind": e["principal_kind"], "principal_id": e["principal_id"], "level": e["level"]})
        owners = ml.all_owners()
        _acl_memo = (key, acl, owners)
        return acl, owners


@contextmanager
def bulk_ml() -> Iterator[None]:
    """`bulk` for lists of the ML and AI kinds only: creators and access lists from two queries, without reading the workspace tree."""
    if _bulk.get() is not None:
        yield
        return
    from app.stores import ml
    acl, owners = _acl_and_owners(ml)
    token = _bulk.set(_Bulk({}, {}, {}, acl, owners, workspace=False))
    try:
        yield
    finally:
        _bulk.reset(token)


def visible(pid: str, kind: str, ids: list[str], needed: str = "CAN_VIEW") -> set[str]:
    """Which of `ids` (all of one kind) the person holds `needed` on: the filter every list goes through."""
    with (bulk() if kind in perms.WORKSPACE_ITEM_KINDS else bulk_ml() if kind not in data_access.DATA_KINDS and kind != "warehouse" else nullcontext()):
        return {i for i in ids if can_object(pid, kind, i, needed)}


def share_entries(kind: str, obj: str) -> list[dict[str, str]]:
    """Exactly what the share route of this object stores: [{principal_kind, principal_id, level}]."""
    if kind == "warehouse":
        from app.stores import compute
        return compute.list_acl(obj)
    b = _bulk.get()
    if b is not None:
        return b.acl.get((kind, obj), [])
    from app.stores import ml
    return ml.list_acl(kind, obj)


def _name_index(s: Snapshot) -> dict[str, tuple[str, str]]:
    """Lower-cased user or group name -> (principal kind, id), for grants made by name in Catalog > Permissions. A user name wins over a group of the same name."""
    if s.names is None:
        idx = {n.lower(): ("group", g) for g, n in s.group_names.items()}
        idx.update({p["username"].lower(): ("user", p["id"]) for p in s.principals.values()})
        s.names = idx
    return s.names


def acl_entries(kind: str, obj: str) -> list[dict[str, str]]:
    """The access list of one object: [{principal_kind, principal_id, level}]: what its share route stores, and for catalog, schema and table also the grants made
    in Catalog > Permissions. A grant to `account users` has principal_kind `all`; one to a name that is no user or group (yet) has principal_kind `name`."""
    if kind not in data_access.DATA_KINDS:
        return share_entries(kind, obj)
    idx = _name_index(snapshot())
    out: list[dict[str, str]] = []
    for e in data_access.local().entries(kind, obj):
        hit = idx.get(e["principal_id"]) if e["principal_kind"] == "name" else None
        out.append({"principal_kind": hit[0], "principal_id": hit[1], "level": e["level"]} if hit else {k: e[k] for k in ("principal_kind", "principal_id", "level")})
    return out


def inherited_entries(kind: str, obj: str) -> list[dict[str, str]]:
    """The entries an object inherits from its containers (folder, catalog, schema), each tagged with the container it comes from."""
    return [{**e, "kind": k, "object": o} for k, o in chain_of(kind, obj)[1:] for e in acl_entries(k, o)]


def _rules_on(chain: list[tuple[str, str]]) -> list[dict[str, Any]]:
    from app.stores import policies
    rules = policies.snapshot()["model_rules"]
    return [r for r in rules if any(r["kind"] == k and r["object"] in (o, "*") for k, o in chain)]


def _mine(entry_kind: str, entry_id: str, pid: str, groups: frozenset[str]) -> bool:
    return entry_id == pid if entry_kind == "user" else entry_id in groups


def acl_restricted(kind: str, obj: str) -> bool:
    """True when the object (or a container it inherits from) has an access list or an allow rule, or is a catalog, schema or table in `grants` mode: it is then
    closed to people the list does not name."""
    chain = chain_of(kind, obj)
    if kind in data_access.DATA_KINDS:
        src = data_access.local()
        if src.mode == "grants" or any(not (e["container_only"] and kind == "table") for k, o in chain for e in src.entries(k, o)):
            return True
    elif any(acl_entries(k, o) for k, o in chain):
        return True
    return any(r["effect"] == "allow" for r in _rules_on(chain))


@dataclass
class ObjectDecision:
    allowed: bool
    reason: str
    steps: list[dict[str, Any]]
    missing: tuple[str, str, str] | None = None  # (usage privilege, kind, name) of the container that refused: a grant on a table is not enough without USE CATALOG and USE SCHEMA above it


def _decide_system(pid: str, obj: str, needed: str, steps: list[dict[str, Any]]) -> ObjectDecision:
    """The system catalog, its schemas and tables: readable and visible with the permission of the table (audit.read for the audit log, catalog.read for the lineage tables;
    for the catalog and the schema, either), capped by the API token's scopes; changeable and manageable by nobody. Grants, owners, access lists and the catalog.read default do
    not apply to it (`governance/system_tables.py`). What a lineage table shows each person is decided row by row (`governance/lineage_tables.py`)."""
    from app.governance import system_tables  # local: the governance package imports this module

    if needed not in ("CAN_VIEW", "CAN_READ"):
        steps.append({"step": "system", "effect": "deny", "text": "System tables are read-only: nobody can change them, grant on them or own them."})
        return ObjectDecision(False, "System tables are read-only.", steps)
    wanted = system_tables.permissions_for(obj)
    for permission in wanted:
        if has_permission(pid, permission):
            steps.append({"step": "system", "effect": "grant", "text": f"Holds {permission} in this workspace: system tables can be read by holders of {permission}."})
            return ObjectDecision(True, f"Holds {permission}.", steps)
    needs = " or ".join(wanted)
    steps.append({"step": "system", "effect": "deny", "text": f"This system table is read with the {needs} permission, which this person does not hold."})
    return ObjectDecision(False, f"Needs {needs}.", steps)


def decide_object(pid: str, kind: str, obj: str, needed: str, *, source: Any = None, privilege: str | None = None) -> ObjectDecision:
    """The object-level decision with the evidence for it. `can_object` and `explain` both come from here, so they cannot disagree. `source` is where the grants of a
    catalog, schema or table come from (default: this workspace's own; a shared metastore passes its own). `privilege` names what the check stands for when it is not the
    data of a table (`READ VOLUME`, `WRITE VOLUME`, `EXECUTE`, `CREATE TABLE` ...): only a grant of that privilege, MANAGE or ALL PRIVILEGES counts, as in Databricks."""
    spec = perms.OBJECT_KINDS.get(kind)
    steps: list[dict[str, Any]] = []
    if spec is None or needed not in spec.levels:
        return ObjectDecision(False, f"{kind} has no level {needed}", steps)
    levels = list(spec.levels)
    if not token_scopes.acl_allows(pid, kind, needed, levels):
        steps.append({"step": "token", "effect": "deny", "text": f"The API token's scopes do not allow {needed} on a {spec.label.lower()}."})
        return ObjectDecision(False, "The API token's scopes do not allow this level.", steps)
    if source is None and kind in data_access.DATA_KINDS and obj.split(".", 1)[0].lower() == "system":
        return _decide_system(pid, obj, needed, steps)  # the `system` catalog belongs to audit.read (audit) and catalog.read (lineage), not to grants or ownership
    if has_permission(pid, "admin.manage"):
        steps.append({"step": "admin", "effect": "grant", "text": "Holds admin.manage in this workspace: workspace administrators are not limited by object access lists or deny rules."})
        return ObjectDecision(True, "Workspace administrator.", steps)
    if kind in data_access.DATA_KINDS and has_permission(pid, "catalog.admin"):
        steps.append({"step": "admin", "effect": "grant", "text": "Holds catalog.admin in this workspace: data stewards read and change every catalog, schema and table whatever the grants say."})
        return ObjectDecision(True, "Data steward (catalog.admin).", steps)
    decision = _decide_lists(pid, group_ids(pid), is_object_owner(pid, kind, obj), kind, obj, needed, steps, source, data_access.domain_for(privilege))
    if decision.allowed and kind in data_access.DATA_KINDS and decision.steps and decision.steps[-1].get("step") == "default" and not has_permission(pid, "catalog.read"):
        # Open mode makes an unrestricted table readable by "every member with catalog.read". This stays outside the memoised list decision, because the answer depends on
        # the caller's permissions (and an API token's scopes), which the memo does not key on.
        return ObjectDecision(False, "Needs catalog.read.", [*decision.steps[:-1], {"step": "default", "effect": "deny", "text": f"No access list restricts this {spec.label.lower()}, but "
                                                                                                       "reading what is open needs the catalog.read permission, which this person does not hold."}])
    return decision


def decide_group_object(gid: str, kind: str, obj: str, needed: str) -> ObjectDecision:
    """What the members of group `gid` (through it and the groups it is nested in) get from deny rules and access lists: the "who gets what" check of Governance.
    A group holds no role, so there is no administrator or creator bypass here."""
    spec = perms.OBJECT_KINDS.get(kind)
    if spec is None or needed not in spec.levels:
        return ObjectDecision(False, f"{kind} has no level {needed}", [])
    return _decide_lists(f"group:{gid}", frozenset({gid, *_closure(snapshot(), gid)}), False, kind, obj, needed, [])


def _subject_names(pid: str, groups: frozenset[str]) -> frozenset[str]:
    """The lower-cased names a grant made by name may use for this subject: their user name and the name of every group they belong to."""
    s = snapshot()
    names = {s.group_names[g].lower() for g in groups if g in s.group_names}
    person = s.principals.get(pid)
    if person:
        names.add(person["username"].lower())
    return frozenset(names)


def _decision_memo(src: data_access.LocalSource) -> dict[Any, ObjectDecision]:
    """Decisions on catalogs, schemas and tables, kept until the identity data, the policies or the grants change (each is a new object when it does)."""
    from app.stores import policies
    refs = (snapshot(), policies.snapshot())
    held = src.snap.memo_key
    if held is None or held[0] is not refs[0] or held[1] is not refs[1]:
        src.snap.memo.clear()
        src.snap.memo_key = refs
    return src.snap.memo


def _decide_lists(pid: str, groups: frozenset[str], owned: bool, kind: str, obj: str, needed: str, steps: list[dict[str, Any]], source: Any = None,
                  domain: str = "table") -> ObjectDecision:
    """Deny rules, the creator, then access lists and allow rules along the container chain, for a subject made of `pid` and `groups`. For a catalog, schema or
    table the grants, the owners and the workspace's table access mode come from the source; in `grants` mode an object nobody granted is closed, in `open` mode it
    is open until something restricts it. `domain` is the kind of use the check stands for (`data_access.domain_for`)."""
    spec = perms.OBJECT_KINDS[kind]
    data = kind in data_access.DATA_KINDS
    src = (source or data_access.local()) if data else None
    memo = key = None
    if src is not None and src.memoizable and not steps:
        memo, key = _decision_memo(src), (pid, kind, obj.lower(), needed, active_slug(), domain)
        if (hit := memo.get(key)) is not None:
            return hit
    decision = _decide_chain(pid, groups, owned, kind, obj, needed, steps, spec, src, domain)
    if memo is not None:
        memo[key] = decision
    return decision


def _reaches(e: dict[str, Any], k: str, o: str, kind: str, obj: str, needed: str, domain: str) -> bool:
    """Does this grant, made on `k` `o` (the object or a container of it), say anything about the check on `kind` `obj`? USE CATALOG and USE SCHEMA describe the container they
    are granted on and never what is inside it. SELECT, READ VOLUME, EXECUTE and the CREATE privileges each cover one kind of use only; browsing to a catalog or schema is
    open to every privilege inside it, a table is seen only through a privilege about its own kind of use."""
    p = e.get("privilege")
    if p in data_access.USAGE.values() and (k, o.lower()) != (kind, obj.lower()):
        return False
    return data_access.applies(p, domain) if kind == "table" or needed != "CAN_VIEW" else True


def _usage_gap(src: Any, chain: list[tuple[str, str]], kind: str, domain: str, pid: str, groups: frozenset[str], names: frozenset[str]) -> ObjectDecision | None:
    """Databricks: reading or changing anything inside a catalog needs USE CATALOG on it, and anything inside a schema USE SCHEMA; owning or holding MANAGE or ALL PRIVILEGES on the
    container (or above it) stands in for the usage privilege. Having SELECT on a table is not enough without them: the owner of a catalog or schema decides who may come in, whatever
    a table's owner hands out. Creating something is done inside its container, so the container itself needs it too. Returns the refusal, or None when usage is in order."""
    inside = chain if domain.startswith("CREATE ") else chain[1:]
    for ck, cn in inside:
        want = data_access.USAGE.get(ck)
        if want is None:
            continue
        up = chain_of(ck, cn)
        if src.owned(up, names) or any(data_access.entry_matches(e, pid, groups, names) and (e.get("privilege") in (want, "MANAGE", "ALL PRIVILEGES"))
                                       for k2, o2 in up for e in src.entries(k2, o2)):
            continue
        text = f"{want} on {ck} {cn} is also needed: a grant on what is inside does not open a {ck} to someone who may not use it. Ask its owner or someone holding MANAGE on it."
        return ObjectDecision(False, f"Needs {want}.", [{"step": "usage", "effect": "deny", "kind": ck, "object": cn, "text": text}], (want, ck, cn))
    return None


def _decide_chain(pid: str, groups: frozenset[str], owned: bool, kind: str, obj: str, needed: str, steps: list[dict[str, Any]], spec: perms.ObjectKind,
                  src: Any, domain: str = "table") -> ObjectDecision:
    levels = list(spec.levels)
    floor = levels.index(needed)
    chain = chain_of(kind, obj)
    rules = _rules_on(chain)
    names = _subject_names(pid, groups) if src is not None else frozenset()
    for r in rules:
        if r["effect"] == "deny" and _mine(r["principal_kind"], r["principal_id"], pid, groups) and floor >= levels.index(r["level"]):
            steps.append({"step": "deny", "effect": "deny", "kind": r["kind"], "object": r["object"], "level": r["level"], "principal": r["principal_name"],
                          "text": f"Deny rule: {r['principal_name']} is denied {r['level']} and above on {r['kind']} {r['object']}" + (f" ({r['note']})" if r["note"] else "") + ". A deny beats every grant."})
            return ObjectDecision(False, "Blocked by a deny rule.", steps)
    if owned:
        steps.append({"step": "owner", "effect": "grant", "text": f"Created this {spec.label.lower()}: the creator always manages it."})
        return ObjectDecision(True, "Creator of the object.", steps)
    if src is not None and src.owned(chain, names):
        steps.append({"step": "owner", "effect": "grant", "text": f"Owns this {spec.label.lower()} or a container of it: owners hold every privilege on what they own."})
        return ObjectDecision(True, "Owner.", steps)
    granted: dict[str, Any] | None = None
    restricted = False
    gap: ObjectDecision | None = None
    for k, o in chain:
        k_levels = list(perms.OBJECT_KINDS[k].levels) if k in perms.OBJECT_KINDS else levels
        for e in (src.entries(k, o) if src is not None else acl_entries(k, o)):
            if e.get("container_only") and (kind == "table" or floor < levels.index("CAN_EDIT")):
                continue  # a create-only grant says nothing about reading what is already there; it only closes the container to people it does not name when they want to change it
            if src is not None and not _reaches(e, k, o, kind, obj, needed, domain):
                continue  # a grant about another kind of use (READ VOLUME on a schema, for its tables) or the usage privilege of a container above
            if src is not None and src.mode != "grants" and e.get("privilege") in data_access.USAGE.values():
                continue  # `open` mode does not ask for usage, so a usage grant (kept from the `grants` days) closes nothing
            restricted = True
            if data_access.entry_matches(e, pid, groups, names) and e["level"] in k_levels and k_levels.index(e["level"]) >= _equivalent(k_levels, needed):
                if src is not None and e.get("privilege") and src.mode == "grants" and floor > 0:
                    gap = gap or _usage_gap(src, chain, kind, domain, pid, groups, names)
                    if gap:
                        continue  # an access-list entry or another grant may still reach this object; the gap decides if none does
                via = "directly" if e["principal_kind"] == "user" else "through a group"
                steps.append({"step": "acl", "effect": "grant", "kind": k, "object": o, "level": e["level"], "principal_kind": e["principal_kind"], "principal_id": e["principal_id"],
                              "inherited": (k, o) != (kind, obj), "text": f"{e.get('privilege') or e['level']} on {k} {o}, {via}" + (" (inherited from the container)" if (k, o) != (kind, obj) else "") + "."})
                granted = e
                break
        for r in rules:
            if r["effect"] == "allow" and r["kind"] == k and r["object"] in (o, "*"):
                restricted = True
                if r["level"] in levels and levels.index(r["level"]) >= floor and _mine(r["principal_kind"], r["principal_id"], pid, groups):
                    steps.append({"step": "rule", "effect": "grant", "kind": k, "object": o, "level": r["level"], "principal": r["principal_name"],
                                  "text": f"Allow rule: {r['principal_name']} holds {r['level']} on {k} {o}."})
                    granted = r
        if granted:
            return ObjectDecision(True, "Granted by an access list or rule.", steps)
    if gap:
        return ObjectDecision(False, gap.reason, [*steps, *gap.steps], gap.missing)
    if src is not None and needed == "CAN_VIEW" and kind in ("catalog", "schema"):
        entries_below, owners_below = src.below(kind, obj)
        if any(data_access.entry_matches(e, pid, groups, names) for e in entries_below) or any(o in names for o in owners_below):
            steps.append({"step": "acl", "effect": "grant", "text": f"A grant or ownership inside this {spec.label.lower()} lets the person browse to it."})
            return ObjectDecision(True, "Holds a grant inside.", steps)
    if not restricted:
        if src is not None and src.mode == "grants":
            steps.append({"step": "default", "effect": "deny", "text": _missing_text(kind, obj, needed, "No grant gives you")})
            return ObjectDecision(False, "No grant.", steps)
        if spec.follows_setting and workspace_visibility.private():
            return _private_item(kind, obj, floor, levels, steps)
        if kind in perms.WORKSPACE_ITEM_KINDS and any(k == "folder" and _is_home(o) for k, o in chain):
            return _private_item(kind, obj, floor, levels, steps, home=True)  # open mode follows Databricks: the personal folders (Users/<name>, Unassigned) stay private
        if spec.shared and floor <= levels.index(spec.shared):
            steps.append({"step": "default", "effect": "grant", "text": f"No access list on this {spec.label.lower()}: it is open to every signed-in person who holds the permission for it"
                          + ("." if spec.shared == levels[-1] else f", up to {spec.shared}.")})
            return ObjectDecision(True, "No access list: open.", steps)
        steps.append({"step": "default", "effect": "deny", "text": f"A {spec.label.lower()} with no access list is closed to everyone but its creator and administrators."
                      if not spec.shared else f"A {spec.label.lower()} with no access list is open to {spec.shared} only; more needs a grant, or being its creator."})
        return ObjectDecision(False, "Closed by default.", steps)
    steps.append({"step": "acl", "effect": "deny", "text": _missing_text(kind, obj, needed, "The access list does not give you") if src is not None
                  else f"The access list exists and does not give this person, or a group they belong to, {needed} or stronger."})
    return ObjectDecision(False, "Not on the access list.", steps)


def _is_home(folder_id: str) -> bool:
    """A person's home folder (Users/<name>) or the Unassigned folder: the folders directly under Users."""
    from app.stores import workspace
    b = _bulk.get()
    try:
        if b is not None and b.workspace:
            node = b.nodes.get(folder_id)
            return node is not None and node[0] == "folder" and node[1] == workspace.USERS_ID
        return workspace.item(folder_id, "folder")["parent_id"] == workspace.USERS_ID
    except (LookupError, ValueError, KeyError):
        return False


def _private_item(kind: str, obj: str, floor: int, levels: list[str], steps: list[dict[str, Any]], *, home: bool = False) -> ObjectDecision:
    """An object of a kind the workspace setting governs, with no access list, in a workspace whose items are private, or (`home`) in a personal folder of an open one: only its
    creator and administrators (decided before this point) hold any level. The one exception is a container the workspace itself owns (Users, Git folders): everyone may open it and put their own work in
    it (CAN_EDIT); what is inside is decided item by item."""
    label = perms.OBJECT_KINDS[kind].label.lower()
    from app.stores import workspace
    if kind == "folder" and owner_of(kind, obj) == workspace.SYSTEM_OWNER and floor <= levels.index("CAN_EDIT"):
        steps.append({"step": "default", "effect": "grant", "text": f"This {label} belongs to the workspace: everyone may open it and add their own work. What is in it is private to its creator."})
        return ObjectDecision(True, "Workspace container.", steps)
    if home:
        text = (f"This {label} is in a personal folder (Users/<name> or Unassigned): it is open only to its creator, workspace administrators and the people or groups it is shared with. "
                "Its creator can share it from the Share button, or move it to the Shared folder.")
    elif kind in perms.WORKSPACE_ITEM_KINDS:
        text = (f"Workspace items are private: this {label} is open only to its creator, workspace administrators and the people or groups it is shared with. "
                "Its creator can share it from the Share button, or move it to the Shared folder.")
    else:
        text = (f"This {label} is private: it is open only to its creator, workspace administrators and the people or groups it is shared with. "
                "Its creator or a workspace administrator can share it from the Share button.")
    steps.append({"step": "default", "effect": "deny", "text": text})
    return ObjectDecision(False, "Private: not shared with you.", steps)


def _missing_text(kind: str, obj: str, needed: str, lead: str) -> str:
    """What a refused catalog, schema or table read says: the missing privilege and who can hand it out."""
    label = perms.OBJECT_KINDS[kind].label.lower()
    return (f"{lead} {data_access.privilege_for(kind, needed)} on {label} {obj}. Ask its owner, someone holding MANAGE on it or a container of it, or a workspace administrator "
            "to grant it in Catalog > Permissions.")


def grantors(kind: str, obj: str) -> list[str]:
    """Who can hand out access on a catalog, schema or table besides workspace administrators: the owners of it and of its containers, and the people and groups
    holding MANAGE on them. Names, for an error message."""
    src, s = data_access.local(), snapshot()
    out: list[str] = []
    for k, o in chain_of(kind, obj):
        if (owner := src.snap.owners.get(o.lower())):
            out.append(owner)
        for e in src.entries(k, o):
            if e["level"] != "CAN_MANAGE" or e["container_only"]:
                continue
            if e["principal_kind"] == "user":
                out.append(s.principals.get(e["principal_id"], {}).get("username", ""))
            elif e["principal_kind"] == "group":
                out.append(s.group_names.get(e["principal_id"], ""))
            else:
                out.append(e["principal_id"])
    return list(dict.fromkeys(n for n in out if n))


def _equivalent(entry_levels: list[str], needed: str) -> int:
    """The index a container's level must reach to satisfy `needed` on the child: the same level name in the container's own vocabulary (CAN_MANAGE on a folder gives
    CAN_MANAGE on a notebook), or the strongest level when the container has no level of that name."""
    return entry_levels.index(needed) if needed in entry_levels else len(entry_levels) - 1


def can_object(pid: str, kind: str, obj: str, needed: str) -> bool:
    return decide_object(pid, kind, obj, needed).allowed


def holds_privilege(pid: str, kind: str, obj: str, privilege: str, *, source: Any = None) -> bool:
    """Does the person hold one named privilege (`APPLY TAG`, `READ METADATA` ...) on a catalog, schema or table that has no level of its own: through a grant to them or a
    group of theirs on it or a container of it, through MANAGE, through ALL PRIVILEGES (which implies every privilege but MANAGE and READ METADATA), through owning it or a
    container, or as a workspace administrator or data steward? The usage privileges above the object are required, as for every other use of what is inside a container."""
    if kind not in data_access.DATA_KINDS or not token_scopes.acl_allows(pid, kind, "CAN_VIEW", list(perms.OBJECT_KINDS[kind].levels)):
        return False
    if source is None and obj.split(".", 1)[0].lower() == "system":
        return False  # system tables are read-only: no privilege on them, APPLY TAG included, is held by anyone (`governance/system_tables.py`)
    if has_permission(pid, "admin.manage") or has_permission(pid, "catalog.admin"):
        return True
    src = source or data_access.local()
    groups = group_ids(pid)
    names = _subject_names(pid, groups)
    chain = chain_of(kind, obj)
    if any(r["effect"] == "deny" and _mine(r["principal_kind"], r["principal_id"], pid, groups) for r in _rules_on(chain)):
        return False
    held = is_object_owner(pid, kind, obj) or src.owned(chain, names) or any(
        data_access.entry_matches(e, pid, groups, names) and (e.get("privilege") == privilege or e.get("privilege") == "MANAGE"
                                                              or (e.get("privilege") == "ALL PRIVILEGES" and privilege not in ("READ METADATA", "MANAGE")))
        for k, o in chain for e in src.entries(k, o))
    return held and (src.mode != "grants" or _usage_gap(src, chain, kind, "table", pid, groups, names) is None)


def holds_explicitly(pid: str, kind: str, obj: str, needed: str) -> bool:
    """True when `needed` comes from being an administrator, the creator, an access-list entry or an allow rule, not from the object being open because it has no
    access list. For gates that must not open to everyone by default, such as reading other people's agent runs."""
    d = decide_object(pid, kind, obj, needed)
    return d.allowed and bool(d.steps) and d.steps[-1]["step"] != "default"


# ------------------------------------------------------------------------------------------------------------------------------ explain


def _group_path(s: Snapshot, ids: tuple[str, ...]) -> list[str]:
    return [s.group_names.get(g, g) for g in ids]


def explain_permission(pid: str, permission: str, env: str | None = None) -> dict[str, Any]:
    """Why a principal does or does not hold `permission` in a workspace: every grant and deny that applies, how it reaches them, and what caps it."""
    s = snapshot()
    scope = active_slug() if env is None else env
    p = s.principals.get(pid)
    steps: list[dict[str, Any]] = []
    if p is None:
        return {"allowed": False, "permission": permission, "workspace": scope, "reason": "No such principal.", "chain": steps}
    if not p["active"]:
        steps.append({"step": "principal", "effect": "deny", "text": f"{p['username']} is deactivated: an inactive principal holds nothing."})
        return {"allowed": False, "permission": permission, "workspace": scope, "reason": "The principal is inactive.", "chain": steps}
    a = _access(s, pid, scope)
    if a.owner:
        steps.append({"step": "owner", "effect": "grant", "text": "This is the workspace owner (break-glass): the owner always holds every permission and no deny reaches them."})
    holds_from: list[Contribution] = []
    denied_by: list[Contribution] = []
    for c in a.contributions:
        mention = permission in c.permissions
        scope_text = "account scope" if c.assignment.scope_type == "account" else f"workspace {c.assignment.scope_id}"
        route = "assigned directly" if not c.via else "through group " + " > ".join(_group_path(s, c.via))
        entitlement = perms.ENTITLEMENT_OF_ROLE.get(c.role.name) if c.role.kind == perms.ENTITLEMENT_ROLE_KIND else None
        step = {"step": "assignment", "effect": c.assignment.effect, "assignment_id": c.assignment.id, "role": c.role.name, "role_id": c.role.id, "entitlement": entitlement,
                "scope_type": c.assignment.scope_type, "scope_id": c.assignment.scope_id, "via": _group_path(s, c.via), "expires_at": c.assignment.expires_iso,
                "source": c.assignment.source, "contributes": mention}
        if mention:
            step["text"] = (f"{'Entitlement ' + entitlement if entitlement else 'Role ' + c.role.name} at {scope_text}, {route}, " + ("grants" if c.assignment.effect == "allow" else "DENIES") + f" {permission}"
                            + (f" until {c.assignment.expires_iso}" if c.assignment.expires_iso else "") + ".")
            (holds_from if c.assignment.effect == "allow" else denied_by).append(c)
            steps.append(step)
    allowed_before_token = permission in a.permissions
    if denied_by and not a.owner:
        steps.append({"step": "deny", "effect": "deny", "text": "An explicit deny assignment removes this permission. Deny beats every allow."})
    if not holds_from and not a.owner:
        steps.append({"step": "none", "effect": "deny", "text": f"No role assignment that applies in {'workspace ' + scope if scope else 'the account'} grants {permission}."})
    allowed = allowed_before_token
    grant = token_scopes.active()
    if grant is not None and not grant.full and grant.principal_id == pid:
        capped = permission in token_scopes.restrict(pid, {permission})
        steps.append({"step": "token", "effect": "grant" if capped else "cap",
                      "text": "The API token of this request " + ("allows" if capped else "does not allow") + f" {permission} (effective permission = roles intersect token scopes)."})
        allowed = allowed and capped
    reason = ("Granted." if allowed else ("Denied by an explicit deny assignment." if denied_by and not a.owner else
                                          ("The API token of this request does not allow it." if allowed_before_token else "No role grants it.")))
    return {"allowed": allowed, "permission": permission, "workspace": scope, "reason": reason, "chain": steps}


def explain(pid: str, *, permission: str | None = None, kind: str | None = None, obj: str | None = None, needed: str | None = None,
            env: str | None = None) -> dict[str, Any]:
    """Why a principal can or cannot do something. Give `permission` (a workspace or account permission), or `kind`, `obj` and `needed` (an object level), or both:
    then the answer needs both, as enforcement does."""
    s = snapshot()
    scope = active_slug() if env is None else env
    p = s.principals.get(pid)
    out: dict[str, Any] = {"principal": {"id": pid, "username": p["username"] if p else None, "kind": p["kind"] if p else None},
                           "workspace": scope, "permission": permission, "object": None, "needed": needed, "chain": [], "entitlements": [e["name"] for e in entitlements_of(pid, scope)]}
    allowed = True
    reasons: list[str] = []
    with use_environment(scope):
        if permission:
            e = explain_permission(pid, permission, scope)
            out["chain"] += [{**st, "part": "permission"} for st in e["chain"]]
            allowed &= e["allowed"]
            reasons.append(e["reason"])
        if kind and obj and needed:
            d = decide_object(pid, kind, obj, needed)
            out["object"] = {"kind": kind, "id": obj, "chain": [{"kind": k, "id": o} for k, o in chain_of(kind, obj)]}
            out["chain"] += [{**st, "part": "object"} for st in d.steps]
            allowed &= d.allowed
            reasons.append(d.reason)
    out["allowed"] = bool(allowed and (permission or (kind and obj and needed)))
    out["reason"] = " ".join(reasons) if reasons else "Give a permission, or an object and level."
    return out


def effective_access_of_principal(pid: str, env: str | None = None) -> dict[str, Any]:
    """Everything one person holds in a workspace: permissions with where each comes from, roles, groups, and the assignments behind them."""
    s = snapshot()
    scope = active_slug() if env is None else env
    a = _access(s, pid, scope)
    p = s.principals.get(pid)
    sources: dict[str, list[dict[str, Any]]] = {}
    for c in a.contributions:
        if c.assignment.effect != "allow":
            continue
        for perm in c.permissions:
            sources.setdefault(perm, []).append({"role": c.role.name, "scope_type": c.assignment.scope_type, "scope_id": c.assignment.scope_id,
                                                 "via": _group_path(s, c.via), "expires_at": c.assignment.expires_iso})
    denied = sorted({perm for c in a.contributions if c.assignment.effect == "deny" for perm in c.permissions})
    return {"principal": p, "workspace": scope, "active": a.active, "owner": a.owner, "permissions": sorted(a.permissions), "risk": perms.risk_of(a.permissions),
            "sources": {k: sources.get(k, []) for k in sorted(a.permissions)}, "denied": denied,
            "roles": [{"id": i, "name": n} for i, n in a.roles], "entitlements": entitlements_of(pid, scope),
            "groups": [{"id": g, "name": s.group_names.get(g, g), "via": _group_path(s, path)}
                                                                                for g, path in sorted(_closure(s, pid).items(), key=lambda x: s.group_names.get(x[0], ""))],
            "assignments": [{"id": c.assignment.id, "role": c.role.name, "role_id": c.role.id, "entitlement": perms.ENTITLEMENT_OF_ROLE.get(c.role.name) if c.role.kind == perms.ENTITLEMENT_ROLE_KIND else None,
                             "effect": c.assignment.effect, "scope_type": c.assignment.scope_type,
                             "scope_id": c.assignment.scope_id, "via": _group_path(s, c.via), "expires_at": c.assignment.expires_iso, "source": c.assignment.source}
                            for c in a.contributions]}


def who_can(kind: str, obj: str, needed: str, env: str | None = None) -> list[dict[str, Any]]:
    """Active people and service principals who hold `needed` on the object in a workspace, with the first reason for each. Both the object level and the
    workspace permission the level implies are required, as enforcement does (changing needs a write permission)."""
    s = snapshot()
    scope = active_slug() if env is None else env
    out: list[dict[str, Any]] = []
    needs_write = needed in ("CAN_EDIT", "CAN_MANAGE", "CAN_MANAGE_STAGING_VERSIONS")
    with use_environment(scope):
        for pid, p in sorted(s.principals.items(), key=lambda kv: kv[1]["username"]):
            if not p["active"] or p["kind"] not in ("user", "service_principal"):
                continue
            a = _access(s, pid, scope)
            if needs_write and not (a.permissions & (WRITE_PERMISSIONS | {"admin.manage"})):
                continue
            d = decide_object(pid, kind, obj, needed)
            if d.allowed:
                out.append({"id": pid, "username": p["username"], "display_name": p["display_name"], "kind": p["kind"], "reason": d.reason,
                            "evidence": d.steps[0]["text"] if d.steps else d.reason})
    return out
