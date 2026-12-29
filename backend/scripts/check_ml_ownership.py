#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for who owns the ML and AI objects, with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_ml_ownership.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME. No port of the live launcher is touched: the managed MLflow server of the
sandbox listens on its own shifted port (LAKEHOUSE_PORT_OFFSET) and every process the routes would start (model serving, hosted apps, the AI gateway) is replaced by a stub, so
what is checked is the decision, not the process. People: the workspace owner (an administrator), alice (Editor, makes everything), dave (Editor, not the creator), bob (Analyst:
catalog.read and sql.execute, the person who must not reach what alice made), vic (Viewer) and erin (Data Engineer, who holds the workspace permissions the stronger levels of
warehouses, secrets, hosted apps and Document Intelligence also need). For every kind of `permissions.OBJECT_KINDS` that has a creation route the check asserts:

  creators    the person who made the object holds it through every creation path (create, clone, import, copy, template)
  private     with the workspace setting `private` (the default) bob, dave and vic get 403 or 404 on every route of the object, find nothing of it in a list, and leave it unchanged;
              the kinds with a fixed default (Vyx space: CAN_RUN; gateway endpoint: CAN_QUERY; schema, taxonomy, policy: CAN_USE) give exactly that and nothing more
  allowed     alice and the administrator can do all of it; deleting twice answers 404 the second time
  grants      each level of the kind, granted to bob (erin where a stronger workspace permission is needed) in turn, opens exactly its operations and not the next one up; a group
              grant reaches its members, an entry for everybody is refused, and revoking closes at once
  open        in `open` mode the kind's `shared` level is all anyone gets: reading (Vyx space: running; job: seeing it and its runs) and never changing, deleting, deploying or rotating
  migration   objects made before creators were recorded are adopted (twice: the second adopts nothing); the creator comes from the row, the tag or the audit log, and an
              unrecoverable one is `unassigned`: only administrators manage it and nobody, a user named like the placeholder included, holds the creator right through it
  lifecycle   deleting drops the creator and the access list, so a new object of the same name starts clean; renaming a model moves both
  sweep       every GET route of the OpenAPI document, asked as bob with the real ids of alice's objects, never returns a marker or an id (Graph, lineage and Discover included)
  scopes      a token limited to ml.read cannot manage what its holder created
"""
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from unittest import mock

HOME = tempfile.mkdtemp(prefix="lh-mlowner-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"


def _free_offset() -> int:
    """A port offset at which MLflow's and the model servers' ports are free, so a leftover sandbox or the live launcher is never reached. The highest managed base port is 54390 (the
    Managed PostgreSQL REST port), which leaves 11100 for the offset; the live environments use multiples of 1000."""
    import socket
    for offset in range(9013, 10900, 13):
        busy = False
        for base in (5010, 5100, 5199):
            with socket.socket() as s:
                busy = busy or s.connect_ex(("127.0.0.1", base + offset)) == 0
        if not busy:
            return offset
    raise SystemExit("no free port offset for the sandbox's MLflow")


os.environ["LAKEHOUSE_PORT_OFFSET"] = str(_free_offset())  # the managed MLflow of this sandbox listens on 5010 + offset, never on the live launcher's port
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import permissions, rbac, scopes, workspace_visibility  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import limits as rate_limits  # noqa: E402
from app.stores import compute, creators, ml, settings as settings_store, workspace  # noqa: E402

failures: list[str] = []
skips: list[str] = []
client = TestClient(app)
GET, POST, PUT, PATCH, DELETE = "GET", "POST", "PUT", "PATCH", "DELETE"
REFUSED = (401, 403, 404)
OKAY = tuple(range(200, 300))
WRITE_PERMS = ("catalog.write", "sql.execute")


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def skip(name: str, reason: str) -> None:
    print(f"skip  {name}  [{reason}]")
    skips.append(f"{name}: {reason}")


def token(p: dict, **kw) -> dict[str, str]:
    kw = kw or {"all_permissions": True, "allow_admin": True}
    return {"Authorization": f"Bearer {settings_store.create_token(p['id'], creator=p, comment='ml ownership check', lifetime_days=1, **kw)[1]}"}


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    return p, token(p, all_permissions=True, allow_admin=False)


def R(h: dict[str, str], method: str, path: str, **kw):
    return client.request(method, path, headers=h, **kw)


def body_of(r) -> Any:
    try:
        return r.json()
    except ValueError:
        return None


def detail_of(r) -> str:
    return f"{r.request.method} {r.request.url.path} -> {r.status_code} {r.text[:160]}"


# ---------------------------------------------------------------------------------------------------------------------------------------- people

WHO: dict[str, dict[str, Any]] = {}  # name -> {"p": principal, "h": headers}
H: dict[str, dict[str, str]] = {}
U: dict[str, str] = {}  # name -> username
PID: dict[str, str] = {}
OPEN_MODE = False


def mode_set(mode: str) -> None:
    global OPEN_MODE
    r = R(H["owner"], PUT, "/api/rbac/workspace-visibility", json={"mode": mode})
    assert r.status_code == 200, detail_of(r)
    OPEN_MODE = mode == "open"


def has_perm(who: str, perm: str) -> bool:
    return rbac.has_permission(PID[who], perm)


def can_write(who: str) -> bool:
    return any(has_perm(who, p) for p in WRITE_PERMS) or has_perm(who, "admin.manage")


# ---------------------------------------------------------------------------------------------------------------------------------------- the family machinery


@dataclass
class Op:
    """One route of an object. `level` is the weakest level of the kind it needs; `perm` a workspace permission it needs on top (the route's own gate); `write` says the coarse
    gate (catalog.write or sql.execute) applies (default: every method but GET); `ok` the statuses of a call that passed the gate and did what was asked."""
    name: str
    level: str
    call: Callable[[dict[str, str], dict[str, Any]], Any]
    method: str = GET
    perm: str | None = None
    write: bool | None = None
    ok: tuple[int, ...] = OKAY
    passes: Callable[[Any], bool] | None = None  # when the statuses cannot tell a pass from a refusal (a 404 for a missing thing behind the gate): what a passing answer looks like
    denied: Callable[[Any], bool] | None = None  # when a refusal is not a 401, 403 or 404 (a list that leaves the object out): what a refused answer looks like
    destroys: bool = False  # the object is gone (or closed) after it passes
    mine: bool = False  # the person who made the thing it acts on (a run they started) needs no more than the weakest level for it

    @property
    def writes(self) -> bool:
        return self.method != GET if self.write is None else self.write


@dataclass
class Fam:
    kind: str
    make: Callable[[dict[str, str], str], dict[str, Any]]  # (headers, tag) -> {"id": ..., "name": ..., ...}
    ops: list[Op]
    snap: Callable[[dict[str, Any]], Any]  # what must not change, read as alice
    listing: Callable[[dict[str, str]], Any] | None = None  # the list route that must not show a hidden object
    maker: str = "alice"  # who creates it through the route
    grantee: str = "bob"
    extras: list[tuple[str, Callable[[dict[str, str]], tuple[str, str]]]] = field(default_factory=list)  # other creation paths: headers -> (kind, id)
    sweep: Callable[[dict[str, Any]], dict[str, str]] | None = None  # path parameter names -> real values for the sweep
    base_entries: Callable[[dict[str, Any]], list[dict[str, str]]] | None = None  # entries every list of this kind keeps (a secret keeps its creator's)
    delete_forgets: bool = True  # False: the object is only soft deleted (MLflow keeps an experiment restorable)
    refused_ok: tuple[int, ...] = REFUSED
    after_make: Callable[[dict[str, Any]], None] | None = None
    uid: Callable[[dict[str, Any]], str] | None = None  # the id the access list uses when it is not o["id"]
    share_perm: str | None = None  # the workspace permission the share route of the kind needs on top of the level
    recreate: Callable[[dict[str, str], dict[str, Any]], Any] | None = None  # make an object of the same name again (headers, old object) -> response
    again: tuple[int, ...] = (404,)  # what deleting a deleted object answers

    def oid(self, o: dict[str, Any]) -> str:
        return self.uid(o) if self.uid else str(o["id"])


COUNTER = [0]


def nm(kind: str, lower: bool = False, extra: str = "") -> str:
    """A name carrying the marker of the kind: ZZML<kind without hyphens> and a counter (lower case where the kind's names must be)."""
    COUNTER[0] += 1
    m = "ZZML" + kind.replace("-", "") + extra
    return (m.lower() if lower else m) + f"{'_' if lower else ' '}{COUNTER[0]}"


def marker_of(kind: str) -> str:
    return "ZZML" + kind.replace("-", "")


def levels_of(kind: str) -> list[str]:
    return list(permissions.OBJECT_KINDS[kind].levels)


def base_level(kind: str, open_mode: bool | None = None) -> str | None:
    """What a signed-in person with no grant holds on an object nobody shared: the kind's `shared` level, and nothing at all for the kinds that follow the workspace setting
    when it is `private`."""
    spec = permissions.OBJECT_KINDS[kind]
    open_mode = OPEN_MODE if open_mode is None else open_mode
    if spec.follows_setting and not open_mode:
        return None
    return spec.shared


def share_path(kind: str, oid: str) -> str:
    return f"/api/warehouses/{oid}/permissions" if kind == "warehouse" else f"/api/ml-permissions/{kind}/{oid}"


def put_acl(h: dict[str, str], kind: str, oid: str, entries: list[dict[str, str]]):
    return R(h, PUT, share_path(kind, oid), json={"entries": entries})


def entry(who: str, level: str, kind: str = "user") -> dict[str, str]:
    return {"principal_kind": kind, "principal_id": PID[who] if kind == "user" else who, "level": level}


def acl_of(kind: str, oid: str) -> list[tuple[str, str, str]]:
    if kind == "warehouse":
        try:
            rows = compute.list_acl(oid)
        except settings_store.NotFound:
            rows = []
    else:
        rows = ml.list_acl(kind, oid)
    return sorted((r["principal_kind"], r["principal_id"], r["level"]) for r in rows)


def expect_pass(who: str, held: str | None, op: Op, kind: str) -> bool:
    """Whether `who`, holding `held` on the object (None: nothing), gets `op` through."""
    if held is None:
        return False
    lv = levels_of(kind)
    if op.level not in lv or lv.index(held) < lv.index(op.level):
        return False
    if op.perm and not has_perm(who, op.perm):
        return False
    return not (op.writes and not can_write(who))


OTHERS = ("bob", "dave", "vic", "erin")  # everyone who is not the creator and not an administrator


def others(fam: "Fam") -> tuple[str, ...]:
    """Everyone who is neither the maker of the kind's objects nor an administrator (gina stands in for erin where erin makes them)."""
    return tuple("gina" if n == "erin" else n for n in OTHERS) if fam.maker == "erin" else OTHERS


def good(op: Op, r) -> bool:
    """The answer of a call that passed the gate."""
    return op.passes(r) if op.passes else r.status_code in op.ok


def refusal(fam: Fam, op: Op, r) -> bool:
    """The answer of a call that was refused: 401, 403 or 404, and not what a passing call looks like."""
    if op.denied is not None:
        return op.denied(r)
    return r.status_code in fam.refused_ok and not (op.passes is not None and op.passes(r))


def ops_of(fam: Fam) -> list[Op]:
    """The family's routes plus the share route every kind has (PUT of the access list, which needs the strongest level). Routes that destroy the object come last."""
    top = levels_of(fam.kind)[-1]
    base = lambda o: fam.base_entries(o) if fam.base_entries else []  # noqa: E731
    share = Op("share", top, lambda h, o: put_acl(h, fam.kind, fam.oid(o), [*base(o), entry(fam.grantee, top)]), PUT, perm=fam.share_perm)
    return [*(op for op in fam.ops if not op.destroys), share, *(op for op in fam.ops if op.destroys)]


def state_of(fam: Fam, o: dict[str, Any]) -> Any:
    return [fam.snap(o), acl_of(fam.kind, fam.oid(o)), rbac.owner_of(fam.kind, fam.oid(o))]


def run_ops(fam: Fam, who: str, o: dict[str, Any], held: str | None, label: str, *, ops: list[Op] | None = None, destroy: bool = False) -> bool:
    """Every op as `who` against `o`: the ones `held` reaches must pass, the others be refused. An op that would pass and destroys the object is not sent unless `destroy`."""
    wrong: list[str] = []
    for op in ops if ops is not None else ops_of(fam):
        want = expect_pass(who, held, op, fam.kind)
        if want and op.destroys and not destroy:
            continue
        r = op.call(H[who], o)
        if not (good(op, r) if want else refusal(fam, op, r)):
            wrong.append(f"{op.name} should {'pass' if want else 'be refused'}: {detail_of(r)}")
    check(f"{fam.kind}: {label}", not wrong, "; ".join(wrong[:4]))
    return not wrong


def listed(fam: Fam, who: str, marker: str) -> bool:
    return fam.listing is not None and marker.lower() in fam.listing(H[who]).text.lower()


def make_checked(fam: Fam, who: str | None = None, tag: str = "main") -> dict[str, Any]:
    o = fam.make(H[who or fam.maker], tag)
    if fam.after_make:
        fam.after_make(o)
    return o


# ---------------------------------------------------------------------------------------------------------------------------------------- scenarios of one kind


def scenario_creators(fam: Fam, o: dict[str, Any]) -> None:
    kind, oid = fam.kind, fam.oid(o)
    if kind == "secret":
        check(f"{kind}: the creator is recorded (the access entry made at creation names the maker)", ("user", PID[fam.maker], "CAN_MANAGE") in acl_of(kind, oid), str(acl_of(kind, oid)))
    else:
        got = rbac.owner_of(kind, oid)
        check(f"{kind}: the creator is recorded through the creation route ({fam.maker})", got == U[fam.maker], repr(got))
        check(f"{kind}: the creator holds CAN_MANAGE, nobody else does by default",
              rbac.can_object(PID[fam.maker], kind, oid, "CAN_MANAGE") and not any(rbac.can_object(PID[n], kind, oid, "CAN_MANAGE") for n in others(fam)))
    for label, make in fam.extras:
        try:
            k2, i2 = make(H[fam.maker])
        except AssertionError as e:
            check(f"{kind}: creation path {label} records the maker", False, str(e)[:200])
            continue
        if k2 == "secret":
            check(f"{kind}: creation path {label} records the maker", ("user", PID[fam.maker], "CAN_MANAGE") in acl_of(k2, i2), str(acl_of(k2, i2)))
        else:
            got = rbac.owner_of(k2, i2)
            check(f"{kind}: creation path {label} records the maker", got == U[fam.maker], f"{k2}/{i2} owner {got!r}")


def scenario_private(fam: Fam, o: dict[str, Any], marker: str) -> None:
    """Private mode, no grants: everyone but the creator holds the kind's fixed default (nothing for most), never a level more; nothing changes; lists hide the object."""
    kind = fam.kind
    before = state_of(fam, o)
    held = base_level(kind, False)
    for who in others(fam):
        run_ops(fam, who, o, held, f"private mode, {who} holds {held or 'nothing'}: the operations that level reaches pass, every other is refused")
    check(f"{kind}: nothing of it changed while everyone else tried every route", state_of(fam, o) == before, f"{before} != {state_of(fam, o)}")
    if fam.listing is not None:
        if held is None:
            check(f"{kind}: nobody else finds it in the list, its maker does", all(not listed(fam, w, marker) for w in others(fam)) and listed(fam, fam.maker, marker))
        else:
            check(f"{kind}: the fixed default {held} lists it for every signed-in person", all(listed(fam, w, marker) for w in (*others(fam), fam.maker)))


def scenario_ladder(fam: Fam, o: dict[str, Any]) -> None:
    """Grant the grantee each level in turn: exactly that level's operations pass and the next level up is refused; a group, an entry for everybody and a revoke."""
    kind, g = fam.kind, fam.grantee
    oid = fam.oid(o)
    levels = levels_of(kind)
    base = fam.base_entries(o) if fam.base_entries else []
    for i, lv in enumerate(levels):
        r = put_acl(H[fam.maker], kind, oid, [*base, entry(g, lv)])
        check(f"{kind}: the maker grants {g} {lv}", r.status_code == 200, detail_of(r))
        run_ops(fam, g, o, lv, f"{g} granted {lv}: exactly its operations pass" + (f", {levels[i + 1]} and up are refused" if i + 1 < len(levels) else " (everything but deleting)"))
        if i == 0:
            first = ops_of(fam)[0]
            check(f"{kind}: a list that names {g} closes the object to dave (the default is gone once there is a list)", refusal(fam, first, first.call(H["dave"], o)))
    r = put_acl(H[fam.maker], kind, oid, [*base, {"principal_kind": "all", "principal_id": "account users", "level": levels[0]}])
    check(f"{kind}: an entry for every signed-in person is refused", r.status_code in (400, 404, 422) and ("all", "account users", levels[0]) not in acl_of(kind, oid), detail_of(r))
    mid = levels[1] if len(levels) > 1 else levels[0]
    r = put_acl(H[fam.maker], kind, oid, [*base, entry(WHO["team"]["p"]["id"], mid, "group")])
    check(f"{kind}: a group grant is stored", r.status_code == 200, detail_of(r))
    run_ops(fam, "dave", o, mid, f"a grant of {mid} to a group reaches its member dave, exactly at that level")
    run_ops(fam, "bob", o, None, "bob, outside the group, holds nothing", ops=ops_of(fam)[:3])
    r = put_acl(H[fam.maker], kind, oid, base)
    held = None if base else base_level(kind)
    check(f"{kind}: revoking closes at once", r.status_code == 200 and all((good(op, x) if expect_pass(g, held, op, kind) else refusal(fam, op, x)) for op in ops_of(fam)[:3] for x in [op.call(H[g], o)]), detail_of(r))
    r1 = put_acl(H[fam.maker], kind, oid, [*base, entry(g, levels[0])])
    once = acl_of(kind, oid)
    r2 = put_acl(H[fam.maker], kind, oid, [*base, entry(g, levels[0])])
    check(f"{kind}: putting the same access list twice changes nothing", r1.status_code == r2.status_code == 200 and acl_of(kind, oid) == once, detail_of(r2))
    put_acl(H[fam.maker], kind, oid, base)


def scenario_open(fam: Fam, o: dict[str, Any]) -> None:
    kind = fam.kind
    held = base_level(kind, True)
    before = state_of(fam, o)
    for who in others(fam):
        run_ops(fam, who, o, held, f"open mode, {who} holds {held or 'nothing'} (the kind's shared level) and never a level more")
    check(f"{kind}: open mode changed nothing of the object", state_of(fam, o) == before, f"{before} != {state_of(fam, o)}")


def scenario_grantee_manages(fam: Fam) -> None:
    """CAN_MANAGE through a grant does everything, deleting included (on an object of its own)."""
    o = make_checked(fam, tag="grant")
    base = fam.base_entries(o) if fam.base_entries else []
    top = levels_of(fam.kind)[-1]
    put_acl(H[fam.maker], fam.kind, fam.oid(o), [*base, entry(fam.grantee, top)])
    ok = run_ops(fam, fam.grantee, o, top, f"{fam.grantee} granted {top} does it all, deleting included", destroy=True)
    if fam.delete_forgets:
        deletes = next((op for op in ops_of(fam) if op.name == "delete"), None)
        if deletes is not None and expect_pass(fam.grantee, top, deletes, fam.kind):
            check(f"{fam.kind}: once its manager deleted it nothing of it is left", ok and rbac.owner_of(fam.kind, fam.oid(o)) is None and acl_of(fam.kind, fam.oid(o)) == [])


def scenario_allowed(fam: Fam, o: dict[str, Any], who: str, label: str, before_destroy: Callable[[], None] | None = None) -> None:
    wrong = []
    for op in ops_of(fam):
        if op.destroys and before_destroy is not None:
            before_destroy()
            before_destroy = None
        r = op.call(H[who], o)
        if not good(op, r):
            wrong.append(f"{op.name}: {detail_of(r)}")
    check(f"{fam.kind}: {label} can do all of it, deleting last", not wrong, "; ".join(wrong[:4]))


def scenario_lifecycle(fam: Fam, o: dict[str, Any]) -> None:
    """Delete drops the creator and the access list; deleting again is a 404; a new object of the same name belongs to its new creator and inherits nothing."""
    kind, oid = fam.kind, fam.oid(o)
    gone = [op for op in ops_of(fam) if op.destroys and op.name == "delete"]
    if not gone:
        return
    again = gone[0].call(H[fam.maker], o)
    check(f"{kind}: deleting twice answers {'/'.join(map(str, fam.again))} the second time", again.status_code in fam.again, detail_of(again))
    if fam.delete_forgets:
        check(f"{kind}: deleting dropped the creator record and the access list", rbac.owner_of(kind, oid) is None and acl_of(kind, oid) == [], f"{rbac.owner_of(kind, oid)} {acl_of(kind, oid)}")
    else:
        check(f"{kind}: a deleted object that can be restored keeps its creator and its access list", rbac.owner_of(kind, oid) == U[fam.maker] and bool(acl_of(kind, oid)), f"{rbac.owner_of(kind, oid)} {acl_of(kind, oid)}")
    if fam.recreate is not None:
        who = fam.grantee
        r = fam.recreate(H[who], o)
        check(f"{kind}: the same name made again by {who} works", r.status_code in OKAY, detail_of(r))
        if r.status_code in OKAY:
            owner = rbac.owner_of(kind, oid) if kind != "secret" else U[who]
            base = [("user", PID[who], "CAN_MANAGE")] if kind == "secret" else []
            check(f"{kind}: the new object belongs to {who}, not to alice, and has none of alice's grants",
                  owner == U[who] and acl_of(kind, oid) == base and not rbac.can_object(PID[fam.maker], kind, oid, "CAN_MANAGE") and not rbac.can_object(PID["dave"], kind, oid, levels_of(kind)[0]),
                  f"owner {owner} acl {acl_of(kind, oid)}")


def scenario_scope(fam: Fam, o: dict[str, Any]) -> None:
    """A token limited to the weakest scope of the kind cannot manage what its holder created through the creator right."""
    caps = scopes.ACL_CEILING.get(fam.kind, {})
    if not caps:
        skip(f"{fam.kind}: scoped token", "the kind has no scope family in scopes.ACL_CEILING")
        return
    low = min(caps, key=lambda s: levels_of(fam.kind).index(caps[s]))
    th = token(WHO[fam.maker]["p"], scopes=[low])
    oid, top = fam.oid(o), levels_of(fam.kind)[-1]
    tops = [op for op in ops_of(fam) if op.level == top and not op.destroys and not op.mine]
    check(f"{fam.kind}: {fam.maker} with a token limited to {low} (ceiling {caps[low]}) cannot use the creator right for {top}",
          rbac.can_object(PID[fam.maker], fam.kind, oid, top) and all(op.call(th, o).status_code in fam.refused_ok for op in tops), "a manage operation passed with the narrow token")


# ---------------------------------------------------------------------------------------------------------------------------------------- one kind, in order

SWEEP_OBJECTS: dict[str, tuple[Fam, dict[str, Any]]] = {}


def run_family(fam: Fam) -> None:
    kind = fam.kind
    marker = marker_of(kind)
    print(f"\n-- {kind}")
    o = make_checked(fam)
    scenario_creators(fam, o)
    scenario_private(fam, o, marker)
    scenario_ladder(fam, o)
    mode_set("open")
    try:
        scenario_open(fam, o)
    finally:
        mode_set("private")
    scenario_scope(fam, o)
    scenario_grantee_manages(fam)
    admin_o = make_checked(fam, tag="admin")
    scenario_allowed(fam, admin_o, "owner", "the administrator")
    SWEEP_OBJECTS[kind] = (fam, make_checked(fam, tag="sweep"))
    base = fam.base_entries(o) if fam.base_entries else []
    scenario_allowed(fam, o, fam.maker, f"{fam.maker}, the creator", before_destroy=lambda: put_acl(H[fam.maker], kind, fam.oid(o), [*base, entry("dave", levels_of(kind)[0])]))
    scenario_lifecycle(fam, o)


# ================================================================================================================================================ the kinds
# Each family says how its kind is made through the real route and what the routes of one object need. Bodies are the real request shapes of the routers.

ST: dict[str, Any] = {}  # shared fixtures: the logged model every version is registered from, the sandbox's helper objects
FAMILIES: list[Fam] = []


def jbody(r) -> Any:
    assert r.status_code in OKAY, detail_of(r)
    return r.json()


def mlflow_client():
    from app.ml import tracking
    return tracking.client()


def new_trace(experiment_id: str) -> str:
    """A trace in the experiment, written the way the platform's own tracing does (app/agents/tracing.py)."""
    import mlflow
    from app.agents import tracing
    tracing._configure()
    c = mlflow_client()
    root = c.start_trace("ml ownership check", experiment_id=experiment_id, inputs={"q": "x"}, tags={"user": "check"})
    c.end_trace(root.trace_id, outputs={"a": "y"})
    mlflow.flush_trace_async_logging()
    for _ in range(40):
        if c.search_traces(locations=[experiment_id], max_results=5, include_spans=False):
            break
        time.sleep(0.25)
    return root.trace_id


def register_version(model: str) -> str:
    """A version of `model` from the shared logged model (made directly: the route needs the caller to read the run's experiment)."""
    mv = mlflow_client().create_model_version(model, source=f"models:/{ST['model_id']}", run_id=ST["run_id"], model_id=ST["model_id"])
    return str(mv.version)


# ---------------------------------------------------------------------------------------------------------------------------------- experiment

def experiment_family() -> Fam:
    def make(h, tag):
        name = nm("experiment")
        eid = jbody(R(h, POST, "/api/experiments", json={"name": name, "description": "ownership check"}))["experiment_id"]
        c = mlflow_client()
        runs = [c.create_run(eid, run_name=f"{name} run {i}").info.run_id for i in range(2)]
        for rid in runs:
            c.log_metric(rid, "loss", 1.0)
        return {"id": eid, "name": name, "runs": runs, "trace": new_trace(eid), "trace_del": new_trace(eid)}

    def snap(o):
        a = R(H["owner"], GET, f"/api/experiments/{o['id']}").json()
        r0 = R(H["owner"], GET, f"/api/experiments/runs/{o['runs'][0]}").json()
        r1 = R(H["owner"], GET, f"/api/experiments/runs/{o['runs'][1]}").json()
        n = len(R(H["owner"], GET, f"/api/experiments/{o['id']}/traces").json().get("items", []))
        return [a.get("name"), a.get("description"), a.get("lifecycle_stage"), a.get("tags"), r0.get("note"), r0.get("name"), r0.get("tags"), r1.get("lifecycle_stage"), n]

    e = lambda o: f"/api/experiments/{o['id']}"  # noqa: E731
    run = lambda o, i=0: f"/api/experiments/runs/{o['runs'][i]}"  # noqa: E731
    ops = [
        Op("get", "CAN_READ", lambda h, o: R(h, GET, e(o))),
        Op("runs", "CAN_READ", lambda h, o: R(h, GET, e(o) + "/runs")),
        Op("run", "CAN_READ", lambda h, o: R(h, GET, run(o))),
        Op("run metrics", "CAN_READ", lambda h, o: R(h, GET, run(o) + "/metrics")),
        Op("run artifacts", "CAN_READ", lambda h, o: R(h, GET, run(o) + "/artifacts")),
        Op("compare runs", "CAN_READ", lambda h, o: R(h, GET, "/api/experiments/runs/compare", params={"ids": ",".join(o["runs"])})),
        Op("metric history", "CAN_READ", lambda h, o: R(h, GET, e(o) + "/metric-history", params={"run_ids": o["runs"][0], "keys": "loss"})),
        Op("models", "CAN_READ", lambda h, o: R(h, GET, e(o) + "/models")),
        Op("traces", "CAN_READ", lambda h, o: R(h, GET, e(o) + "/traces")),
        Op("trace", "CAN_READ", lambda h, o: R(h, GET, f"/api/experiments/traces/{o['trace']}")),
        Op("evaluation tables", "CAN_READ", lambda h, o: R(h, GET, e(o) + "/evaluation")),
        Op("describe", "CAN_EDIT", lambda h, o: R(h, PATCH, e(o), json={"description": "changed"}), PATCH),
        Op("describe run", "CAN_EDIT", lambda h, o: R(h, PATCH, run(o), json={"note": "changed"}), PATCH),
        Op("tag run", "CAN_EDIT", lambda h, o: R(h, PUT, run(o) + "/tags", json={"key": "k", "value": "v"}), PUT),
        Op("untag run", "CAN_EDIT", lambda h, o: R(h, DELETE, run(o) + "/tags/k"), DELETE),
        Op("delete runs", "CAN_EDIT", lambda h, o: R(h, POST, "/api/experiments/runs/delete", json={"run_ids": [o["runs"][1]]}), POST),
        Op("restore runs", "CAN_EDIT", lambda h, o: R(h, POST, "/api/experiments/runs/restore", json={"run_ids": [o["runs"][1]]}), POST),
        Op("delete run", "CAN_EDIT", lambda h, o: R(h, DELETE, run(o, 1)), DELETE),
        Op("restore run", "CAN_EDIT", lambda h, o: R(h, POST, run(o, 1) + "/restore"), POST),
        Op("delete traces", "CAN_EDIT", lambda h, o: R(h, POST, e(o) + "/traces/delete", json={"trace_ids": [o["trace_del"]]}), POST),
        Op("delete", "CAN_MANAGE", lambda h, o: R(h, DELETE, e(o)), DELETE, destroys=True),
        Op("restore", "CAN_MANAGE", lambda h, o: R(h, POST, e(o) + "/restore"), POST, destroys=True),
    ]
    return Fam("experiment", make, ops, snap, listing=lambda h: R(h, GET, "/api/experiments"), delete_forgets=False, again=(204, 404),
               sweep=lambda o: {"experiment_id": o["id"], "run_id": o["runs"][0], "trace_id": o["trace"]})


# ---------------------------------------------------------------------------------------------------------------------------------- registered model

def model_family() -> Fam:
    def make(h, tag):
        name = nm("registered-model", lower=True)
        jbody(R(h, POST, "/api/models", json={"name": name, "description": "ownership check"}))
        register_version(name)
        register_version(name)
        return {"id": name, "name": name}

    def snap(o):
        a = R(H["owner"], GET, f"/api/models/{o['id']}").json()
        return [a.get("description"), a.get("tags"), a.get("certification"), sorted(v["version"] for v in a.get("versions", [])), a.get("aliases"),
                [(v["version"], v.get("description"), v.get("stage"), v.get("aliases")) for v in a.get("versions", [])]]

    m = lambda o: f"/api/models/{o['id']}"  # noqa: E731
    ops = [
        Op("get", "CAN_READ", lambda h, o: R(h, GET, m(o))),
        Op("version", "CAN_READ", lambda h, o: R(h, GET, m(o) + "/versions/1")),
        Op("lineage", "CAN_READ", lambda h, o: R(h, GET, m(o) + "/lineage")),
        Op("tag", "CAN_EDIT", lambda h, o: R(h, PUT, m(o) + "/tags", json={"key": "k", "value": "v"}), PUT),
        Op("untag", "CAN_EDIT", lambda h, o: R(h, DELETE, m(o) + "/tags/k"), DELETE),
        Op("describe", "CAN_EDIT", lambda h, o: R(h, PATCH, m(o), json={"description": "changed"}), PATCH),
        Op("describe version", "CAN_EDIT", lambda h, o: R(h, PATCH, m(o) + "/versions/1", json={"description": "changed"}), PATCH),
        Op("tag version", "CAN_EDIT", lambda h, o: R(h, PUT, m(o) + "/versions/1/tags", json={"key": "k", "value": "v"}), PUT),
        Op("untag version", "CAN_EDIT", lambda h, o: R(h, DELETE, m(o) + "/versions/1/tags/k"), DELETE),
        Op("set alias", "CAN_EDIT", lambda h, o: R(h, PUT, m(o) + "/aliases/champion", json={"version": "1"}), PUT),
        Op("delete alias", "CAN_EDIT", lambda h, o: R(h, DELETE, m(o) + "/aliases/champion"), DELETE),
        Op("stage", "CAN_MANAGE_STAGING_VERSIONS", lambda h, o: R(h, POST, m(o) + "/versions/1/stage", json={"stage": "Staging"}), POST),
        Op("certify", "CAN_MANAGE", lambda h, o: R(h, PUT, m(o) + "/certification", json={"status": "certified"}), PUT),
        Op("hand over", "CAN_MANAGE", lambda h, o: R(h, PUT, m(o) + "/owner", json={"principal_id": PID["alice"]}), PUT),
        Op("delete version", "CAN_MANAGE", lambda h, o: R(h, DELETE, m(o) + "/versions/2"), DELETE, destroys=True),
        Op("delete", "CAN_MANAGE", lambda h, o: R(h, DELETE, m(o)), DELETE, destroys=True),
    ]

    def new_version_creates_model(h):
        name = nm("registered-model", lower=True, extra="via")
        jbody(R(h, POST, f"/api/models/{name}/versions", json={"run_id": ST["run_id"]}))
        return "registered-model", name

    return Fam("registered-model", make, ops, snap, listing=lambda h: R(h, GET, "/api/models"), extras=[("register a version of a run, creating the model", new_version_creates_model)],
               recreate=lambda h, o: R(h, POST, "/api/models", json={"name": o["name"]}),
               sweep=lambda o: {"name": o["id"], "version": "1"})


# ---------------------------------------------------------------------------------------------------------------------------------- serving endpoint

def serving_family() -> Fam:
    def make(h, tag, model=None):
        who = "bob" if h is H["bob"] else "alice"
        mname = model or nm("registered-model", lower=True, extra="served")
        if model is None:
            jbody(R(h, POST, "/api/models", json={"name": mname}))
            register_version(mname)
        name = nm("serving-endpoint", lower=True)
        jbody(R(h, POST, "/api/serving", json={"name": name, "model_name": mname, "ref_type": "version", "ref": "1", "start": False}))
        return {"id": name, "name": name, "model": mname}

    def snap(o):
        a = R(H["owner"], GET, f"/api/serving/{o['id']}").json()
        return [a.get("description"), a.get("tags"), a.get("desired_state"), a.get("workers"), a.get("model_name"), a.get("ref")]

    s = lambda o: f"/api/serving/{o['id']}"  # noqa: E731
    ops = [
        Op("get", "CAN_VIEW", lambda h, o: R(h, GET, s(o))),
        Op("requests", "CAN_VIEW", lambda h, o: R(h, GET, s(o) + "/requests")),
        Op("metrics", "CAN_VIEW", lambda h, o: R(h, GET, s(o) + "/metrics")),
        Op("example", "CAN_VIEW", lambda h, o: R(h, GET, s(o) + "/example")),
        Op("query", "CAN_QUERY", lambda h, o: R(h, POST, s(o) + "/invocations", json={"inputs": [[1]]}), POST, write=False, ok=(409,)),  # a read-only role may hold CAN_QUERY (rbac/object_posts.py)
        Op("log", "CAN_MANAGE", lambda h, o: R(h, GET, s(o) + "/logs")),
        Op("describe", "CAN_MANAGE", lambda h, o: R(h, PATCH, s(o), json={"description": "changed"}), PATCH, perm="code.execute"),  # editing and starting run the model's code: code.execute on top of the level
        Op("start", "CAN_MANAGE", lambda h, o: R(h, POST, s(o) + "/start"), POST, perm="code.execute"),
        Op("stop", "CAN_MANAGE", lambda h, o: R(h, POST, s(o) + "/stop"), POST),
        Op("delete", "CAN_MANAGE", lambda h, o: R(h, DELETE, s(o)), DELETE, destroys=True),
    ]

    return Fam("serving-endpoint", make, ops, snap, listing=lambda h: R(h, GET, "/api/serving"), sweep=lambda o: {"name": o["id"]})  # no "made again by the grantee": creating an endpoint needs code.execute, which the Analyst bob lacks (block_serving of check_pentest_regressions.py covers creation)


# ================================================================================================================================================ setup and run

def setup_people() -> None:
    owner = settings_store.owner()
    settings_store.update_token_policy({"allow_admin_scopes": True})
    WHO["owner"] = {"p": owner, "h": token(owner)}
    for name, role in (("alice", "Editor"), ("dave", "Editor"), ("bob", "Analyst"), ("vic", "Viewer"), ("erin", "Data Engineer"), ("gina", "Data Engineer"), ("sam", "Analyst"),
                       ("audrey", "Auditor")):
        p, h = person(f"{name}@example.com", role)
        WHO[name] = {"p": p, "h": h}
    for name, w in WHO.items():
        H[name], U[name], PID[name] = w["h"], w["p"]["username"], w["p"]["id"]
    WHO["team"] = {"p": settings_store.create_group("team", "", [PID["dave"]], []), "h": {}}


def setup_mlflow() -> bool:
    """Start the managed MLflow of the sandbox and log one tiny model every version is registered from. False (with a printed skip) when it cannot start."""
    from app.ml import tracking
    try:
        tracking.ensure_server()
    except Exception as e:  # noqa: BLE001 - the reason is printed
        for _ in range(20):
            time.sleep(3)
            try:
                tracking.ensure_server()
                break
            except Exception as e2:  # noqa: BLE001
                e = e2
        else:
            skip("registered-model, experiment, serving-endpoint (route paths)", f"the sandbox's MLflow server did not start on port {tracking.MLFLOW_PORT}: {e}")
            return False
    import mlflow
    import mlflow.pyfunc
    mlflow.set_tracking_uri(tracking.MLFLOW_URI)
    mlflow.set_registry_uri(tracking.MLFLOW_URI)

    class Echo(mlflow.pyfunc.PythonModel):
        def predict(self, context, model_input: list[list[int]], params=None) -> list[list[int]]:
            return model_input

    eid = jbody(R(H["alice"], POST, "/api/experiments", json={"name": nm("experiment", extra="base")}))["experiment_id"]
    with mlflow.start_run(experiment_id=eid) as run:
        info = mlflow.pyfunc.log_model(name="model", python_model=Echo())
    ST.update(run_id=run.info.run_id, model_id=info.model_id, experiment=eid)
    return True


def fixtures() -> None:
    """Data the kinds need: a table every Vyx space and AI Search index is built over, and one gateway endpoint (made by the administrator) the evaluation runs target."""
    from app.auth import data_access
    data_access.set_mode("open")  # a table nobody restricted is readable by every member who holds catalog.read: the table below needs no grants to build a space or an index over
    for statement in ("create schema if not exists mlowner", "create or replace table mlowner.src as select 1 as id, 'hello world' as txt",
                      "create or replace table mlowner.fv_src as select 1::bigint as id, 0.5::double as score, now()::timestamp as event_ts"):
        r = R(H["owner"], POST, "/api/sql/execute", json={"statement": statement})
        assert r.status_code == 200, detail_of(r)
    prov = jbody(R(H["owner"], POST, "/api/gateway/providers", json={"kind": "ollama", "name": "fixture provider"}))
    ST["gw_provider"] = prov["id"]
    m = jbody(R(H["owner"], POST, "/api/gateway/models", json={"provider_id": prov["id"], "upstream": "llama3", "alias": "fixture-chat", "kind": "chat"}))
    ST["gw_alias"] = m["alias"]


def stubs() -> list[Any]:
    """Replace what the routes would start (a model server, hosted apps, the gateway proxy, an MCP connection, an embedding model) by a stub: these checks decide access, they
    do not run processes or call the network."""
    from app.ai.gateway import GatewayError, gateway
    from app.apps.manager import manager as apps_manager
    from app.mcp.client import McpError, manager as mcp_manager
    from app.routers import serving
    from app.vector import embedding

    async def no_server(*a, **k):
        raise McpError("the MCP server is not reachable in this sandbox")

    async def embed(spec, texts):
        return [[float(len(t) % 7), 1.0, 0.5, 0.25] for t in texts]

    live = lambda app_id, *a, **k: apps_manager.require(app_id)  # noqa: E731
    patches = [
        mock.patch.object(serving, "_launch", lambda name, wait=False: None),
        mock.patch.object(gateway, "apply_config", lambda *a, **k: None),
        mock.patch.object(gateway, "start", lambda *a, **k: None),
        mock.patch.object(gateway, "stop", lambda *a, **k: None),
        mock.patch.object(gateway, "restart", lambda *a, **k: None),
        mock.patch.object(gateway, "ensure_running", lambda *a, **k: (_ for _ in ()).throw(GatewayError("no AI gateway in this sandbox"))),
        mock.patch.object(apps_manager, "start", live),
        mock.patch.object(apps_manager, "stop", live),
        mock.patch.object(apps_manager, "restart", live),
        mock.patch.object(apps_manager, "deploy", live),
        mock.patch.object(mcp_manager, "list_tools", no_server),
        mock.patch.object(mcp_manager, "call_tool", no_server),
        mock.patch.object(embedding, "resolve", lambda choice: {"source": "fixture", "model": "fixture"}),
        mock.patch.object(embedding, "embed", embed),
        mock.patch("app.ml.jobs.start", lambda *a, **k: type("StubJob", (), {"as_dict": lambda self: {"id": "stub", "status": "queued"}})()),
    ]
    for p in patches:
        p.start()
    return patches


BUILDERS = {"experiment": lambda: experiment_family(), "registered-model": lambda: model_family(), "serving-endpoint": lambda: serving_family(), "job": lambda: job_family(),
            "warehouse": lambda: warehouse_family(), "vyx-space": lambda: vyx_family(), "agent": lambda: agent_family(), "app": lambda: app_family(), "mcp-server": lambda: mcp_family(),
            "skill": lambda: skill_family(), "vector-index": lambda: vector_family(), "eval-set": lambda: eval_family(), "ingestion-pipeline": lambda: ingestion_family(), "secret": lambda: secret_family(),
            "gateway-endpoint": lambda: gateway_family(), "feature-view": lambda: feature_family(), "docintel-project": lambda: docintel_project_family(),
            "docintel-schema": lambda: docintel_config_family("schema"), "docintel-taxonomy": lambda: docintel_config_family("taxonomy"),
            "docintel-policy": lambda: docintel_config_family("policy"), "docintel-queue": lambda: docintel_queue_family()}
MLFLOW_KINDS = ("experiment", "registered-model", "serving-endpoint")


def main() -> int:
    only = set(sys.argv[1:])  # `check_ml_ownership.py job agent` runs just those kinds while developing
    setup_people()
    rate_limits.save({"enabled": False})
    patches = stubs()
    try:
        have_mlflow = setup_mlflow() if not only or only & set(MLFLOW_KINDS) else False
        mode_set("private")
        check("setup: the workspace is private by default", workspace_visibility.mode() == "private")
        fixtures()
        for kind, builder in BUILDERS.items():
            if only and kind not in only:
                continue
            if kind in MLFLOW_KINDS and not have_mlflow:
                continue
            FAMILIES.append(builder())
        for fam in FAMILIES:
            run_family(fam)
        if any(f.kind == INGEST_KIND for f in FAMILIES):
            scenario_ingestion()
        scenario_shared_levels()
        if not only:
            scenario_renames()
            scenario_specials()
            scenario_sweep()
            scenario_kindless()
            scenario_onboarding()
            scenario_migration()
            scenario_idempotency()
        if not only or "query-gate" in only:  # `check_ml_ownership.py serving-endpoint query-gate` while developing
            scenario_query_gate()
    finally:
        for p in patches:
            p.stop()
        from app.ml import procs
        procs.stop_all()
        if "ingest_src" in ST:
            shutil.rmtree(ST["ingest_src"], ignore_errors=True)
    return 1 if failures else 0



# ---------------------------------------------------------------------------------------------------------------------------------- job

def job_family() -> Fam:
    task = {"task_key": "t1", "type": "sql", "config": {"statement": "select 1"}}

    def make(h, tag):
        name = nm("job")
        j = jbody(R(h, POST, "/api/jobs", json={"name": name, "tasks": [task]}))
        run = jbody(R(h, POST, f"/api/jobs/{j['id']}/run", json={}))["id"]
        for _ in range(60):
            if R(H["owner"], GET, f"/api/jobs/runs/{run}").json().get("status") not in ("pending", "queued", "running"):
                break
            time.sleep(0.25)
        return {"id": str(j["id"]), "name": name, "run": str(run)}

    def snap(o):
        a = R(H["owner"], GET, f"/api/jobs/{o['id']}").json()
        return [a.get("name"), a.get("description"), a.get("tasks"), a.get("tags"), a.get("schedule")]

    j = lambda o: f"/api/jobs/{o['id']}"  # noqa: E731
    ops = [
        Op("get", "CAN_VIEW", lambda h, o: R(h, GET, j(o))),
        Op("runs", "CAN_VIEW", lambda h, o: R(h, GET, "/api/jobs/runs", params={"job_id": o["id"]}), passes=lambda r: r.status_code == 200 and bool(r.json()),
           denied=lambda r: r.status_code in REFUSED or (r.status_code == 200 and r.json() == [])),
        Op("run", "CAN_VIEW", lambda h, o: R(h, GET, f"/api/jobs/runs/{o['run']}")),
        Op("favorite", "CAN_VIEW", lambda h, o: R(h, POST, j(o) + "/favorite", json={"favorite": True}), POST),
        Op("start a run", "CAN_MANAGE_RUN", lambda h, o: R(h, POST, j(o) + "/run", json={}), POST, ok=(200, 409)),
        Op("run log", "CAN_MANAGE_RUN", lambda h, o: R(h, GET, f"/api/jobs/runs/{o['run']}/tasks/t1/log")),
        Op("update", "CAN_MANAGE", lambda h, o: R(h, PUT, j(o), json={"name": o["name"], "description": "changed", "tasks": [task]}), PUT),
        Op("test notification", "CAN_MANAGE", lambda h, o: R(h, POST, j(o) + "/notifications/test", json={"destination_id": "none"}), POST,
           passes=lambda r: r.status_code == 404 and "destination" in r.text),
        Op("cancel run", "CAN_MANAGE_RUN", lambda h, o: R(h, POST, f"/api/jobs/runs/{o['run']}/cancel"), POST, ok=(409,)),
        Op("retry run", "CAN_MANAGE_RUN", lambda h, o: R(h, POST, f"/api/jobs/runs/{o['run']}/retry", json={}), POST, ok=(200, 409)),
        Op("delete run", "CAN_MANAGE", lambda h, o: R(h, DELETE, f"/api/jobs/runs/{o['run']}"), DELETE, destroys=True),
        Op("delete", "CAN_MANAGE", lambda h, o: R(h, DELETE, j(o)), DELETE, destroys=True),
    ]
    return Fam("job", make, ops, snap, listing=lambda h: R(h, GET, "/api/jobs"), sweep=lambda o: {"job_id": o["id"], "run_id": o["run"], "task_key": "t1"})


# ---------------------------------------------------------------------------------------------------------------------------------- warehouse

def warehouse_family() -> Fam:
    def make(h, tag):
        name = nm("warehouse")
        w = jbody(R(h, POST, "/api/warehouses", json={"name": name, "engine": "duckdb", "type": "Serverless", "start": False}))
        return {"id": w["id"], "name": name}

    def snap(o):
        a = R(H["owner"], GET, f"/api/warehouses/{o['id']}").json()
        return [a.get("name"), a.get("tags"), a.get("size"), a.get("engine"), a.get("type"), a.get("auto_stop_minutes")]

    w = lambda o: f"/api/warehouses/{o['id']}"  # noqa: E731
    ops = [
        Op("get", "CAN_VIEW", lambda h, o: R(h, GET, w(o))),
        Op("queries", "CAN_VIEW", lambda h, o: R(h, GET, w(o) + "/queries")),
        Op("monitoring", "CAN_VIEW", lambda h, o: R(h, GET, w(o) + "/monitoring")),
        Op("permissions", "CAN_VIEW", lambda h, o: R(h, GET, w(o) + "/permissions")),
        Op("execute", "CAN_USE", lambda h, o: R(h, POST, w(o) + "/execute", json={"statement": "select 1"}), POST, perm="sql.execute", write=False),
        Op("stop", "CAN_MANAGE", lambda h, o: R(h, POST, w(o) + "/stop"), POST, ok=(200, 409)),
        Op("start", "CAN_USE", lambda h, o: R(h, POST, w(o) + "/start"), POST, ok=(200, 409)),
        Op("change", "CAN_MANAGE", lambda h, o: R(h, PATCH, w(o), json={"tags": {"k": "v"}}), PATCH),
        Op("delete", "CAN_MANAGE", lambda h, o: R(h, DELETE, w(o)), DELETE, destroys=True),
    ]
    return Fam("warehouse", make, ops, snap, listing=lambda h: R(h, GET, "/api/warehouses"), maker="erin", grantee="gina",
               sweep=lambda o: {"wid": o["id"]})


# ---------------------------------------------------------------------------------------------------------------------------------- Vyx space

def vyx_family() -> Fam:
    def make(h, tag):
        name = nm("vyx-space")
        s = jbody(R(h, POST, "/api/vyx/spaces", json={"name": name, "engine": "duckdb", "tables": [["mlowner", "src"]]}))
        return {"id": s["id"], "name": name}

    def snap(o):
        a = R(H["owner"], GET, f"/api/vyx/spaces/{o['id']}").json()
        return [a.get("name"), a.get("description"), a.get("certification"), a.get("tables"), a.get("instructions"), a.get("allow_writes")]

    s = lambda o: f"/api/vyx/spaces/{o['id']}"  # noqa: E731
    ops = [
        Op("get", "CAN_VIEW", lambda h, o: R(h, GET, s(o))),
        Op("mark viewed", "CAN_VIEW", lambda h, o: R(h, POST, s(o) + "/view"), POST),
        Op("conversations", "CAN_VIEW", lambda h, o: R(h, GET, s(o) + "/conversations")),
        Op("table", "CAN_VIEW", lambda h, o: R(h, GET, s(o) + "/tables/mlowner/src")),
        Op("ask a question", "CAN_RUN", lambda h, o: R(h, POST, s(o) + "/chat", json={"question": "how many rows are there?"}), POST, write=False),  # CAN_RUN asks, a read-only role included
        Op("run edited SQL", "CAN_RUN", lambda h, o: R(h, POST, s(o) + "/run", json={"sql": "select * from mlowner.src"}), POST),
        Op("change", "CAN_EDIT", lambda h, o: R(h, PATCH, s(o), json={"description": "changed"}), PATCH),
        Op("monitoring", "CAN_EDIT", lambda h, o: R(h, GET, s(o) + "/monitoring")),
        Op("benchmarks", "CAN_EDIT", lambda h, o: R(h, GET, s(o) + "/benchmarks")),
        Op("certify", "CAN_MANAGE", lambda h, o: R(h, PATCH, s(o), json={"certification": "certified"}), PATCH),
        Op("delete", "CAN_MANAGE", lambda h, o: R(h, DELETE, s(o)), DELETE, destroys=True),
    ]

    def clone(h):
        return "vyx-space", jbody(R(h, POST, f"/api/vyx/spaces/{make(h, 'clone')['id']}/clone"))["id"]

    f = Fam("vyx-space", make, ops, snap, listing=lambda h: R(h, GET, "/api/vyx/spaces"), extras=[("clone", clone)], sweep=lambda o: {"space_id": o["id"]})
    return f


# ---------------------------------------------------------------------------------------------------------------------------------- agent

def agent_family() -> Fam:
    def make(h, tag):
        name = nm("agent", lower=True)
        jbody(R(h, POST, "/api/agents", json={"name": name, "description": "ownership check", "instructions": "be brief"}))
        return {"id": name, "name": name}

    def snap(o):
        a = R(H["owner"], GET, f"/api/agents/{o['id']}").json()
        return [a.get("description"), a.get("instructions"), a.get("version"), a.get("deployed_version"), a.get("model")]

    a = lambda o: f"/api/agents/{o['id']}"  # noqa: E731
    ops = [
        Op("get", "CAN_VIEW", lambda h, o: R(h, GET, a(o))),
        Op("versions", "CAN_VIEW", lambda h, o: R(h, GET, a(o) + "/versions")),
        Op("runs", "CAN_VIEW", lambda h, o: R(h, GET, a(o) + "/runs")),
        Op("conversations", "CAN_VIEW", lambda h, o: R(h, GET, a(o) + "/conversations")),
        Op("run", "CAN_RUN", lambda h, o: R(h, POST, a(o) + "/run", json={"message": "hi"}), POST),
        Op("invoke", "CAN_RUN", lambda h, o: R(h, POST, a(o) + "/invoke", json={"input": "hi"}), POST, ok=(409, 502)),
        Op("edit", "CAN_MANAGE", lambda h, o: R(h, PUT, a(o), json={"description": "changed", "instructions": "be brief"}), PUT),
        Op("deploy", "CAN_MANAGE", lambda h, o: R(h, POST, a(o) + "/deploy", json={}), POST),
        Op("undeploy", "CAN_MANAGE", lambda h, o: R(h, POST, a(o) + "/undeploy"), POST),
        Op("delete", "CAN_MANAGE", lambda h, o: R(h, DELETE, a(o)), DELETE, destroys=True),
    ]
    return Fam("agent", make, ops, snap, listing=lambda h: R(h, GET, "/api/agents"), recreate=lambda h, o: R(h, POST, "/api/agents", json={"name": o["name"], "description": "again"}),
               sweep=lambda o: {"name": o["id"]})


# ---------------------------------------------------------------------------------------------------------------------------------- hosted app

def app_family() -> Fam:
    def make(h, tag):
        name = nm("app")
        a = jbody(R(h, POST, "/api/apps", json={"name": name, "kind": "streamlit"}))
        return {"id": a["id"], "name": name}

    def snap(o):
        a = R(H["owner"], GET, f"/api/apps/{o['id']}").json()
        env = R(H["owner"], GET, f"/api/apps/{o['id']}/env").json()
        files = [f["path"] for f in R(H["owner"], GET, f"/api/apps/{o['id']}/files").json().get("items", [])]
        return [a.get("description"), a.get("resources"), a.get("kind"), env, files]

    a = lambda o: f"/api/apps/{o['id']}"  # noqa: E731
    cx = "apps.create"  # starting, restarting, deploying and editing source need it on top of CAN_MANAGE; neither Editor nor the Data Engineer preset holds it, so an administrator makes the apps
    ops = [
        Op("get", "CAN_USE", lambda h, o: R(h, GET, a(o))),
        Op("deployments", "CAN_USE", lambda h, o: R(h, GET, a(o) + "/deployments")),
        Op("logs", "CAN_MANAGE", lambda h, o: R(h, GET, a(o) + "/logs")),
        Op("env", "CAN_MANAGE", lambda h, o: R(h, GET, a(o) + "/env")),
        Op("files", "CAN_MANAGE", lambda h, o: R(h, GET, a(o) + "/files")),
        Op("read a file", "CAN_MANAGE", lambda h, o: R(h, GET, a(o) + "/files/app.py")),
        Op("describe", "CAN_MANAGE", lambda h, o: R(h, PATCH, a(o), json={"description": "changed"}), PATCH),
        Op("set resources", "CAN_MANAGE", lambda h, o: R(h, PUT, a(o) + "/resources", json={"resources": []}), PUT),
        Op("set env", "CAN_MANAGE", lambda h, o: R(h, PUT, a(o) + "/env", json={"vars": [{"key": "ZZ_KEY", "value": "v"}]}), PUT, perm=cx),  # the variables reach the process at its next start: apps.create like the source
        Op("write a file", "CAN_MANAGE", lambda h, o: R(h, PUT, a(o) + "/files/extra.py", json={"content": "x = 1\n"}), PUT, perm=cx),
        Op("delete a file", "CAN_MANAGE", lambda h, o: R(h, DELETE, a(o) + "/files/extra.py"), DELETE, perm=cx),
        Op("start", "CAN_MANAGE", lambda h, o: R(h, POST, a(o) + "/start"), POST, perm=cx),
        Op("stop", "CAN_MANAGE", lambda h, o: R(h, POST, a(o) + "/stop"), POST),
        Op("restart", "CAN_MANAGE", lambda h, o: R(h, POST, a(o) + "/restart"), POST, perm=cx),
        Op("deploy", "CAN_MANAGE", lambda h, o: R(h, POST, a(o) + "/deploy"), POST, perm=cx),
        Op("delete", "CAN_MANAGE", lambda h, o: R(h, DELETE, a(o)), DELETE, destroys=True),
    ]

    def from_template(h):
        return "app", jbody(R(h, POST, "/api/apps", json={"name": nm("app", extra="tpl"), "template": "streamlit_hello"}))["id"]

    return Fam("app", make, ops, snap, listing=lambda h: R(h, GET, "/api/apps"), maker="owner", grantee="erin", extras=[("template", from_template)], sweep=lambda o: {"app_id": o["id"]})


# ---------------------------------------------------------------------------------------------------------------------------------- MCP server

def mcp_family() -> Fam:
    def make(h, tag):
        name = nm("mcp-server")
        s = jbody(R(h, POST, "/api/mcp/servers", json={"name": name, "transport": "http", "url": "http://zzml-mcp.invalid/mcp?key=zzml-query-key", "auth_type": "bearer",
                                                       "auth_value": "zzml-secret-token"}))
        return {"id": s["id"], "name": name}

    def snap(o):
        a = R(H["owner"], GET, f"/api/mcp/servers/{o['id']}").json()
        return [a.get("name"), a.get("description"), a.get("enabled"), a.get("allowed_tools"), a.get("url"), a.get("auth_type")]

    s = lambda o: f"/api/mcp/servers/{o['id']}"  # noqa: E731
    ops = [
        Op("get", "CAN_VIEW", lambda h, o: R(h, GET, s(o))),
        Op("call a tool", "CAN_USE", lambda h, o: R(h, POST, s(o) + "/call", json={"tool": "t", "arguments": {}}), POST),
        Op("change", "CAN_MANAGE", lambda h, o: R(h, PATCH, s(o), json={"description": "changed"}), PATCH),
        Op("discover", "CAN_MANAGE", lambda h, o: R(h, POST, s(o) + "/discover"), POST),
        Op("delete", "CAN_MANAGE", lambda h, o: R(h, DELETE, s(o)), DELETE, destroys=True),
    ]
    return Fam("mcp-server", make, ops, snap, listing=lambda h: R(h, GET, "/api/mcp/servers"), sweep=lambda o: {"server_id": o["id"]})


# ---------------------------------------------------------------------------------------------------------------------------------- skill

SKILL_CODE = 'def add(a: int, b: int) -> int:\n    """Add two numbers."""\n    return a + b\n'


def skill_family() -> Fam:
    def make(h, tag):
        name = nm("skill", lower=True)
        jbody(R(h, POST, "/api/skills", json={"name": name, "description": "ownership check", "instructions": "i", "python_code": SKILL_CODE}))
        return {"id": name, "name": name}

    def snap(o):
        a = R(H["owner"], GET, f"/api/skills/{o['id']}").json()
        return [a.get("description"), a.get("instructions"), a.get("version"), a.get("python_code")]

    s = lambda o: f"/api/skills/{o['id']}"  # noqa: E731
    cx = "code.execute"
    ops = [
        Op("get", "CAN_VIEW", lambda h, o: R(h, GET, s(o))),
        Op("versions", "CAN_VIEW", lambda h, o: R(h, GET, s(o) + "/versions")),
        Op("test a tool", "CAN_USE", lambda h, o: R(h, POST, s(o) + "/tools/add/call", json={"arguments": {"a": 1, "b": 2}}), POST, perm=cx),
        Op("edit", "CAN_EDIT", lambda h, o: R(h, PUT, s(o), json={"description": "changed", "instructions": "i", "python_code": SKILL_CODE}), PUT, perm=cx),
        Op("export", "CAN_EDIT", lambda h, o: R(h, GET, s(o) + "/export")),
        Op("restore a version", "CAN_EDIT", lambda h, o: R(h, POST, s(o) + "/versions/1/restore"), POST, perm=cx),
        Op("delete", "CAN_MANAGE", lambda h, o: R(h, DELETE, s(o)), DELETE, destroys=True),
    ]

    def imported(h):
        name = nm("skill", lower=True, extra="imp")
        doc = {"format": "lakehouse-skill", "format_version": 1, "skill": {"name": name, "description": "imported", "instructions": "", "allowed_tools": [], "python_code": None}}
        jbody(R(h, POST, "/api/skills/import", json={"document": doc}))
        return "skill", name

    return Fam("skill", make, ops, snap, listing=lambda h: R(h, GET, "/api/skills"), grantee="erin", extras=[("import", imported)],
               recreate=lambda h, o: R(h, POST, "/api/skills", json={"name": o["name"], "description": "again"}), sweep=lambda o: {"name": o["id"]})


# ---------------------------------------------------------------------------------------------------------------------------------- AI Search index

def vector_family() -> Fam:
    def make(h, tag):
        name = nm("vector-index", lower=True)
        jbody(R(h, POST, "/api/vector/indexes", json={"name": name, "source": {"kind": "documents"}, "embedding_model": "auto"}))
        doc = jbody(R(h, POST, f"/api/vector/indexes/{name}/documents", files={"file": ("d.txt", b"hello vector world", "text/plain")}))["document"]["id"]
        return {"id": name, "name": name, "doc": doc}

    def snap(o):
        a = R(H["owner"], GET, f"/api/vector/indexes/{o['id']}").json()
        return [a.get("description"), a.get("hybrid"), a.get("chunk_size"), a.get("source"), sorted(d["id"] for d in R(H["owner"], GET, f"/api/vector/indexes/{o['id']}/documents").json().get("items", []))]

    v = lambda o: f"/api/vector/indexes/{o['id']}"  # noqa: E731
    cw = "catalog.write"
    ops = [
        Op("get", "CAN_VIEW", lambda h, o: R(h, GET, v(o))),
        Op("documents", "CAN_USE", lambda h, o: R(h, GET, v(o) + "/documents")),
        Op("preview", "CAN_USE", lambda h, o: R(h, GET, v(o) + "/preview")),
        Op("query", "CAN_USE", lambda h, o: R(h, POST, v(o) + "/query", json={"query": "hello", "k": 3, "mode": "vector"}), POST, write=False, ok=(200, 409)),
        Op("sync", "CAN_EDIT", lambda h, o: R(h, POST, v(o) + "/sync"), POST, perm=cw, ok=(400,)),
        Op("add a document", "CAN_EDIT", lambda h, o: R(h, POST, v(o) + "/documents", files={"file": ("e.txt", b"more text", "text/plain")}), POST, perm=cw),
        Op("delete a document", "CAN_EDIT", lambda h, o: R(h, DELETE, v(o) + f"/documents/{o['doc']}"), DELETE, perm=cw, destroys=True),
        Op("delete", "CAN_MANAGE", lambda h, o: R(h, DELETE, v(o)), DELETE, perm=cw, destroys=True),
    ]

    def from_table(h):
        name = nm("vector-index", lower=True, extra="tbl")
        jbody(R(h, POST, "/api/vector/indexes", json={"name": name, "source": {"kind": "table", "engine": "duckdb", "schema": "mlowner", "table": "src", "text_column": "txt"}}))
        return "vector-index", name

    return Fam("vector-index", make, ops, snap, listing=lambda h: R(h, GET, "/api/vector/indexes"), grantee="erin", extras=[("table source", from_table)],
               recreate=lambda h, o: R(h, POST, "/api/vector/indexes", json={"name": o["name"], "source": {"kind": "documents"}}), sweep=lambda o: {"name": o["id"], "doc_id": o["doc"]})


# ---------------------------------------------------------------------------------------------------------------------------------- evaluation set

def eval_family() -> Fam:
    def make(h, tag):
        name = nm("eval-set")
        s = jbody(R(h, POST, "/api/evals/sets", json={"name": name, "rows": [{"input": "What is 1+1?", "expected": "2"}]}))
        run = R(h, POST, "/api/evals/runs", json={"set_id": s["id"], "target": {"kind": "model", "name": ST["gw_alias"]}, "judge_model": None})
        assert run.status_code == 202, detail_of(run)
        return {"id": s["id"], "name": name, "run": run.json()["id"]}

    def snap(o):
        a = R(H["owner"], GET, f"/api/evals/sets/{o['id']}").json()
        return [a.get("name"), a.get("description"), a.get("rows")]

    e = lambda o: f"/api/evals/sets/{o['id']}"  # noqa: E731
    ops = [
        Op("get", "CAN_VIEW", lambda h, o: R(h, GET, e(o))),
        Op("start a run", "CAN_RUN", lambda h, o: R(h, POST, "/api/evals/runs", json={"set_id": o["id"], "target": {"kind": "model", "name": ST["gw_alias"]}, "judge_model": None}), POST, perm="code.execute"),  # starting an evaluation runs a platform child: code.execute on top of the level (bob, an Analyst, lacks it, so the matrix expects a refusal at every level; alice, an Editor, and the administrator start runs in the allowed phase)
        Op("edit", "CAN_EDIT", lambda h, o: R(h, PUT, e(o), json={"description": "changed"}), PUT),
        Op("run of someone else", "CAN_MANAGE", lambda h, o: R(h, GET, f"/api/evals/runs/{o['run']}"), mine=True),
        Op("export a run", "CAN_MANAGE", lambda h, o: R(h, GET, f"/api/evals/runs/{o['run']}/export"), mine=True),
        Op("stop a run", "CAN_MANAGE", lambda h, o: R(h, POST, f"/api/evals/runs/{o['run']}/stop"), POST, mine=True),
        Op("delete a run", "CAN_MANAGE", lambda h, o: R(h, DELETE, f"/api/evals/runs/{o['run']}"), DELETE, destroys=True, mine=True),
        Op("delete", "CAN_MANAGE", lambda h, o: R(h, DELETE, e(o)), DELETE, destroys=True),
    ]

    def imported(h):
        content = json.dumps([{"input": "q", "expected": "a"}])
        return "eval-set", jbody(R(h, POST, "/api/evals/sets/import", json={"name": nm("eval-set", extra="imp"), "format": "json", "content": content}))["id"]

    return Fam("eval-set", make, ops, snap, listing=lambda h: R(h, GET, "/api/evals/sets"), extras=[("import", imported)], sweep=lambda o: {"set_id": o["id"], "run_id": o["run"]})


# ---------------------------------------------------------------------------------------------------------------------------------- ingestion pipeline

INGEST_KIND = "ingestion-pipeline"


def settled(pipeline_id: Any) -> None:
    """Waits until the pipeline has no run in progress (a pipeline that is running cannot be deleted)."""
    from app.ingest import runner
    for _ in range(150):
        if runner.running_run_id(int(pipeline_id)) is None:
            return
        time.sleep(0.1)


def ingest_source() -> dict[str, Any]:
    """A folder outside the workspace with nothing in it: a run loads nothing, so no table exists that a grantee would need privileges on to save the pipeline again."""
    if "ingest_src" not in ST:
        ST["ingest_src"] = tempfile.mkdtemp(prefix="lh-mlowner-src-")
    return {"location": ST["ingest_src"], "glob": "*.csv", "format": "csv", "incremental": False}


def ingest_target(tag: str) -> dict[str, Any]:
    COUNTER[0] += 1
    return {"engine": "duckdb", "schema_name": "main", "table": f"zzml_ingest_{tag}_{COUNTER[0]}", "mode": "append"}


def ingestion_family() -> Fam:
    def make(h, tag):
        name = nm(INGEST_KIND)
        body = {"name": name, "kind": "folder", "source": ingest_source(), "target": ingest_target("main"), "schedule": {"type": "interval", "seconds": 3600, "enabled": False}}
        p = jbody(R(h, POST, "/api/ingestion/pipelines", json=body))
        run = jbody(R(H["owner"], POST, f"/api/ingestion/pipelines/{p['id']}/run"))["id"]
        settled(p["id"])
        return {"id": p["id"], "name": name, "body": body, "run": run}

    def snap(o):
        a = R(H["owner"], GET, f"/api/ingestion/pipelines/{o['id']}").json()
        return [a.get("name"), a.get("source"), a.get("target"), a.get("schedule")]

    def delete(h, o):
        settled(o["id"])
        return R(h, DELETE, p(o))

    p = lambda o: f"/api/ingestion/pipelines/{o['id']}"  # noqa: E731
    ops = [
        Op("get", "CAN_VIEW", lambda h, o: R(h, GET, p(o))),
        Op("get a run", "CAN_VIEW", lambda h, o: R(h, GET, f"/api/ingestion/runs/{o['run']}")),
        Op("run", "CAN_RUN", lambda h, o: R(h, POST, p(o) + "/run"), POST, ok=(202, 409)),
        Op("cancel", "CAN_RUN", lambda h, o: R(h, POST, p(o) + "/cancel"), POST, ok=(200, 409)),
        Op("update", "CAN_MANAGE", lambda h, o: R(h, PUT, p(o), json=o["body"]), PUT),
        Op("schedule", "CAN_MANAGE", lambda h, o: R(h, PATCH, p(o) + "/schedule", json={"enabled": True}), PATCH),
        Op("test with its stored settings", "CAN_MANAGE", lambda h, o: R(h, POST, "/api/ingestion/files/preview", json={"kind": "folder", "source": o["body"]["source"], "pipeline_id": o["id"]}), POST,
           passes=lambda r: r.status_code in (200, 400)),
        Op("delete", "CAN_MANAGE", delete, DELETE, destroys=True),
    ]

    def uploaded(h):
        up = jbody(R(h, POST, "/api/ingestion/uploads", files={"files": ("zzml_ingest.csv", b"id,name\n1,a\n2,b\n", "text/csv")}))
        body = {"name": nm(INGEST_KIND, extra=" upload"), "format": up["format"], "options": up["options"], "columns": up["columns"], "target": {**ingest_target("up"), "mode": "create"}}
        made = jbody(R(h, POST, f"/api/ingestion/uploads/{up['token']}/pipeline", json=body))
        settled(made["pipeline"]["id"])
        return INGEST_KIND, str(made["pipeline"]["id"])

    def promoted(h):
        from app.env import assets
        from app.stores import ingest
        name = nm(INGEST_KIND, extra=" promoted")
        payload = {"kind": "folder", "source": ingest_source(), "target": ingest_target("promoted"), "schedule": None, "retry": None, "notify_on_retry": False}
        done = assets.import_assets([{"kind": "ingestion", "name": name, "payload": payload}], None, dry_run=False, actor=U["alice"], viewer=WHO["alice"]["p"])
        assert done[0]["status"] == "created", str(done)
        return INGEST_KIND, str(next(x["id"] for x in ingest.list_pipelines() if x["name"] == name))

    return Fam(INGEST_KIND, make, ops, snap, listing=lambda h: R(h, GET, "/api/ingestion/pipelines"), grantee="erin", extras=[("upload", uploaded), ("promotion", promoted)],
               sweep=lambda o: {"pipeline_id": str(o["id"]), "run_id": str(o["run"])})


def scenario_ingestion() -> None:
    """What the generic matrix cannot say: the flags the list gives each holder, a holder without catalog.write, and the environment importer."""
    from app.env import assets
    from app.stores import ingest
    print("\n-- ingestion pipeline: list flags and promotion")
    fam = next(f for f in FAMILIES if f.kind == INGEST_KIND)
    o = make_checked(fam)
    oid = fam.oid(o)

    def row(who: str) -> dict[str, Any] | None:
        return next((i for i in R(H[who], GET, "/api/ingestion/pipelines").json()["items"] if str(i["id"]) == oid), None)

    wrong = []
    for lv in levels_of(INGEST_KIND):
        put_acl(H["alice"], INGEST_KIND, oid, [entry("erin", lv)])
        got = row("erin")
        want = {"can_run": lv in ("CAN_RUN", "CAN_MANAGE"), "can_manage": lv == "CAN_MANAGE"}
        if got is None or {k: got[k] for k in want} != want:
            wrong.append(f"{lv}: {got and {k: got[k] for k in want}}")
    check("ingestion-pipeline: the list gives a holder can_run and can_manage that match the level", not wrong, "; ".join(wrong))
    put_acl(H["alice"], INGEST_KIND, oid, [entry("bob", "CAN_MANAGE")])
    got = row("bob")
    check("ingestion-pipeline: CAN_MANAGE without catalog.write lists the pipeline but offers neither run nor manage", got is not None and not got["can_run"] and not got["can_manage"], str(got))
    r = R(H["bob"], POST, f"/api/ingestion/pipelines/{oid}/run")
    check("ingestion-pipeline: CAN_MANAGE does not replace the catalog.write permission", r.status_code == 403, detail_of(r))
    put_acl(H["alice"], INGEST_KIND, oid, [])

    name = o["name"]
    names = lambda rows: [x["name"] for x in rows]  # noqa: E731
    seen = {w: name in names(assets.list_assets(["ingestion"], viewer=WHO[w]["p"])) for w in ("alice", "owner", "dave", "erin", "bob")}
    check("promotion: the list holds a pipeline for its creator and an administrator only", seen == {"alice": True, "owner": True, "dave": False, "erin": False, "bob": False}, str(seen))
    exported = assets.export_assets(["ingestion"], {"ingestion": [name]}, viewer=WHO["alice"]["p"])
    check("promotion: the creator exports it, dave does not", len(exported) == 1 and not assets.export_assets(["ingestion"], {"ingestion": [name]}, viewer=WHO["dave"]["p"]))
    changed = json.loads(json.dumps(exported[0]["payload"]))
    changed["target"]["table"] = ingest_target("changed")["table"]
    item = {"kind": "ingestion", "name": name, "payload": changed}
    before = ingest.get_pipeline(o["id"])["target"]
    refused = [assets.import_assets([item], None, dry_run=False, actor=U["dave"], viewer=WHO["dave"]["p"])[0] for _ in range(2)]
    check("promotion: dave, who cannot manage it, cannot overwrite it (twice, the same answer)",
          all(r["status"] == "failed" and "CAN_MANAGE" in (r["error"] or "") for r in refused) and ingest.get_pipeline(o["id"])["target"] == before, str(refused))
    gone = assets.restore_assets([{"kind": "ingestion", "name": name, "previous": None}], actor=U["dave"], viewer=WHO["dave"]["p"])[0]
    check("promotion: dave cannot remove it either (the pipeline is not his to see, so nothing is removed)", gone["status"] != "updated" and ingest.get_pipeline(o["id"]) is not None, str(gone))
    put_acl(H["alice"], INGEST_KIND, oid, [entry("dave", "CAN_MANAGE")])
    first = assets.import_assets([item], None, dry_run=False, actor=U["dave"], viewer=WHO["dave"]["p"])[0]
    second = assets.import_assets([item], None, dry_run=False, actor=U["dave"], viewer=WHO["dave"]["p"])[0]
    check("promotion: with CAN_MANAGE dave overwrites it, and importing the same again changes nothing", first["status"] == "updated" and second["status"] == "unchanged", f"{first} {second}")
    check("promotion: overwriting does not change who created it", rbac.owner_of(INGEST_KIND, oid) == U["alice"], str(rbac.owner_of(INGEST_KIND, oid)))
    settled(o["id"])
    removed = assets.restore_assets([{"kind": "ingestion", "name": name, "previous": None}], actor=U["dave"], viewer=WHO["dave"]["p"])[0]
    again = assets.restore_assets([{"kind": "ingestion", "name": name, "previous": None}], actor=U["dave"], viewer=WHO["dave"]["p"])[0]
    check("promotion: with CAN_MANAGE dave removes it (the creator record and the access list go; removing again changes nothing)",
          removed["status"] == "updated" and again["status"] == "unchanged" and rbac.owner_of(INGEST_KIND, oid) is None and acl_of(INGEST_KIND, oid) == [], f"{removed} {again}")


# ---------------------------------------------------------------------------------------------------------------------------------- secret

def secret_family() -> Fam:
    def make(h, tag):
        key = nm("secret", lower=True)
        s = jbody(R(h, POST, "/api/secrets", json={"scope": "env", "key": key, "value": "zzml-secret-value"}))
        return {"id": s["id"], "name": key}

    def snap(o):
        a = R(H["owner"], GET, f"/api/secrets/{o['id']}").json()
        return [a.get("description"), a.get("current_version"), a.get("version_count")]

    s = lambda o: f"/api/secrets/{o['id']}"  # noqa: E731
    sm = "secrets.manage"
    ops = [
        Op("get", "CAN_READ", lambda h, o: R(h, GET, s(o)), perm="secrets.read"),
        Op("versions", "CAN_READ", lambda h, o: R(h, GET, s(o) + "/versions"), perm="secrets.read"),
        Op("describe", "CAN_MANAGE", lambda h, o: R(h, PATCH, s(o), json={"description": "changed"}), PATCH, perm=sm),
        Op("new version", "CAN_MANAGE", lambda h, o: R(h, PATCH, s(o), json={"value": "zzml-secret-value-2", "comment": "rotate"}), PATCH, perm=sm),
        Op("roll back", "CAN_MANAGE", lambda h, o: R(h, POST, s(o) + "/rollback", json={"version": 1}), POST, perm=sm),
        Op("delete", "CAN_MANAGE", lambda h, o: R(h, DELETE, s(o)), DELETE, perm=sm, destroys=True),
    ]
    return Fam("secret", make, ops, snap, listing=lambda h: R(h, GET, "/api/secrets"), grantee="erin", share_perm=sm,
               base_entries=lambda o: [{"principal_kind": "user", "principal_id": PID["alice"], "level": "CAN_MANAGE"}], sweep=lambda o: {"secret_id": o["id"]})


# ---------------------------------------------------------------------------------------------------------------------------------- gateway endpoint

def offered(h, o):
    """The agent builder's list of models the caller may query (it holds the gateway endpoints at CAN_QUERY)."""
    r = R(h, GET, "/api/agents/status")
    r.seen = o["alias"] in r.text  # type: ignore[attr-defined]
    return r


def gateway_family() -> Fam:
    def make(h, tag):
        alias = nm("gateway-endpoint", lower=True)
        m = jbody(R(h, POST, "/api/gateway/models", json={"provider_id": ST["gw_provider"], "upstream": "llama3", "alias": alias, "kind": "chat"}))
        return {"id": m["id"], "name": alias, "alias": alias}

    def snap(o):
        for m in R(H["owner"], GET, "/api/gateway/overview").json().get("models", []):
            if m["id"] == o["id"]:
                return [m.get("alias"), m.get("description"), m.get("enabled"), m.get("tags"), m.get("upstream")]
        return None

    g = lambda o: f"/api/gateway/models/{o['id']}"  # noqa: E731
    admin = "admin.manage"

    def overview(h, o):
        r = R(h, GET, "/api/gateway/overview")
        r.seen = o["alias"] in r.text  # type: ignore[attr-defined]
        return r

    ops = [
        Op("see it in the overview", "CAN_VIEW", overview, passes=lambda r: r.status_code == 200 and r.seen, denied=lambda r: r.status_code in REFUSED or (r.status_code == 200 and not r.seen)),
        Op("offered to agents", "CAN_QUERY", offered, passes=lambda r: r.status_code == 200 and r.seen, denied=lambda r: r.status_code in REFUSED or (r.status_code == 200 and not r.seen)),
        Op("query", "CAN_QUERY", lambda h, o: R(h, POST, g(o) + "/query", json={"messages": [{"role": "user", "content": "hi"}]}), POST, write=False, passes=lambda r: r.status_code not in REFUSED),
        Op("limits", "CAN_MANAGE", lambda h, o: R(h, GET, g(o) + "/rate-limits")),
        Op("metrics", "CAN_MANAGE", lambda h, o: R(h, GET, g(o) + "/metrics")),
        Op("set limits", "CAN_MANAGE", lambda h, o: R(h, PUT, g(o) + "/rate-limits", json={}), PUT, perm=admin, passes=lambda r: r.status_code not in REFUSED),
        Op("change", "CAN_MANAGE", lambda h, o: R(h, PATCH, g(o), json={"description": "changed"}), PATCH, perm=admin),
        Op("test", "CAN_MANAGE", lambda h, o: R(h, POST, g(o) + "/test"), POST, perm=admin, passes=lambda r: r.status_code not in REFUSED),
        Op("delete", "CAN_MANAGE", lambda h, o: R(h, DELETE, g(o)), DELETE, perm=admin, destroys=True),
    ]
    return Fam("gateway-endpoint", make, ops, snap, maker="owner", grantee="bob", uid=lambda o: o["alias"], sweep=lambda o: {"model_id": o["id"]},
               listing=lambda h: R(h, GET, "/api/gateway/overview"))


# ---------------------------------------------------------------------------------------------------------------------------------- feature view

def feature_family() -> Fam:
    def entity(h) -> str:
        if "fv_entity" not in ST:
            ST["fv_entity"] = "zzmlfvent"
            jbody(R(H["alice"], POST, "/api/features/entities", json={"name": ST["fv_entity"], "join_key": "id", "value_type": "INT64"}))
        return ST["fv_entity"]

    def body_for(name: str, h) -> dict[str, Any]:
        return {"name": name, "entity": entity(h), "schema_name": "mlowner", "table": "fv_src", "key_column": "id", "feature_columns": ["score"], "timestamp_column": "event_ts"}

    def make(h, tag):
        name = nm("feature-view", lower=True)
        jbody(R(h, POST, "/api/features/views", json=body_for(name, h)))
        return {"id": name, "name": name}

    def snap(o):
        a = R(H["owner"], GET, f"/api/features/views/{o['id']}").json()
        return [a.get("description"), a.get("tags"), a.get("feature_columns"), a.get("online"), a.get("ttl_days")]

    unknown = lambda r: r.status_code == 400 and "Unknown" in r.text  # noqa: E731
    v = lambda o: f"/api/features/views/{o['id']}"  # noqa: E731
    ops = [
        Op("get", "CAN_READ", lambda h, o: R(h, GET, v(o))),
        Op("look up online", "CAN_READ", lambda h, o: R(h, POST, "/api/features/online", json={"features": [f"{o['id']}:score"], "entities": [{"id": 1}]}), POST,
           passes=lambda r: r.status_code not in REFUSED and not unknown(r), denied=lambda r: r.status_code in REFUSED or unknown(r)),
        Op("look up historically", "CAN_READ", lambda h, o: R(h, POST, "/api/features/historical", json={"features": [f"{o['id']}:score"], "entities": [{"id": 1}]}), POST,
           passes=lambda r: r.status_code not in REFUSED and not unknown(r), denied=lambda r: r.status_code in REFUSED or unknown(r)),
        Op("materialize", "CAN_EDIT", lambda h, o: R(h, POST, "/api/features/materialize", json={"views": [o["id"]], "refresh_sources": False}), POST, ok=(202,), perm="code.execute",  # Feast runs on the server: code.execute (and catalog.write) on top of the level
           passes=lambda r: r.status_code == 202, denied=lambda r: r.status_code in REFUSED or unknown(r)),
        Op("delete", "CAN_MANAGE", lambda h, o: R(h, DELETE, v(o)), DELETE, perm="code.execute", destroys=True),  # deleting re-applies the repository
    ]
    # the grantee is erin (Data Engineer: code.execute and catalog.write): bob, an Analyst, holds neither, so he could not create or delete a view whatever level he holds
    # (block_train_features of check_pentest_regressions.py covers an Analyst with CAN_MANAGE)
    return Fam("feature-view", make, ops, snap, listing=lambda h: R(h, GET, "/api/features/views"), recreate=lambda h, o: R(h, POST, "/api/features/views", json=body_for(o["name"], h)),
               sweep=lambda o: {"name": o["id"]}, grantee="erin")


# ---------------------------------------------------------------------------------------------------------------------------------- Document Intelligence

DI_READ, DI_RUN, DI_MANAGE = "docintel.read", "docintel.run", "docintel.manage"


def docintel_project_family() -> Fam:
    def make(h, tag):
        name = nm("docintel-project")
        p = jbody(R(h, POST, "/api/docintel/projects", json={"name": name}))
        return {"id": p["id"], "name": name}

    def snap(o):
        a = R(H["owner"], GET, f"/api/docintel/projects/{o['id']}").json()
        return [a.get("name"), a.get("description"), a.get("settings")]

    p = lambda o: f"/api/docintel/projects/{o['id']}"  # noqa: E731
    ops = [
        Op("get", "CAN_VIEW", lambda h, o: R(h, GET, p(o)), perm=DI_READ),
        Op("documents", "CAN_VIEW", lambda h, o: R(h, GET, p(o) + "/documents"), perm=DI_READ),
        Op("upload a document", "CAN_RUN", lambda h, o: R(h, POST, "/api/docintel/documents", data={"project_id": o["id"]}, files={"file": ("a.txt", b"invoice 1", "text/plain")}), POST,
           perm=DI_RUN, ok=(200, 201)),
        Op("change", "CAN_EDIT", lambda h, o: R(h, PUT, p(o), json={"description": "changed"}), PUT, perm=DI_MANAGE),
        Op("delete", "CAN_MANAGE", lambda h, o: R(h, DELETE, p(o), params={"confirm": o["name"]}), DELETE, perm=DI_MANAGE, destroys=True),
    ]
    return Fam("docintel-project", make, ops, snap, listing=lambda h: R(h, GET, "/api/docintel/projects"), grantee="erin", sweep=lambda o: {"project_id": o["id"]})


DI_BODIES = {"schema": {"name": "s", "fields": [{"name": "total", "type": "number"}]}, "taxonomy": {"name": "t", "labels": [{"name": "invoice"}, {"name": "other"}]},
             "policy": {"name": "p", "rules": []}}
DI_PLURAL = {"schema": "schemas", "taxonomy": "taxonomies", "policy": "policies"}


def di_body(cfg: str) -> dict[str, Any]:
    """A body that differs from every earlier one (a version identical to the latest is refused with a 409)."""
    COUNTER[0] += 1
    b = json.loads(json.dumps(DI_BODIES[cfg]))
    if cfg == "schema":
        b["fields"].append({"name": f"f{COUNTER[0]}", "type": "string"})
    elif cfg == "taxonomy":
        b["labels"].append({"name": f"l{COUNTER[0]}"})
    else:
        b["name"] = f"p{COUNTER[0]}"
    return b


def docintel_config_family(cfg: str) -> Fam:
    kind, base = f"docintel-{cfg}", f"/api/docintel/{DI_PLURAL[cfg]}"

    def make(h, tag):
        name = nm(kind)
        c = jbody(R(h, POST, base, json={"name": name, "body": DI_BODIES[cfg]}))
        return {"id": c["id"], "name": name}

    def snap(o):
        a = R(H["owner"], GET, f"{base}/{o['id']}").json()
        return [a.get("name"), a.get("description"), (a.get("latest") or {}).get("version")]

    c = lambda o: f"{base}/{o['id']}"  # noqa: E731
    ops = [
        Op("get", "CAN_VIEW", lambda h, o: R(h, GET, c(o)), perm=DI_READ),
        Op("versions", "CAN_VIEW", lambda h, o: R(h, GET, c(o) + "/versions"), perm=DI_READ),
        Op("change", "CAN_EDIT", lambda h, o: R(h, PUT, c(o), json={"description": "changed"}), PUT, perm=DI_MANAGE),
        Op("add a version", "CAN_EDIT", lambda h, o: R(h, POST, c(o) + "/versions", json={"body": di_body(cfg), "changelog": "again"}), POST, perm=DI_MANAGE),
        Op("roll back", "CAN_EDIT", lambda h, o: R(h, POST, c(o) + "/rollback", json={"version": "1.0.0"}), POST, perm=DI_MANAGE),
        Op("delete", "CAN_MANAGE", lambda h, o: R(h, DELETE, c(o)), DELETE, perm=DI_MANAGE, destroys=True),
    ]
    return Fam(kind, make, ops, snap, listing=lambda h: R(h, GET, base), grantee="erin", sweep=lambda o: {"config_id": o["id"]})


def docintel_queue_family() -> Fam:
    def make(h, tag):
        from app.docintel import review
        project = jbody(R(h, POST, "/api/docintel/projects", json={"name": nm("docintel-queue", extra="fixture project").replace("ZZMLdocintelqueue", "queue")}))["id"]
        everyone = [entry(n, "CAN_EDIT") for n in ("bob", "dave", "vic", "erin", "gina")]
        put_acl(h, "docintel-project", project, everyone)  # the project is open to everyone at the level its queues need, so what is checked is the queue's own list
        name = nm("docintel-queue")
        q = jbody(R(h, POST, "/api/docintel/queues", json={"name": name, "project_id": project}))
        doc = jbody(R(h, POST, "/api/docintel/documents", data={"project_id": project}, files={"file": ("q.txt", f"invoice {name}".encode(), "text/plain")}))["id"]
        item = review.create_item(project, q["id"], document_id=doc, run_id=None, reason="check", proposed={}, user="system", unassigned=True)
        return {"id": q["id"], "name": name, "project": project, "item": item.id}

    def snap(o):
        a = R(H["owner"], GET, f"/api/docintel/queues/{o['id']}").json()
        return [a.get("name"), a.get("description"), a.get("sla_hours"), a.get("assignees")]

    q = lambda o: f"/api/docintel/queues/{o['id']}"  # noqa: E731

    def items(h, o):
        r = R(h, GET, "/api/docintel/review/items", params={"project_id": o["project"], "queue_id": o["id"]})
        r.seen = r.status_code == 200 and bool(r.json().get("items"))  # type: ignore[attr-defined]
        return r

    ops = [
        Op("get", "CAN_VIEW", lambda h, o: R(h, GET, q(o)), perm=DI_READ),
        Op("items", "CAN_VIEW", items, perm=DI_READ, passes=lambda r: r.seen, denied=lambda r: r.status_code in REFUSED or not r.seen),
        Op("an item", "CAN_VIEW", lambda h, o: R(h, GET, f"/api/docintel/review/items/{o['item']}"), perm=DI_READ),
        Op("claim an item", "CAN_REVIEW", lambda h, o: R(h, POST, f"/api/docintel/review/items/{o['item']}/claim", json={"expected_version": 1}), POST, perm=DI_RUN, ok=(200, 409)),
        Op("change", "CAN_MANAGE", lambda h, o: R(h, PUT, q(o), json={"description": "changed"}), PUT, perm=DI_MANAGE),
        Op("delete", "CAN_MANAGE", lambda h, o: R(h, DELETE, q(o)), DELETE, perm=DI_MANAGE, destroys=True),
    ]
    return Fam("docintel-queue", make, ops, snap, listing=None, grantee="erin", sweep=lambda o: {"queue_id": o["id"], "item_id": o["item"], "project_id": o["project"]})



# ================================================================================================================================================ across the kinds

DOCUMENTED_DEFAULTS = {"vyx-space": "CAN_RUN", "gateway-endpoint": "CAN_QUERY", "docintel-schema": "CAN_USE", "docintel-taxonomy": "CAN_USE",
                       "docintel-policy": "CAN_USE", "warehouse": "CAN_USE", "secret": None}
DATA_KIND_NAMES = ("catalog", "schema", "table")


def scenario_shared_levels() -> None:
    """What every kind gives a signed-in person with no grant, read off the registry the resolver uses (the workspace items and data kinds are decided in their own checks)."""
    print("\n-- shared levels")
    bad = []
    for spec in permissions.OBJECT_KIND_LIST:
        if spec.kind in permissions.WORKSPACE_ITEM_KINDS or spec.kind in DATA_KIND_NAMES:
            continue
        if spec.shared in ("CAN_EDIT", "CAN_MANAGE"):
            bad.append(f"{spec.kind} shares {spec.shared}")
        if spec.shared is not None and spec.shared not in spec.levels:
            bad.append(f"{spec.kind} shares {spec.shared}, which is not one of its levels")
    check("shared: no ML or AI kind gives everybody CAN_EDIT or CAN_MANAGE", not bad, "; ".join(bad))
    own = [s for s in permissions.OBJECT_KIND_LIST if s.follows_setting and s.kind not in permissions.WORKSPACE_ITEM_KINDS]
    check("shared: the kinds that belong to their creator share their first level only, and only when the workspace shows items (follows the setting)",
          own and all(s.shared == s.levels[0] and s.follows_setting for s in own), str([s.kind for s in own if s.shared != s.levels[0]]))
    fixed = {s.kind: s.shared for s in permissions.OBJECT_KIND_LIST if s.kind in DOCUMENTED_DEFAULTS}
    check("shared: the documented fixed defaults are Vyx space CAN_RUN, gateway endpoint CAN_QUERY, schema, taxonomy and policy CAN_USE, SQL warehouse CAN_USE, secret none (a job is its creator's like a serving endpoint: CAN_VIEW in open mode)",
          fixed == DOCUMENTED_DEFAULTS and not any(permissions.OBJECT_KINDS[k].follows_setting for k in DOCUMENTED_DEFAULTS), str(fixed))
    check("shared: folders, notebooks, queries and dashboards follow the workspace setting and share CAN_MANAGE in open mode",
          all(permissions.OBJECT_KINDS[k].follows_setting and permissions.OBJECT_KINDS[k].shared == "CAN_MANAGE" for k in permissions.WORKSPACE_ITEM_KINDS))
    check("shared: catalogs, schemas and tables are decided by their grants (CAN_MANAGE is their table-access default, not a creator right)",
          all(permissions.OBJECT_KINDS[k].shared == "CAN_MANAGE" and not permissions.OBJECT_KINDS[k].follows_setting for k in DATA_KIND_NAMES))
    covered = {f.kind for f in FAMILIES} | {"service-principal"}  # service-principal (CAN_USE / CAN_MANAGE for a job's "Run as") has no creation route of its own: scripts/check_jobs.py covers it
    missing = [s.kind for s in permissions.OBJECT_KIND_LIST if s.kind not in covered and s.kind not in permissions.WORKSPACE_ITEM_KINDS and s.kind not in DATA_KIND_NAMES]
    check("coverage: every kind that has a creation route is covered by a family above", not missing, f"missing {missing}")


GRAPH_KIND = {"job": "job", "vyx-space": "vyx", "agent": "agent", "registered-model": "model", "experiment": "experiment", "feature-view": "feature_view", "serving-endpoint": "endpoint",
              "vector-index": "vector_index", "docintel-project": "docintel_project", "docintel-schema": "docintel_schema", "docintel-taxonomy": "docintel_taxonomy",
              "docintel-policy": "docintel_policy"}
STREAMS = re.compile(r"/stream$|/events$|/live$|^/api/apps/[^/]+/proxy|/logs/follow$")


def sweep_bindings() -> list[tuple[str, dict[str, str], set[str]]]:
    out = []
    for kind, (fam, o) in SWEEP_OBJECTS.items():
        b = dict(fam.sweep(o)) if fam.sweep else {}
        if kind in GRAPH_KIND:
            gid = f"{GRAPH_KIND[kind]}:{o['id']}"
            b |= {"id": gid, "node": gid, "asset_id": gid, "source": gid, "target": gid}
        out.append((kind, b, {str(v) for v in b.values() if len(str(v)) >= 8}))
    return out


def sweep(headers: dict[str, str], allowed: set[str]) -> tuple[list[str], int, bool]:
    """(routes whose answer held the marker, or the id (answers below 300), of an object of a kind not in `allowed`, routes asked, whether any answer held a marker). A refusal that
    repeats the id the caller sent in the URL is not a leak. Every GET route of the OpenAPI document is asked with the real ids substituted by path parameter name."""
    binds = sweep_bindings()
    leaks: list[str] = []
    asked, seen = 0, False
    for path, ops in sorted(app.openapi()["paths"].items()):
        op = ops.get("get")
        if op is None or STREAMS.search(path) or path.startswith("/api/auth/"):
            continue
        params = set(re.findall(r"\{([^}:]+)(?::path)?\}", path))
        qparams = {pr["name"] for pr in op.get("parameters", []) if pr["in"] == "query"}
        use = [b for _, b, _ in binds if (params | qparams) & set(b)] or [{}]
        for b in use:
            url = re.sub(r"\{([^}:]+)(?::path)?\}", lambda m: b.get(m.group(1), "x"), path)
            query = {n: "ZZML" for n in qparams if n in ("q", "query", "search", "text", "name")}
            query.update({n: b[n] for n in qparams if n in b})
            r = client.get(url, headers=headers, params=query)
            asked += 1
            if r.status_code == 429:
                leaks.append(f"{path} rate limited")
            body = r.text.lower()
            if r.status_code >= 300:  # a refusal that repeats what the caller sent in the URL is not a leak (a name-keyed object's name is its id)
                for sent in [*re.findall(r"[^/]+", url), *query.values()]:
                    body = body.replace(sent.lower(), "")
            seen = seen or "zzml" in body
            for kind, _, ids in binds:
                if kind not in allowed and (marker_of(kind).lower() in body or (r.status_code < 300 and any(i.lower() in body for i in ids))):
                    leaks.append(f"{path} ({r.status_code}) {kind}")
    return sorted(set(leaks)), asked, seen


def scenario_sweep() -> None:
    from app.kg import build as kg_build, glossary
    print("\n-- marker sweep")
    kg_build.run("manual", "check")  # the graph holds every object made above
    visible = {k for k in SWEEP_OBJECTS if base_level(k, False) is not None}
    leaks, asked, _ = sweep(H["sam"], visible)
    check(f"sweep: no GET route ({asked} asked) returns an object of alice's to sam (an Analyst with no grants) except the kinds with a fixed default", not leaks and asked > 300, str(leaks[:10]))
    leaks_a, _, seen_a = sweep(H["alice"], set(SWEEP_OBJECTS))
    check("sweep: alice's own sweep shows the markers (the detector can see a leak) and is allowed all of it", seen_a and not leaks_a, str(leaks_a[:6]))
    mode_set("open")
    try:
        leaks_o, _, seen_o = sweep(H["sam"], {k for k in SWEEP_OBJECTS if base_level(k, True) is not None})
    finally:
        mode_set("private")
    check("sweep: in open mode sam sees the objects of the kinds that share their first level and still nothing of the closed kinds", seen_o and not leaks_o, str(leaks_o[:6]))
    leaks2, _, _ = sweep(H["sam"], visible)
    check("sweep: back in private mode the sweep is clean again", not leaks2, str(leaks2[:6]))
    # a graph term linked to a hidden asset must not reveal it
    pick = next(((k, o) for k, (f, o) in SWEEP_OBJECTS.items() if k in GRAPH_KIND and GRAPH_KIND[k] in glossary.LINKABLE and base_level(k, False) is None), None)
    if pick is None:
        skip("sweep: glossary term linked to a hidden asset", "no kind with a linkable graph node was covered")
        return
    kind, o = pick
    term = jbody(R(H["alice"], POST, "/api/graph/glossary", json={"name": "ZZMLglossary term", "definition": "ownership check", "status": "approved"}))["id"]
    linked = R(H["alice"], PUT, f"/api/graph/glossary/{term}/links", json={"asset_ids": [f"{GRAPH_KIND[kind]}:{o['id']}"]})
    kg_build.run("manual", "check")
    check("glossary: alice links her own hidden asset to a term", linked.status_code == 200 and linked.json().get("linked", 0) >= 1, detail_of(linked))
    mine = R(H["alice"], GET, f"/api/graph/glossary/{term}").text.lower()
    theirs = [R(H["sam"], GET, p).text.lower() for p in (f"/api/graph/glossary/{term}", "/api/graph/glossary", "/api/graph/glossary/lookup?q=ZZMLglossary")]
    marker = marker_of(kind).lower()
    check("glossary: alice sees the asset through the term; sam sees the term and nothing of the hidden asset (name or id)",
          marker in mine and all(marker not in t and str(o["id"]).lower() not in t for t in theirs), f"{[t[:200] for t in theirs]}")


def scenario_migration() -> None:
    """Objects made before creators were recorded are adopted at start, twice without a second effect; the creator comes from the row, the tag or the audit log; an
    unrecoverable one is `unassigned`, which only administrators manage and which no person (a user literally named like it included) holds."""
    print("\n-- migration (creators.adopt)")

    def forget_owner(kind: str, oid: str) -> None:
        with ml._connect() as c:
            c.execute("delete from owners where kind = ? and object = ?", (kind, oid))

    def forget_audit(actions: tuple[str, ...], oid: str) -> None:
        with settings_store._db() as c:
            for a in actions:
                c.execute("delete from audit where action = ? and (target_id = ? or target_name = ?)", (a, oid, oid))

    twins = []
    for name in ("unassigned", "workspace", "me"):
        twins.append(settings_store.create_principal("service", name, name, [next(r["id"] for r in settings_store.list_roles() if r["name"] == "Editor")], []))
    by_kind = {f.kind: f for f in FAMILIES}
    for kind, spec in creators.LEGACY.items():
        fam = by_kind.get(kind)
        if fam is None:
            skip(f"migration: {kind}", "the kind is not covered in this run")
            continue
        o = make_checked(fam)
        oid = fam.oid(o)
        forget_owner(kind, oid)
        before = rbac.owner_of(kind, oid)
        n1 = creators.adopt()
        n2 = creators.adopt()
        got = rbac.owner_of(kind, oid)
        source = "its own row or tag" if spec.native else "the audit log"
        check(f"migration: {kind} made before creators were recorded gets its creator back from {source}", before is None and got == U[fam.maker] and n1 >= 1, f"{before!r} -> {got!r} (added {n1})")
        check(f"migration: {kind}: adopting a second time adds nothing", n2 == 0, str(n2))
        # the creator the audit log or the row names is never overwritten by a later adopt
        o2 = make_checked(fam, tag="lost")
        oid2 = fam.oid(o2)
        forget_owner(kind, oid2)
        forget_audit(spec.actions, oid2)
        creators.adopt()
        creators.adopt()
        got2 = rbac.owner_of(kind, oid2)
        if spec.native:
            check(f"migration: {kind}: with the audit trail gone the row still names its creator", got2 == U[fam.maker], repr(got2))
            continue
        if spec.fallback is not None:
            check(f"migration: {kind}: with the audit trail gone the weaker record of the same object names the creator", got2 == U[fam.maker], repr(got2))
            o2 = make_checked(fam, tag="lost run_as")
            oid2 = fam.oid(o2)
            forget_owner(kind, oid2)
            forget_audit(spec.actions, oid2)
            from app.stores import ingest
            with ingest._db() as c:
                c.execute("update pipelines set run_as = null where id = ?", (oid2,))
            creators.adopt()
            creators.adopt()
            got2 = rbac.owner_of(kind, oid2)
        check(f"migration: {kind}: when nobody can be named the creator is 'unassigned'", got2 == workspace.UNASSIGNED_OWNER, repr(got2))
        top = levels_of(kind)[-1]
        holders = [n for n in WHO if n not in ("team", "owner") and rbac.can_object(PID[n], kind, oid2, top)]
        check(f"migration: {kind}: only an administrator manages an unassigned object (no person, the old maker included, does)", rbac.can_object(PID["owner"], kind, oid2, top) and not holders, str(holders))
        mode_set("open")
        try:
            holders_open = [n for n in WHO if n not in ("team", "owner") and rbac.can_object(PID[n], kind, oid2, top)]
        finally:
            mode_set("private")
        check(f"migration: {kind}: open mode does not change that", not holders_open, str(holders_open))
        check(f"migration: {kind}: a service named 'unassigned', 'workspace' or 'me' does not hold the creator right through it",
              not any(rbac.is_object_owner(t["id"], kind, oid2) or rbac.can_object(t["id"], kind, oid2, top) for t in twins))
    # kinds with no creators of their own (feature entities and services keep it in a column)
    check("migration: the creator columns of feature entities and services are filled by the same adopt (second run adds nothing)", creators.adopt() == 0)


def scenario_renames() -> None:
    """A model rename moves its creator and its access list; a recreated name starts clean (models are named by their key)."""
    print("\n-- rename")
    a = H["alice"]
    old, new = nm("registered-model", lower=True, extra="old"), nm("registered-model", lower=True, extra="new")
    jbody(R(a, POST, "/api/models", json={"name": old}))
    put_acl(a, "registered-model", old, [entry("dave", "CAN_EDIT")])
    r = R(a, PATCH, f"/api/models/{old}", json={"name": new})
    check("rename: alice renames her model", r.status_code == 200, detail_of(r))
    check("rename: the creator moved with the name", rbac.owner_of("registered-model", new) == U["alice"] and rbac.owner_of("registered-model", old) is None)
    check("rename: the access list moved with the name (dave keeps CAN_EDIT on the new name, holds nothing on the old)",
          acl_of("registered-model", new) == [("user", PID["dave"], "CAN_EDIT")] and acl_of("registered-model", old) == [] and rbac.can_object(PID["dave"], "registered-model", new, "CAN_EDIT")
          and not rbac.can_object(PID["dave"], "registered-model", old, "CAN_READ"))
    r = R(H["bob"], POST, "/api/models", json={"name": old})
    check("rename: bob makes a model with the old name and inherits nothing of it", r.status_code == 201 and rbac.owner_of("registered-model", old) == U["bob"] and acl_of("registered-model", old) == []
          and not rbac.can_object(PID["dave"], "registered-model", old, "CAN_READ"), detail_of(r))
    R(H["bob"], DELETE, f"/api/models/{old}")
    R(a, DELETE, f"/api/models/{new}")
    # a gateway endpoint is named by its alias
    alias = nm("gateway-endpoint", lower=True, extra="old")
    g = jbody(R(H["owner"], POST, "/api/gateway/models", json={"provider_id": ST["gw_provider"], "upstream": "llama3", "alias": alias, "kind": "chat"}))
    put_acl(H["owner"], "gateway-endpoint", alias, [entry("dave", "CAN_MANAGE")])
    moved = alias + "x"
    r = R(H["owner"], PATCH, f"/api/gateway/models/{g['id']}", json={"alias": moved})
    check("rename: the gateway endpoint alias moves the creator and the list", r.status_code == 200 and rbac.owner_of("gateway-endpoint", moved) == U["owner"]
          and acl_of("gateway-endpoint", moved) == [("user", PID["dave"], "CAN_MANAGE")] and rbac.owner_of("gateway-endpoint", alias) is None and acl_of("gateway-endpoint", alias) == [], detail_of(r))
    R(H["owner"], DELETE, f"/api/gateway/models/{g['id']}")
    check("rename: deleting the endpoint drops its creator and list", rbac.owner_of("gateway-endpoint", moved) is None and acl_of("gateway-endpoint", moved) == [])


def scenario_specials() -> None:
    """What the levels hide inside one object: credentials of an MCP server, the source of a skill, the value of a secret."""
    print("\n-- credentials and source")
    by_kind = {f.kind: f for f in FAMILIES}
    if "mcp-server" in by_kind:
        fam = by_kind["mcp-server"]
        o = make_checked(fam, tag="creds")
        put_acl(H["alice"], "mcp-server", o["id"], [entry("bob", "CAN_VIEW")])
        seen = R(H["bob"], GET, f"/api/mcp/servers/{o['id']}").text
        check("mcp-server: CAN_VIEW shows neither the URL's credentials and query nor the bearer secret", all(x not in seen for x in ("zzml-url-pass", "zzml-query-key", "zzml-secret-token")), seen[:300])
        put_acl(H["alice"], "mcp-server", o["id"], [entry("bob", "CAN_MANAGE")])
        managed = R(H["bob"], GET, f"/api/mcp/servers/{o['id']}").text
        check("mcp-server: CAN_MANAGE shows the URL as it was saved but never the bearer secret", "zzml-query-key" in managed and "zzml-secret-token" not in managed, managed[:300])
        r_alice = R(H["alice"], PUT, f"/api/mcp/servers/{o['id']}/allowed-tools", json={"tools": None})
        r_admin = R(H["owner"], PUT, f"/api/mcp/servers/{o['id']}/allowed-tools", json={"tools": None})
        check("mcp-server: the allow-list is for administrators and engine managers even for the creator", r_alice.status_code == 403 and r_admin.status_code == 200, f"{r_alice.status_code} {r_admin.status_code}")
        R(H["alice"], DELETE, f"/api/mcp/servers/{o['id']}")
    if "skill" in by_kind:
        o = make_checked(by_kind["skill"], tag="src")
        put_acl(H["alice"], "skill", o["id"], [entry("bob", "CAN_VIEW")])
        seen = R(H["bob"], GET, f"/api/skills/{o['id']}")
        check("skill: CAN_VIEW lists the tools and hides the Python source", seen.status_code == 200 and seen.json().get("python_code") in (None, "") and "return a + b" not in seen.text, seen.text[:200])
        put_acl(H["alice"], "skill", o["id"], [entry("erin", "CAN_EDIT")])
        check("skill: CAN_EDIT reads the source", "return a + b" in R(H["erin"], GET, f"/api/skills/{o['id']}").text)
        R(H["alice"], DELETE, f"/api/skills/{o['id']}")
    if "secret" in by_kind:
        o = make_checked(by_kind["secret"], tag="reveal")
        put_acl(H["alice"], "secret", o["id"], [entry("alice", "CAN_MANAGE"), entry("erin", "CAN_MANAGE")])
        body = {"note": "ownership check"}
        refused = [R(H[w], POST, f"/api/secrets/{o['id']}/reveal", json=body).status_code for w in ("alice", "erin")]
        shown = R(H["owner"], POST, f"/api/secrets/{o['id']}/reveal", json=body)
        check("secret: nobody but an administrator reveals a value, the creator and a CAN_MANAGE grantee included", refused == [403, 403] and shown.status_code == 200 and shown.json().get("value") == "zzml-secret-value",
              f"{refused} {shown.status_code}")
        R(H["alice"], DELETE, f"/api/secrets/{o['id']}")


# ================================================================================================================================================ objects without a kind

def refused_for(who: str, method: str, path: str, **kw) -> bool:
    r = R(H[who], method, path, **kw)
    return r.status_code in (401, 403, 404)


def scenario_kindless() -> None:
    """The objects that have no access-list kind: who may change them follows the route's own rule (creator, administrator, folder level, workspace permission)."""
    print("\n-- objects without a kind")
    a = H["alice"]
    # alerts: an object kind of the resolver (CAN_RUN, CAN_MANAGE; the folder it is filed in applies by level name); scripts/check_alerts_acl.py has the full matrix
    q = jbody(R(a, POST, "/api/queries", json={"name": "ZZMLalertquery", "statement": "select 1 as x"}))
    al = jbody(R(a, POST, "/api/alerts", json={"name": nm("alert"), "query_id": q["id"], "operator": "is_not_null", "parent_id": workspace.home_id(U["alice"])}))
    check("alert: the creator is recorded", al.get("owner") == U["alice"], str(al.get("owner")))
    patch = lambda who: R(H[who], PATCH, f"/api/alerts/{al['id']}", json={"paused": True})  # noqa: E731
    check("alert: bob and dave may not change or delete another person's alert", patch("bob").status_code == 403 and patch("dave").status_code == 403
          and R(H["bob"], DELETE, f"/api/alerts/{al['id']}").status_code == 403 and R(H["dave"], DELETE, f"/api/alerts/{al['id']}").status_code == 403)
    put_acl(a, "folder", workspace.home_id(U["alice"]), [entry("dave", "CAN_EDIT")])
    check("alert: CAN_EDIT on the folder it is filed in gives dave CAN_RUN only (an alert is edited with CAN_MANAGE), so he still may not change it", patch("dave").status_code == 403)
    put_acl(a, "folder", workspace.home_id(U["alice"]), [entry("dave", "CAN_MANAGE")])
    check("alert: CAN_MANAGE on the folder it is filed in lets dave change it, bob still may not", patch("dave").status_code == 200 and patch("bob").status_code == 403)
    check("alert: the creator and the administrator change it, deleting twice answers 404",
          patch("alice").status_code == 200 and patch("owner").status_code == 200 and R(a, DELETE, f"/api/alerts/{al['id']}").status_code in OKAY
          and R(a, DELETE, f"/api/alerts/{al['id']}").status_code == 404)
    # Visual Data Prep flows and ingestion pipelines: catalog.write for every change
    flow = jbody(R(a, POST, "/api/prep/flows", json={"name": nm("flow")}))
    check("prep flow: an Analyst (no catalog.write) is refused create, change, duplicate and delete; an Editor with catalog.write may (documented residual)",
          refused_for("bob", POST, "/api/prep/flows", json={"name": "bobflow"}) and refused_for("bob", PATCH, f"/api/prep/flows/{flow['id']}", json={"name": "x"})
          and refused_for("bob", POST, f"/api/prep/flows/{flow['id']}/duplicate") and refused_for("bob", DELETE, f"/api/prep/flows/{flow['id']}")
          and R(H["dave"], POST, f"/api/prep/flows/{flow['id']}/duplicate").status_code == 201)
    check("prep flow: the creator deletes it", R(a, DELETE, f"/api/prep/flows/{flow['id']}").status_code in OKAY)
    ing = [(POST, "/api/ingestion/pipelines", {"json": {}}), (DELETE, "/api/ingestion/pipelines/1", {}), (POST, "/api/ingestion/pipelines/1/run", {}),
           (POST, "/api/ingestion/pipelines/1/cancel", {}), (POST, "/api/ingestion/uploads", {"files": {"file": ("a.csv", b"a,b\n1,2\n", "text/csv")}}),
           (POST, "/api/ingestion/rest/test", {"json": {}}), (POST, "/api/ingestion/files/preview", {"json": {}})]
    wrong = [f"{m} {p} -> {R(H['bob'], m, p, **kw).status_code}" for m, p, kw in ing if not refused_for("bob", m, p, **kw)]
    check("ingestion: an Analyst is refused every pipeline, upload, test and preview route", not wrong, "; ".join(wrong))
    # dbt run detail, stream and cancel need code.execute
    wrong = [f"{m} {p}" for m, p in ((GET, "/api/dbt/runs/1"), (POST, "/api/dbt/runs/1/cancel"), (GET, "/api/dbt/runs/1/stream")) if R(H["bob"], m, p).status_code != 403
             or R(H["alice"], m, p).status_code == 403]
    check("dbt: run detail, stream and cancel are for code.execute holders (bob 403, alice reaches the run)", not wrong, "; ".join(wrong))
    # pools and engines
    pool = {"json": {"name": "zzml pool", "kind": "local"}}
    check("pools and engines: creating a pool needs engines.manage (bob, dave, alice refused)", all(R(H[w], POST, "/api/serverless/pools", **pool).status_code == 403 for w in ("bob", "dave", "alice"))
          and R(H["owner"], POST, "/api/serverless/pools", **pool).status_code != 403)
    check("pools and engines: changing an engine needs engines.manage", all(R(H[w], POST, "/api/engines/duckdb/start").status_code in (403, 404, 405) for w in ("bob", "alice")))
    # personal notification destinations belong to one person
    d = R(a, POST, "/api/notifications/destinations", json={"name": "ZZMLdest", "url": "json://zzml-hook.invalid/zzml"})
    if d.status_code == 201:
        did = d.json()["id"]
        check("notification destination: a personal destination is listed to its person only and bob cannot delete or test it",
              "ZZMLdest" in R(a, GET, "/api/notifications/destinations").text and "ZZMLdest" not in R(H["bob"], GET, "/api/notifications/destinations").text
              and refused_for("bob", DELETE, f"/api/notifications/destinations/{did}") and refused_for("bob", POST, f"/api/notifications/destinations/{did}/test"))
        check("notification destination: its person deletes it", R(a, DELETE, f"/api/notifications/destinations/{did}").status_code in OKAY)
    else:
        check("notification destination: alice makes a personal destination", False, detail_of(d))
    # gateway providers, keys, usage, logs, available models
    prov = ST["gw_provider"]
    gets = ("/api/gateway/keys", "/api/gateway/usage", "/api/gateway/logs", f"/api/gateway/providers/{prov}/available-models")
    check("gateway: bob, alice and dave are refused keys, usage, logs and available models; the administrator is not",
          all(R(H[w], GET, p).status_code == 403 for w in ("bob", "alice", "dave") for p in gets) and all(R(H["owner"], GET, p).status_code != 403 for p in gets))
    check("gateway: ai.activity.read opens usage and logs and not keys or provider models",
          all(R(H["audrey"], GET, p).status_code == 200 for p in gets[1:3]) and all(R(H["audrey"], GET, p).status_code == 403 for p in (gets[0], gets[3])))
    check("gateway: bob and alice cannot add or remove a provider or a key",
          all(R(H[w], m, p, json={}).status_code == 403 for w in ("bob", "alice") for m, p in ((POST, "/api/gateway/providers"), (DELETE, f"/api/gateway/providers/{prov}"), (POST, "/api/gateway/keys"))))
    # feature entities: the person who defined one or an administrator deletes it
    if "feature-view" in {f.kind for f in FAMILIES}:
        ent = jbody(R(a, POST, "/api/features/entities", json={"name": "zzmlent2", "join_key": "id"}))
        check("feature entity: the creator is recorded", ent.get("created_by") == U["alice"], str(ent))
        check("feature entity: bob and dave cannot delete it, the creator can, a second delete answers 404",
              R(H["bob"], DELETE, "/api/features/entities/zzmlent2").status_code == 403 and R(H["dave"], DELETE, "/api/features/entities/zzmlent2").status_code == 403
              and R(a, DELETE, "/api/features/entities/zzmlent2").status_code == 204 and R(a, DELETE, "/api/features/entities/zzmlent2").status_code == 404)
    skip("git trigger delete (needs CAN_MANAGE on its job)", "a trigger needs a configured Git repository and its webhook; not creatable in the sandbox without network")
    skip("environment promotion (import or restore of a job, agent or skill)", "promotion runs between two control-plane environments, each its own API process on its own ports; not creatable in-process")


def scenario_onboarding() -> None:
    """The objects the setup companion's sample content makes belong to the person who applied it."""
    print("\n-- onboarding seeds")
    before = ml.all_owners()
    r = R(H["owner"], POST, "/api/onboarding/sample-content")
    if r.status_code not in OKAY:
        skip("onboarding seeds: sample content", f"POST /api/onboarding/sample-content answered {r.status_code}: {r.text[:120]}")
        return
    time.sleep(2)
    new = {k: v for k, v in ml.all_owners().items() if k not in before}
    if not new:
        skip("onboarding seeds: creator of ML and AI objects", "POST /api/onboarding/sample-content made no ML or AI object in this workspace (it needs a configured preset, gateway model or sample dataset); the steps in app/onboarding/steps/ml.py and ai.py call ml.set_owner with the acting person (reviewed, not exercised)")
        return
    check("onboarding: every object it made records the administrator who applied it, never a placeholder", all(v == U["owner"] for v in new.values()), str(new)[:300])


def scenario_idempotency() -> None:
    print("\n-- idempotency")
    check("idempotency: adopt() has nothing left to add", creators.adopt() == 0 and creators.adopt() == 0)


def first_event(r) -> dict[str, Any]:
    """The first server-sent event of a streamed answer."""
    return json.loads(r.text.split("data: ", 1)[1].split("\n", 1)[0])


def scenario_query_gate() -> None:
    """CAN QUERY, CAN RUN and CAN VIEW for a read-only role (Databricks: CAN QUERY on a serving endpoint). The coarse gate (`rbac.route_denial`) admits the asking, querying and commenting
    POSTs of `auth/object_posts.py` only when the resolver grants the matching level on the object the request names; a Viewer with no grant, or a grant on another object, keeps the
    403 "read-only", and nothing else of the object opens. Real model calls are out of scope: a passing request answers the setup message of its handler (409, 502, the stream's
    error), never the gate's 403."""
    print("\n-- query gate")
    from app.routers import vyx as vyx_router
    mode_set("private")
    _, wes_h = person("wes@example.com", "Viewer")
    vic = H["vic"]
    gated = lambda r: r.status_code == 403 and "read-only" in r.text  # noqa: E731 - the coarse gate's own answer

    # serving endpoints: CAN_QUERY on A is not a grant on B
    sfam = serving_family()
    ea, eb = make_checked(sfam), make_checked(sfam, tag="other")
    query = lambda h, o: R(h, POST, f"/api/serving/{o['id']}/invocations", json={"inputs": [[1]]})  # noqa: E731
    check("query gate, serving: a Viewer with no grant is refused by the gate", gated(query(vic, ea)), detail_of(query(vic, ea)))
    put_acl(H["alice"], "serving-endpoint", ea["id"], [entry("vic", "CAN_VIEW")])
    check("query gate, serving: CAN_VIEW only does not open Query", gated(query(vic, ea)), detail_of(query(vic, ea)))
    put_acl(H["alice"], "serving-endpoint", ea["id"], [entry("vic", "CAN_QUERY")])
    r = query(vic, ea)
    check("query gate, serving: CAN_QUERY passes the gate (the endpoint is not running here: 409, never the gate's 403)", r.status_code == 409, detail_of(r))
    check("query gate, serving: the endpoint page tells a Viewer with CAN_QUERY it may query", R(vic, GET, f"/api/serving/{ea['id']}").json().get("access") == {"can_query": True})
    check("query gate, serving: CAN_QUERY on A is no grant on B", gated(query(vic, eb)), detail_of(query(vic, eb)))
    s_path = f"/api/serving/{ea['id']}"
    changes = [R(vic, PATCH, s_path, json={"description": "x"}), R(vic, POST, s_path + "/start"), R(vic, POST, s_path + "/stop"), R(vic, DELETE, s_path),
               put_acl(vic, "serving-endpoint", ea["id"], [entry("vic", "CAN_MANAGE")]), R(vic, POST, "/api/serving", json={"name": "vicmade", "model_name": "x", "ref_type": "version", "ref": "1"})]
    check("query gate, serving: CAN_QUERY lets a Viewer change nothing (edit, start, stop, delete, share, create all 403)", all(x.status_code == 403 for x in changes), "; ".join(detail_of(x) for x in changes if x.status_code != 403))
    check("query gate, serving: the same request twice answers the same", query(vic, ea).status_code == 409 and query(vic, ea).status_code == 409)
    scoped = token(WHO["vic"]["p"], scopes=["ml.read"])
    r = query(scoped, ea)
    check("query gate, serving: a token without ml.serve fails closed (403 token_scope)", r.status_code == 403 and body_of(r).get("code") == "token_scope", detail_of(r))

    # gateway endpoints (AI Gateway aliases): restrict every alias so the shared CAN_QUERY default does not reach a Viewer
    gfam = gateway_family()
    ga, gb = make_checked(gfam), make_checked(gfam, tag="other")
    for m in R(H["owner"], GET, "/api/gateway/overview").json().get("models", []):
        put_acl(H["owner"], "gateway-endpoint", m["alias"], [entry("bob", "CAN_QUERY")])
    gq = lambda h, o: R(h, POST, f"/api/gateway/models/{o['id']}/query", json={"messages": [{"role": "user", "content": "hi"}]})  # noqa: E731
    check("query gate, gateway: a Viewer with no grant on the alias is refused by the gate", gated(gq(vic, ga)), detail_of(gq(vic, ga)))
    put_acl(H["owner"], "gateway-endpoint", ga["alias"], [entry("bob", "CAN_QUERY"), entry("vic", "CAN_VIEW")])
    check("query gate, gateway: CAN_VIEW does not open Query", gated(gq(vic, ga)), detail_of(gq(vic, ga)))
    put_acl(H["owner"], "gateway-endpoint", ga["alias"], [entry("bob", "CAN_QUERY"), entry("vic", "CAN_QUERY")])
    r = gq(vic, ga)
    check("query gate, gateway: CAN_QUERY passes the gate (no AI gateway process here: 502, never 403)", r.status_code == 502 and "no AI gateway" in r.text, detail_of(r))
    check("query gate, gateway: CAN_QUERY on A is no grant on B", gated(gq(vic, gb)), detail_of(gq(vic, gb)))
    others = [R(vic, PATCH, f"/api/gateway/models/{ga['id']}", json={"description": "x"}), R(vic, DELETE, f"/api/gateway/models/{ga['id']}"), R(vic, POST, f"/api/gateway/models/{ga['id']}/test"),
              R(vic, PUT, f"/api/gateway/models/{ga['id']}/rate-limits", json={}), R(vic, POST, "/api/gateway/keys", json={"name": "vic key"})]
    check("query gate, gateway: CAN_QUERY lets a Viewer change nothing of the gateway", all(x.status_code == 403 for x in others), "; ".join(detail_of(x) for x in others if x.status_code != 403))
    scoped = token(WHO["vic"]["p"], scopes=["ml.read"])
    check("query gate, gateway: a token without gateway.query fails closed (403 token_scope)", (r := gq(scoped, ga)).status_code == 403 and body_of(r).get("code") == "token_scope", detail_of(r))

    # Playground: chat with the endpoints the person may query
    conv_in = lambda model: {"config": {"panels": [{"model": model}]}}  # noqa: E731
    check("query gate, playground: a Viewer who may query no endpoint is refused by the gate", gated(R(wes_h, POST, "/api/playground/conversations", json=conv_in(ga["alias"]))))
    r = R(vic, POST, "/api/playground/conversations", json=conv_in(ga["alias"]))
    check("query gate, playground: a Viewer with CAN_QUERY on the endpoint starts a chat", r.status_code == 201, detail_of(r))
    conv = r.json()["id"] if r.status_code == 201 else ""
    sent = R(vic, POST, f"/api/playground/conversations/{conv}/send", json={"config": {"panels": [{"model": ga["alias"]}]}, "runs": [{"panel": 0, "content": "hello"}]})
    check("query gate, playground: and sends a message (the stream answers; the model is not reachable here, which it says in the stream)", sent.status_code == 200 and "data: " in sent.text, detail_of(sent))
    r = R(vic, POST, "/api/playground/conversations", json=conv_in(gb["alias"]))
    check("query gate, playground: a chat with an endpoint the person may not query is refused by the route (404 like a missing one)", r.status_code == 404, detail_of(r))
    r = R(vic, POST, "/api/playground/conversations", json={"config": {"panels": [{"model": ga["alias"]}, {"model": gb["alias"]}]}})
    check("query gate, playground: one panel with a model that is not queryable refuses the whole chat", r.status_code == 404, detail_of(r))
    r = R(vic, POST, f"/api/playground/conversations/{conv}/send", json={"config": {"panels": [{"model": gb["alias"]}]}, "runs": [{"panel": 0, "content": "hello"}]})
    check("query gate, playground: sending to another endpoint in an own chat is refused too", r.status_code == 404, detail_of(r))
    check("query gate, playground: the model list offers only the endpoints the person may query", [m["alias"] for m in R(vic, GET, "/api/playground/models").json()["items"]] == [ga["alias"]])
    check("query gate, playground: another person's chat is not reachable (404)", R(H["bob"], POST, f"/api/playground/conversations/{conv}/send", json={"config": {"panels": [{"model": ga["alias"]}]}, "runs": [{"panel": 0, "content": "x"}]}).status_code == 404)
    check("query gate, playground: the Viewer deletes their own chat", R(vic, DELETE, f"/api/playground/conversations/{conv}").status_code in (200, 204))
    scoped = token(WHO["vic"]["p"], scopes=["ml.read"])
    check("query gate, playground: a token without ai.query fails closed (403 token_scope)", (r := R(scoped, POST, "/api/playground/conversations", json=conv_in(ga["alias"]))).status_code == 403 and body_of(r).get("code") == "token_scope", detail_of(r))

    # Vyx: CAN_RUN asks, and an answer never changes data for a read-only role
    vfam = vyx_family()
    sa, sb = make_checked(vfam), make_checked(vfam, tag="other")
    for sp in (sa, sb):
        put_acl(H["alice"], "vyx-space", sp["id"], [entry("bob", "CAN_RUN")])
    ask = lambda h, o: R(h, POST, f"/api/vyx/spaces/{o['id']}/chat", json={"question": "how many rows?"})  # noqa: E731
    check("query gate, vyx: a Viewer with no grant on the space is refused by the gate", gated(ask(vic, sa)), detail_of(ask(vic, sa)))
    put_acl(H["alice"], "vyx-space", sa["id"], [entry("bob", "CAN_RUN"), entry("vic", "CAN_VIEW")])
    check("query gate, vyx: CAN_VIEW does not open the chat", gated(ask(vic, sa)), detail_of(ask(vic, sa)))
    put_acl(H["alice"], "vyx-space", sa["id"], [entry("bob", "CAN_RUN"), entry("vic", "CAN_RUN")])
    r = ask(vic, sa)
    check("query gate, vyx: CAN_RUN asks (the stream opens with the conversation)", r.status_code == 200 and first_event(r).get("type") == "conversation", detail_of(r))
    check("query gate, vyx: CAN_RUN on one space is no grant on another", gated(ask(vic, sb)), detail_of(ask(vic, sb)))
    cid = first_event(r)["conversation"]["id"] if r.status_code == 200 else ""
    stopped = R(vic, POST, f"/api/vyx/conversations/{cid}/stop")
    check("query gate, vyx: the Viewer stops their own answer", stopped.status_code == 200, detail_of(stopped))
    check("query gate, vyx: another person's conversation cannot be stopped", R(H["bob"], POST, f"/api/vyx/conversations/{cid}/stop").status_code in REFUSED)
    shut = [R(vic, POST, f"/api/vyx/spaces/{sa['id']}/run", json={"sql": "select * from mlowner.src"}), R(vic, POST, f"/api/vyx/spaces/{sa['id']}/clone"),
            R(vic, PATCH, f"/api/vyx/spaces/{sa['id']}", json={"description": "x"}), R(vic, POST, f"/api/vyx/spaces/{sa['id']}/examples", json={"question": "q", "sql": "select 1"})]
    check("query gate, vyx: CAN_RUN lets a read-only role run typed SQL, clone or change nothing", all(x.status_code == 403 for x in shut), "; ".join(detail_of(x) for x in shut if x.status_code != 403))
    seen: list[bool] = []

    async def answer(space, conversation_id, question):
        seen.append(space["allow_writes"])
        yield {"type": "done"}

    R(H["alice"], PATCH, f"/api/vyx/spaces/{sa['id']}", json={"allow_writes": True})
    put_acl(H["alice"], "vyx-space", sa["id"], [entry("alice", "CAN_MANAGE"), entry("vic", "CAN_RUN")])
    with mock.patch.object(vyx_router.vyx_pipeline, "answer", answer):
        ask(vic, sa)
        ask(H["alice"], sa)
    check("query gate, vyx: a space that allows writes is read-only for a read-only role (the Editor's answer may write)", seen == [False, True], str(seen))
    scoped = token(WHO["vic"]["p"], scopes=["ai.read"])
    check("query gate, vyx: a token without ai.query fails closed (403 token_scope)", (r := ask(scoped, sa)).status_code == 403 and body_of(r).get("code") == "token_scope", detail_of(r))
    check("query gate, the allow-list is the one place that lets a read-only role post: nothing else of /api/serving, /api/gateway, /api/playground, /api/vyx or /api/workspace opens",
          all(gated(R(wes_h, m, p, json={})) or R(wes_h, m, p, json={}).status_code in (404, 405, 422) for m, p in (
              (POST, "/api/serving"), (POST, "/api/gateway/models"), (POST, "/api/gateway/providers"), (POST, "/api/vyx/spaces"), (POST, "/api/workspace/notebooks/run-child"),
              (PUT, "/api/workspace/nodes/x/content"), (POST, "/api/workspace/notebooks/x/run"), (POST, "/api/playground/conversations/x/panels/0"))))



if __name__ == "__main__":
    started = time.time()
    code = main()
    print(f"\n{len(failures)} failed, {len(skips)} skipped in {time.time() - started:.0f}s" if failures else f"\nall checks passed ({len(skips)} skipped) in {time.time() - started:.0f}s")
    for s in skips:
        print(f"  skipped: {s}")
    sys.stdout.flush()
    shutil.rmtree(HOME, ignore_errors=True)
    os._exit(code)  # worker threads of the app may outlive the checks
