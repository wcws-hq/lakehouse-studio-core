#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for promoting access between two environments (`role_assignments`). Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_rbac_promotion.py                 # starts its own isolated launcher (sign-in on, throwaway LAKEHOUSE_HOME, free ports)
    uv run python scripts/check_rbac_promotion.py --url http://127.0.0.1:8792   # an ISOLATED launcher started with LAKEHOUSE_AUTH=enabled on a fresh data root

It builds a real two-environment installation (`dev` and `prod`, each its own API process) and runs the whole life of a promotion against it: preview (the diff, and what is left
out with the reason), who may even read or change role assignments, mapping rules that must not move a grant, apply (exact rows, audit, effective access through /api/rbac/explain),
a promotion that must not elevate beyond the promoting person, re-apply (idempotent), an expiry change, rollback (the target returns to its exact previous state), crafted imports
that try to carry administrative, protected or unknown things, and a rollback that must refuse an assignment whose role became administrative after it was promoted.
"""
import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parents[1]
ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "Promo-Check-Passw0rd!x1"
failures: list[str] = []
passed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed
    if ok:
        passed += 1
    else:
        failures.append(name)
        print(f"FAIL  {name} {detail}")


# ------------------------------------------------------------------------------------------------------------------------------ launcher


def _free_block(count: int) -> int:
    """A base port whose next `count` ports are all free."""
    for _ in range(200):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            base = s.getsockname()[1]
        if base + count >= 65000:
            continue
        socks = []
        try:
            for p in range(base, base + count):
                t = socket.socket()
                t.bind(("127.0.0.1", p))
                socks.append(t)
            return base
        except OSError:
            continue
        finally:
            for t in socks:
                t.close()
    raise RuntimeError("no free port block")


class Launcher:
    """An isolated launcher on a fresh data root; the real thing, one API process per environment."""

    def __init__(self, port: int | None = None, base_port: int | None = None) -> None:
        self.home = tempfile.mkdtemp(prefix="lh-promo-")
        self.proxy = port or _free_block(1)
        self.base = base_port or _free_block(12)
        env = {k: v for k, v in os.environ.items() if not k.startswith("LAKEHOUSE_")}
        env.update({"LAKEHOUSE_HOME": self.home, "LAKEHOUSE_AUTH": "enabled"})
        self.log = open(Path(self.home) / "launcher.log", "wb")
        self.proc = subprocess.Popen([sys.executable, "-m", "app.env.launcher", "--port", str(self.proxy), "--instance-base-port", str(self.base)], cwd=BACKEND, env=env,
                                     stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)
        self.url = f"http://127.0.0.1:{self.proxy}"
        for _ in range(120):
            try:
                if httpx.get(self.url + "/api/health", timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            if self.proc.poll() is not None:
                raise RuntimeError("the launcher exited: " + (Path(self.home) / "launcher.log").read_text()[-800:])
            time.sleep(0.5)
        raise RuntimeError("the launcher did not come up")

    def stop(self) -> None:
        try:
            os.killpg(self.proc.pid, signal.SIGINT)
            self.proc.wait(timeout=30)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.log.close()
        shutil.rmtree(self.home, ignore_errors=True)


# ------------------------------------------------------------------------------------------------------------------------------ client


class Person:
    def __init__(self, url: str, name: str) -> None:
        self.name, self.client = name, httpx.Client(base_url=url, timeout=120)
        r = self.client.post("/api/auth/login", headers=ORIGIN, json={"username": name, "password": PASSWORD})
        assert r.status_code == 200, f"login {name}: {r.status_code} {r.text[:200]}"
        self.id = self.call("GET", "/api/settings/whoami").json()["id"]

    def call(self, method: str, path: str, ws: str | None = None, **kw) -> httpx.Response:
        headers = {**ORIGIN, **kw.pop("headers", {}), **({"X-Lakehouse-Env": ws} if ws else {})}
        return self.client.request(method, path, headers=headers, **kw)

    def ok(self, method: str, path: str, ws: str | None = None, **kw):
        r = self.call(method, path, ws, **kw)
        assert r.status_code in (200, 201), f"{method} {path}: {r.status_code} {r.text[:400]}"
        return r.json()


def run(url: str) -> None:
    anon = httpx.Client(base_url=url, timeout=60)
    r = anon.post("/api/auth/setup", headers=ORIGIN, json={"email": "owner@example.com", "display_name": "Owner", "password": PASSWORD})
    check("setup: the first owner is created", r.status_code == 200, r.text[:200])
    owner_name = anon.get("/api/settings/whoami").json()["username"]
    O = Person(url, owner_name)
    r = O.call("POST", "/api/account/workspaces", json={"name": "Prod", "slug": "prod"})
    check("setup: a second environment (prod) is created", r.status_code == 201, r.text[:200])
    for _ in range(90):
        envs = {e["slug"]: e["status"] for e in O.ok("GET", "/api/environments")["items"]}
        if envs.get("dev") == "running" and envs.get("prod") == "running":
            break
        time.sleep(2)
    check("setup: dev and prod both run their own API process", envs.get("dev") == "running" and envs.get("prod") == "running", str(envs))

    # ---------------------------------------------------------------------------------------------------------------------- people, roles, assignments
    ids: dict[str, str] = {}

    def user(name: str) -> str:
        ids[name] = O.ok("POST", "/api/account/users", json={"username": f"{name}@example.com", "display_name": name, "password": PASSWORD})["id"]
        return ids[name]

    for n in ("alice", "bob", "carol", "dave", "erin", "vera", "wadmin", "pam", "quin", "drew"):
        user(n)
    ids["etl-bot"] = O.ok("POST", "/api/account/service-principals", json={"username": "etl-bot", "display_name": "etl-bot"})["id"]
    ids["analysts"] = O.ok("POST", "/api/settings/groups", json={"name": "analysts", "description": ""})["id"]
    O.ok("POST", f"/api/rbac/groups/{ids['analysts']}/members", json={"add": [ids["bob"]]})
    R = {r["name"]: r["id"] for r in O.ok("GET", "/api/rbac/roles")}

    def role(name: str, permissions: list[str]) -> None:
        R[name] = O.ok("POST", "/api/rbac/roles", json={"name": name, "description": name, "permissions": permissions})["id"]

    role("Report Reader", ["catalog.read", "metrics.read"])
    role("Pipeline Operator", ["code.execute", "warehouses.use"])
    role("Access Janitor", ["identity.manage", "catalog.read"])  # a custom role that can administer access
    role("Table Editor", ["catalog.write"])
    role("Prod Access Manager", ["identity.manage"])
    role("Drift Role", ["catalog.read"])
    O.ok("PATCH", f"/api/rbac/roles/{R['Report Reader']}", json={"permissions": ["catalog.read", "metrics.read", "sql.execute"], "note": "v2"})

    def assign(who: str, role_name: str, scope: str = "workspace", ws: str | None = "dev", **extra) -> dict:
        return O.ok("POST", "/api/rbac/assignments", json={"principal_id": ids[who], "role_id": R[role_name], "scope_type": scope, "scope_id": ws if scope == "workspace" else None, **extra})

    d1 = assign("alice", "Report Reader", days=30)
    assign("analysts", "Pipeline Operator")
    assign("etl-bot", "Pipeline Operator")
    assign("bob", "Report Reader", effect="deny")
    assign("carol", "Access Janitor")                      # administrative (custom role)
    assign("dave", "Admin")                                # administrative (system role)
    assign("quin", "Access Janitor", effect="deny")        # administrative, deny
    assign("vera", "Table Editor")
    assign("wadmin", "Admin")                              # a workspace-only administrator of dev ...
    assign("wadmin", "Admin", ws="prod")                   # ... and of prod
    assign("wadmin", "Report Reader", effect="deny")       # a deny aimed at an administrator
    assign("pam", "Prod Access Manager")                   # pam manages access in dev and prod, holds nothing else there
    assign("pam", "Prod Access Manager", ws="prod")
    assign("erin", "Report Reader", scope="account")       # account scope
    assign("pam", "Table Editor", scope="account")         # pam may write (the coarse gate), and holds catalog.write everywhere
    assign("quin", "Table Editor", scope="account")        # quin may write but manages no access anywhere
    assign("alice", "Report Reader", ws="prod", days=10)   # prod already has alice, with a shorter expiry
    assign("carol", "Viewer", ws="prod")                   # prod only: a promotion never removes it
    assign("vera", "Viewer", ws="prod")
    assign("vera", "Viewer")                               # the same in dev: promotion finds it already there

    def dump(scope: str, ws: str | None = None) -> dict[str, tuple]:
        rows = O.ok("GET", "/api/rbac/assignments", params={"scope_type": scope, **({"scope_id": ws} if ws else {})})
        return {a["id"]: (a["principal_name"], a["role_name"], a["effect"], a["expires_at"], a["source"], a["created_by"], a["created_at"], a["note"]) for a in rows}

    def names(rows: dict[str, tuple]) -> set[tuple]:
        return {(v[0], v[1], v[2]) for v in rows.values()}

    def explain(who: str, permission: str, ws: str) -> bool:
        return O.ok("GET", "/api/rbac/explain", params={"principal_id": ids[who], "permission": permission, "workspace": ws})["allowed"]

    def audit(ws: str) -> list[dict]:
        return O.ok("GET", "/api/settings/audit", ws, params={"limit": 500})["items"]

    dev0, prod0, acct0 = dump("workspace", "dev"), dump("workspace", "prod"), dump("account")
    PROMO = {"source": "dev", "target": "prod", "kinds": ["role_assignments"]}
    alice_dev_expiry = d1["expires_at"]
    alice_prod_expiry = next(v[3] for v in prod0.values() if v[0] == "alice@example.com")

    # ---------------------------------------------------------------------------------------------------------------------- roles are account-wide
    kinds = [k["id"] for k in O.ok("GET", "/api/environments/promotions/kinds")["items"]]
    check("kinds: role assignments can be promoted, roles are not an asset (the registry is account-wide)", "role_assignments" in kinds and "roles" not in kinds, str(kinds))
    r = O.call("POST", "/api/environments/promotions/preview", json={**PROMO, "kinds": ["roles"]})
    check("kinds: asking for the retired kind `roles` is a 422, not a silent no-op", r.status_code == 422, f"{r.status_code} {r.text[:120]}")
    in_dev, in_prod = {x["name"]: x for x in O.ok("GET", "/api/rbac/roles", "dev")}, {x["name"]: x for x in O.ok("GET", "/api/rbac/roles", "prod")}
    custom = ("Report Reader", "Pipeline Operator", "Access Janitor", "Table Editor", "Prod Access Manager", "Drift Role")
    check("roles: every custom role has the same id and permissions in dev and prod", all(in_dev[n]["id"] == in_prod[n]["id"] and in_dev[n]["permissions"] == in_prod[n]["permissions"] for n in custom))
    v_dev, v_prod = O.ok("GET", f"/api/rbac/roles/{R['Report Reader']}/versions", "dev"), O.ok("GET", f"/api/rbac/roles/{R['Report Reader']}/versions", "prod")
    check("roles: the v1 to v2 edit is visible in prod as the same two versions", v_dev == v_prod and len(v_prod) == 2 and sorted(in_prod["Report Reader"]["permissions"]) == ["catalog.read", "metrics.read", "sql.execute"], str(v_prod)[:200])
    for name in ("Admin", "Owner", "Report Reader"):
        r = O.call("POST", "/api/rbac/roles", json={"name": name, "description": "x", "permissions": ["catalog.read"]})
        check(f"collision: creating a role named '{name}' is refused", r.status_code == 409, f"{r.status_code} {r.text[:120]}")
    r = O.call("PATCH", f"/api/rbac/roles/{in_prod['Admin']['id']}", json={"permissions": ["catalog.read"]})
    check("collision: a protected role cannot be edited", r.status_code in (400, 403, 409, 422), f"{r.status_code} {r.text[:120]}")
    after = {x["name"]: x for x in O.ok("GET", "/api/rbac/roles", "prod")}
    check("collision: Admin and Report Reader are exactly as before", after["Admin"]["permissions"] == in_prod["Admin"]["permissions"] and after["Report Reader"]["permissions"] == in_prod["Report Reader"]["permissions"])

    # ---------------------------------------------------------------------------------------------------------------------- preview: the diff and what is left out
    pv = O.ok("POST", "/api/environments/promotions/preview", json=PROMO)
    got = {(i["name"], i["status"]) for i in pv["items"]}
    want = {("group:analysts | Pipeline Operator | allow", "new"), ("service_principal:etl-bot | Pipeline Operator | allow", "new"), ("user:bob@example.com | Report Reader | deny", "new"),
            ("user:vera@example.com | Table Editor | allow", "new"), ("user:wadmin@example.com | Report Reader | deny", "new"), ("user:alice@example.com | Report Reader | allow", "changed"),
            ("user:vera@example.com | Viewer | allow", "unchanged")}
    check("preview: lists exactly the promotable assignments with new / changed / unchanged", got == want, f"extra={sorted(got - want)} missing={sorted(want - got)}")
    check("preview: counts match (5 new, 1 changed, 1 unchanged)", pv["counts"] == {"new": 5, "changed": 1, "unchanged": 1}, str(pv["counts"]))
    alice_item = next(i for i in pv["items"] if i["name"].startswith("user:alice"))
    check("preview: the changed assignment shows the prod expiry before and the dev expiry after", alice_item["before"]["expires_at"] == alice_prod_expiry and alice_item["after"]["expires_at"] == alice_dev_expiry)
    ex = {e["name"]: e["reason"] for e in pv["excluded"]}
    for who, role_name, effect in (("carol", "Access Janitor", "allow"), ("dave", "Admin", "allow"), ("quin", "Access Janitor", "deny"), ("wadmin", "Admin", "allow"), ("pam", "Prod Access Manager", "allow")):
        reason = ex.get(f"user:{who}@example.com | {role_name} | {effect}", "")
        check(f"preview: the administrative assignment {who} / {role_name} / {effect} is not promoted, with the reason", "identity.manage" in reason or "admin.manage" in reason, reason[:100])
    n_account = len([a for a in O.ok("GET", "/api/rbac/assignments", params={"scope_type": "account", "include_expired": "false"})])
    acct_line = next((k for k in ex if "account scope assignment" in k), "")
    check("preview: account scope assignments are not promoted and one line says why", acct_line.startswith(str(n_account)) and "every environment" in ex.get(acct_line, ""), acct_line)
    check("preview: nothing excluded is also an item", not {i["name"] for i in pv["items"]} & set(ex))
    check("preview writes nothing", dump("workspace", "prod") == prod0 and dump("workspace", "dev") == dev0 and dump("account") == acct0)

    # ---------------------------------------------------------------------------------------------------------------------- who may read and change assignments
    P = {n: Person(url, f"{n}@example.com") for n in ("vera", "quin", "pam", "wadmin", "dave")}
    r = P["quin"].call("POST", "/api/environments/promotions/preview", json=PROMO)
    check("gate: a writer who does not manage access cannot preview role assignments (403 identity.manage)", r.status_code == 403 and "identity.manage" in r.text, f"{r.status_code} {r.text[:160]}")
    r = P["quin"].call("POST", "/api/environments/promotions/preview", json={**PROMO, "kinds": ["queries"]})
    check("gate: the same person can still preview other kinds", r.status_code == 200, f"{r.status_code} {r.text[:160]}")
    r = P["quin"].call("POST", "/api/environment/assets/export", "dev", json={"kinds": ["role_assignments"]})
    check("gate: reading the assignments straight from the environment is refused the same way", r.status_code == 403, f"{r.status_code} {r.text[:120]}")
    r = P["vera"].call("POST", "/api/environments/promotions/preview", json=PROMO)
    check("gate: a read-only person cannot preview or promote", r.status_code == 403, f"{r.status_code}")
    r = P["vera"].call("GET", "/api/environment/assets", "dev", params={"kinds": "role_assignments"})
    check("gate: a read-only person cannot list assignment hashes either", r.status_code == 403, f"{r.status_code}")
    r = P["wadmin"].call("POST", "/api/environments/promotions/preview", json=PROMO)
    check("gate: a workspace-only administrator (no account roles) can preview", r.status_code == 200, f"{r.status_code} {r.text[:160]}")
    desc = O.ok("GET", "/api/environments/dev")["description"]
    r = P["wadmin"].call("PATCH", "/api/environments/dev", json={"description": "changed by a workspace admin"})
    check("gate: a workspace-only administrator can change the settings of their environment", r.status_code == 200, f"{r.status_code} {r.text[:160]}")
    O.ok("PATCH", "/api/environments/dev", json={"description": desc})
    r = P["dave"].call("POST", "/api/environments/promotions/preview", json=PROMO)
    check("gate: an administrator of dev only cannot compare against prod (no write role there)", r.status_code == 403, f"{r.status_code} {r.text[:160]}")

    # ---------------------------------------------------------------------------------------------------------------------- mapping never moves a grant
    mapped = O.ok("POST", "/api/environments/promotions/preview", json={**PROMO, "mapping": {"text": [{"find": "alice", "replace": "erin"}, {"find": "Reader", "replace": "Admin"}, {"find": "dev", "replace": "prod"}],
                                                                                              "schema": {"dev": "prod"}}})
    check("mapping: text and name rules do not rewrite who gets which role", {(i["name"], i["status"]) for i in mapped["items"]} == want and [i["after"] for i in mapped["items"]] == [i["after"] for i in pv["items"]])

    # ---------------------------------------------------------------------------------------------------------------------- elevation: pam may not give what pam does not hold
    ap = P["pam"].ok("POST", "/api/environments/promotions", json={**PROMO, "selected": [{"kind": "role_assignments", "name": "group:analysts | Pipeline Operator | allow"}], "note": "no elevation"})
    bad = ap["results"][0]
    check("elevation: pam cannot promote a role with permissions pam does not hold in prod", ap["status"] == "failed" and bad["status"] == "failed" and "do not hold code.execute" in (bad["error"] or ""), str(bad)[:200])
    check("elevation: nothing was written to prod", dump("workspace", "prod") == prod0)
    ap = P["pam"].ok("POST", "/api/environments/promotions", json={**PROMO, "selected": [{"kind": "role_assignments", "name": "user:vera@example.com | Table Editor | allow"}], "note": "pam holds catalog.write"})
    check("elevation: pam can promote what pam holds (catalog.write)", ap["status"] == "applied" and ap["counts"]["created"] == 1, str(ap)[:200])
    rows = {k: v for k, v in dump("workspace", "prod").items() if k not in prod0}
    check("elevation: the new row is vera / Table Editor, written as config by pam", [(v[0], v[1], v[4], v[5]) for v in rows.values()] == [("vera@example.com", "Table Editor", "config", "pam@example.com")], str(rows))
    rb = P["pam"].ok("POST", f"/api/environments/promotions/{ap['id']}/rollback", json={})
    check("elevation: pam can roll back what pam promoted, and prod is exactly as before", rb["status"] == "rolled_back" and dump("workspace", "prod") == prod0, str(rb)[:200])

    # ---------------------------------------------------------------------------------------------------------------------- apply
    p1 = O.ok("POST", "/api/environments/promotions", json={**PROMO, "note": "check: first promotion"})
    check("apply: 5 created, 1 updated, none failed", p1["status"] == "applied" and p1["counts"] == {"created": 5, "updated": 1, "unchanged": 1, "failed": 0}, str(p1["counts"]) + str(p1["status"]))
    prod1 = dump("workspace", "prod")
    new_rows = {k: v for k, v in prod1.items() if k not in prod0}
    check("apply: prod gained exactly the 5 new assignments", names(new_rows) == {("analysts", "Pipeline Operator", "allow"), ("etl-bot", "Pipeline Operator", "allow"), ("bob@example.com", "Report Reader", "deny"),
                                                                                    ("vera@example.com", "Table Editor", "allow"), ("wadmin@example.com", "Report Reader", "deny")}, str(names(new_rows)))
    check("apply: the new rows carry the source `config` and the promoting person", all(v[4] == "config" and v[5] == owner_name for v in new_rows.values()))
    alice_prod = next(v for v in prod1.values() if v[0] == "alice@example.com")
    check("apply: alice's prod expiry now equals dev's (was shorter)", alice_prod[3] == alice_dev_expiry != alice_prod_expiry, f"{alice_prod[3]} vs {alice_dev_expiry}")
    check("apply: everything that was in prod before is still there", all(k in prod1 for k in prod0) and all(prod1[k] == prod0[k] for k in prod0 if prod0[k][0] != "alice@example.com"))
    check("apply: no administrative assignment reached prod", not {v[1] for v in new_rows.values()} & {"Admin", "Access Janitor", "Prod Access Manager"} and len([v for v in prod1.values() if v[1] == "Admin"]) == 1)
    check("apply: no account scope assignment was created or changed, dev is untouched", dump("account") == acct0 and dump("workspace", "dev") == dev0)
    prod_audit, dev_audit = audit("prod"), audit("dev")
    check("audit: prod records the 5 assignment.create by the promoter and the expiry update", sum(1 for a in prod_audit if a["action"] == "assignment.create" and a["actor"] == owner_name and a["details"].get("scope") == "workspace:prod") >= 5
          and any(a["action"] == "assignment.update" and a["target_name"] == "alice@example.com" for a in prod_audit))
    check("audit: promotion.apply is written to both environments and the control audit", any(a["action"] == "promotion.apply" and a["details"].get("promotion") == p1["id"] for a in prod_audit)
          and any(a["action"] == "promotion.apply" and a["details"].get("promotion") == p1["id"] for a in dev_audit)
          and any(a["action"] == "promotion.apply" and a["details"].get("promotion") == p1["id"] for a in O.ok("GET", "/api/environments/audit", params={"slug": "prod", "limit": 200})["items"]))
    # effective access in prod
    check("explain: alice holds catalog.read and sql.execute in prod (Report Reader v2)", explain("alice", "catalog.read", "prod") and explain("alice", "sql.execute", "prod"))
    check("explain: bob is denied Report Reader in prod but still runs code through the group", not explain("bob", "catalog.read", "prod") and not explain("bob", "sql.execute", "prod") and explain("bob", "code.execute", "prod"))
    check("explain: the service principal runs code in prod and reads nothing", explain("etl-bot", "code.execute", "prod") and not explain("etl-bot", "catalog.read", "prod"))
    check("explain: vera writes the catalog in prod", explain("vera", "catalog.write", "prod"))
    check("explain: carol administers access in dev, not in prod (the administrative assignment stayed behind)", explain("carol", "identity.manage", "dev") and not explain("carol", "identity.manage", "prod"))
    check("explain: dave is an administrator of dev, not of prod", explain("dave", "admin.manage", "dev") and not explain("dave", "admin.manage", "prod"))
    check("explain: erin's account scope role works in both without any promotion", explain("erin", "catalog.read", "dev") and explain("erin", "catalog.read", "prod"))
    check("explain: the promoted deny does not take administration away from the prod administrator", explain("wadmin", "admin.manage", "prod"))
    check("explain: the owner still administers prod", O.ok("GET", "/api/rbac/explain", params={"principal_id": O.id, "permission": "admin.manage", "workspace": "prod"})["allowed"])

    # ---------------------------------------------------------------------------------------------------------------------- idempotent re-apply, expiry change
    p2 = O.ok("POST", "/api/environments/promotions", json={**PROMO, "note": "check: again"})
    check("re-apply: nothing created, updated or failed, prod unchanged", p2["counts"] == {"created": 0, "updated": 0, "unchanged": 7, "failed": 0} and dump("workspace", "prod") == prod1, str(p2["counts"]))
    O.ok("PATCH", f"/api/rbac/assignments/{d1['id']}", json={"days": 60})
    dev1 = dump("workspace", "dev")
    dev_expiry2 = next(v[3] for v in dev1.values() if v[0] == "alice@example.com")
    pv2 = O.ok("POST", "/api/environments/promotions/preview", json=PROMO)
    check("expiry: the preview shows only alice as changed", {i["name"] for i in pv2["items"] if i["status"] == "changed"} == {"user:alice@example.com | Report Reader | allow"} and pv2["counts"]["new"] == 0, str(pv2["counts"]))
    p3 = O.ok("POST", "/api/environments/promotions", json={**PROMO, "note": "check: new expiry"})
    prod3 = dump("workspace", "prod")
    check("expiry: applying it updates prod's expiry to dev's new value", p3["counts"]["updated"] == 1 and next(v[3] for v in prod3.values() if v[0] == "alice@example.com") == dev_expiry2 != alice_dev_expiry, str(p3["counts"]))
    rb3 = O.ok("POST", f"/api/environments/promotions/{p3['id']}/rollback", json={})
    check("expiry: rolling that back puts the previous expiry back", rb3["status"] == "rolled_back" and dump("workspace", "prod") == prod1, str(rb3)[:200])

    # ---------------------------------------------------------------------------------------------------------------------- crafted imports into prod: administrative, protected, unknown
    def craft(principal: str, kind: str, role_name: str, effect: str = "allow", asset_kind: str = "role_assignments") -> dict:
        item = {"kind": asset_kind, "name": f"{kind}:{principal} | {role_name} | {effect}", "payload": {"principal": principal, "principal_kind": kind, "role": role_name, "effect": effect, "expires_at": None}}
        r = O.call("POST", "/api/environment/assets/import", "prod", json={"items": [item], "dry_run": False})
        return r.json()["items"][0] if r.status_code == 200 else {"status": f"http {r.status_code}", "error": r.text[:200]}

    for role_name in ("Admin", "Owner", "Account Admin", "Access Janitor"):
        res = craft("erin@example.com", "user", role_name)
        check(f"crafted: an assignment of {role_name} (administrative or account only) is refused", res["status"] == "failed", str(res))
    res = craft("erin@example.com", "user", "No Such Role")
    check("crafted: an unknown role is skipped, not created", res["status"] == "failed" and "does not exist" in (res["error"] or ""), str(res))
    res = craft("ghost@example.com", "user", "Report Reader")
    check("crafted: an unknown person is skipped, not created", res["status"] == "failed" and "does not exist" in (res["error"] or ""), str(res))
    res = craft("ghost-group", "group", "Report Reader")
    check("crafted: an unknown group is skipped, not created", res["status"] == "failed" and "does not exist" in (res["error"] or ""), str(res))
    r = O.call("POST", "/api/environment/assets/import", "prod", json={"items": [{"kind": "roles", "name": "Admin", "payload": {"description": "", "permissions": ["catalog.read"]}}], "dry_run": False})
    check("crafted: importing a role as an asset is refused (the kind does not exist)", r.status_code == 422, f"{r.status_code} {r.text[:120]}")
    check("crafted: none of it changed prod or the roles", dump("workspace", "prod") == prod1 and {x["name"]: x["permissions"] for x in O.ok("GET", "/api/rbac/roles", "prod")}["Admin"] == after["Admin"]["permissions"])

    # ---------------------------------------------------------------------------------------------------------------------- rollback of the first promotion
    rb1 = O.ok("POST", f"/api/environments/promotions/{p1['id']}/rollback", json={})
    check("rollback: the first promotion is rolled back", rb1["status"] == "rolled_back", str(rb1)[:200])
    check("rollback: prod is exactly as before the promotion (ids, sources, creators, times, expiries)", dump("workspace", "prod") == prod0)
    check("rollback: dev and account scope are untouched", dump("workspace", "dev") == dev1 and dump("account") == acct0)
    check("rollback: prod still has its own assignments that dev does not have (carol Viewer)", any(v[0] == "carol@example.com" and v[1] == "Viewer" for v in dump("workspace", "prod").values()))
    check("rollback: audited in prod and the promotion is marked", any(a["action"] == "assignment.delete" for a in audit("prod")) and any(a["action"] == "promotion.rollback" for a in audit("prod"))
          and O.ok("GET", f"/api/environments/promotions/{p1['id']}")["rolled_back_at"] is not None)
    r = O.call("POST", f"/api/environments/promotions/{p1['id']}/rollback", json={})
    check("rollback: a second rollback is refused", r.status_code == 409, f"{r.status_code}")
    check("explain: after the rollback the promoted access is gone from prod", not explain("bob", "code.execute", "prod") and not explain("etl-bot", "code.execute", "prod") and not explain("vera", "catalog.write", "prod"))
    r2 = O.call("POST", f"/api/environments/promotions/{p2['id']}/rollback", json={})
    check("rollback: the idempotent promotion changed nothing, so it has no rollback bundle", p2["rollback_available"] is False and r2.status_code == 404, f"{p2['rollback_available']} {r2.status_code}")

    # ---------------------------------------------------------------------------------------------------------------------- a promoted assignment whose role became administrative
    assign("drew", "Drift Role")
    p4 = O.ok("POST", "/api/environments/promotions", json={**PROMO, "selected": [{"kind": "role_assignments", "name": "user:drew@example.com | Drift Role | allow"}], "note": "check: drift"})
    check("drift: an ordinary assignment is promoted", p4["counts"]["created"] == 1 and not explain("drew", "identity.manage", "prod"), str(p4["counts"]))
    O.ok("PATCH", f"/api/rbac/roles/{R['Drift Role']}", json={"permissions": ["catalog.read", "identity.manage"], "note": "now administrative"})
    check("drift: the role became administrative everywhere at once (roles are account-wide)", explain("drew", "identity.manage", "prod"))
    pv4 = O.ok("POST", "/api/environments/promotions/preview", json=PROMO)
    check("drift: the preview now leaves that assignment out and says why", "user:drew@example.com | Drift Role | allow" in {e["name"] for e in pv4["excluded"]} and not any("drew" in i["name"] for i in pv4["items"]))
    rb4 = O.ok("POST", f"/api/environments/promotions/{p4['id']}/rollback", json={})
    check("drift: the rollback refuses to touch it and says so", rb4["status"] == "partial" and "can administer access now" in (rb4["results"][0]["error"] or ""), str(rb4)[:300])
    check("drift: the assignment is still in prod and the promotion is not marked rolled back", any(v[0] == "drew@example.com" for v in dump("workspace", "prod").values())
          and O.ok("GET", f"/api/environments/promotions/{p4['id']}")["rolled_back_at"] is None)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", help="base URL of an isolated launcher with sign-in on and a fresh data root; without it one is started on free ports and removed afterwards")
    ap.add_argument("--port", type=int, help="proxy port for the launcher started by this script (default: a free one)")
    ap.add_argument("--instance-base-port", type=int, help="instance base port for the launcher started by this script (default: a free block)")
    args = ap.parse_args()
    launcher = None
    try:
        if args.url is None:
            launcher = Launcher(args.port, args.instance_base_port)
        run(args.url or launcher.url)
    finally:
        if launcher is not None:
            launcher.stop()
    print(f"\n{passed} checks passed" + (f", {len(failures)} FAILED: " + "; ".join(failures) if failures else ""))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
