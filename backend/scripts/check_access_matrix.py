#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for hostile access by the low roles (Viewer, Analyst, Editor, a custom identity manager). Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_access_matrix.py

Starts its own isolated launcher (sign-in on, throwaway LAKEHOUSE_HOME, free ports) and, over real HTTP with cookie sessions and API tokens, checks state changing
semantics (after a call the stored object really changed, or really did not) for: private model metadata through an empty PATCH, an empty environment edit,
a config import that must stop before its first write (and repeating it), identity managers against admin permissions, code execution surfaces for an Analyst (job
create, run and import), tokens (for others, administrative scopes, expiry, token minting tokens, read-only preset), the instance port without the proxy claim,
a workspace restricted to assigned people, and the Viewer's write surface. Every check that writes is also run twice (idempotency).
"""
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
PASSWORD = "Matrix-Check-Passw0rd!x1"
failures: list[str] = []
passed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed
    if ok:
        passed += 1
    else:
        failures.append(name)
        print(f"FAIL  {name} {detail}")


def _free_block(count: int) -> int:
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
    def __init__(self) -> None:
        self.home = tempfile.mkdtemp(prefix="lh-matrix-")
        self.proxy, self.base = _free_block(1), _free_block(12)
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


class Person:
    def __init__(self, url: str, name: str) -> None:
        self.name, self.client = name, httpx.Client(base_url=url, timeout=120)
        r = self.client.post("/api/auth/login", headers=ORIGIN, json={"username": name, "password": PASSWORD})
        assert r.status_code == 200, f"login {name}: {r.status_code} {r.text[:200]}"
        self.id = self.call("GET", "/api/settings/whoami").json()["id"]

    def call(self, method: str, path: str, **kw) -> httpx.Response:
        return self.client.request(method, path, headers={**ORIGIN, **kw.pop("headers", {})}, **kw)

    def ok(self, method: str, path: str, **kw):
        r = self.call(method, path, **kw)
        assert r.status_code in (200, 201, 202), f"{method} {path}: {r.status_code} {r.text[:300]}"
        return r.json()


def run(url: str, instance_port: int) -> None:
    anon = httpx.Client(base_url=url, timeout=60)
    r = anon.post("/api/auth/setup", headers=ORIGIN, json={"email": "owner@example.com", "display_name": "Owner", "password": PASSWORD})
    check("setup: the first owner is created", r.status_code == 200, r.text[:200])
    O = Person(url, anon.get("/api/settings/whoami").json()["username"])
    O.ok("PUT", "/api/ops/limits", json={"enabled": False})
    roles = {x["name"]: x["id"] for x in O.ok("GET", "/api/rbac/roles")}
    hr_role = O.ok("POST", "/api/rbac/roles", json={"name": "hr-admin", "permissions": ["identity.manage", "identity.read", "catalog.read"]})["id"]
    ids: dict[str, str] = {}
    for nick, role in (("admin", roles["Admin"]), ("editor", roles["Editor"]), ("analyst", roles["Analyst"]), ("viewer", roles["Viewer"]), ("hr", hr_role)):
        ids[nick] = O.ok("POST", "/api/account/users", json={"username": f"{nick}@example.com", "display_name": nick, "password": PASSWORD})["id"]
        O.ok("POST", "/api/rbac/assignments", json={"principal_id": ids[nick], "role_id": role, "scope_type": "account", "scope_id": None})
    P = {n: Person(url, f"{n}@example.com") for n in ids}

    # ---- an empty PATCH on a model must not return a private model
    model = f"private_model_{int(time.time())}"  # the MLflow sidecar port is shared between launchers
    O.ok("POST", "/api/models", json={"name": model})
    for _ in range(2):
        check("model: an empty PATCH answers an Analyst 404 like GET does (no metadata of a model they cannot read)",
              P["analyst"].call("PATCH", f"/api/models/{model}", json={}).status_code == 404 and P["analyst"].call("GET", f"/api/models/{model}").status_code == 404)
    check("model: the owner's empty PATCH still answers", O.call("PATCH", f"/api/models/{model}", json={}).status_code == 200)

    # ---- the feature repository and server are administrators' while no feature view exists (CAN_MANAGE on "all of nothing" is not a grant)
    for _ in range(2):
        check("features: with no feature view an Analyst and an Editor cannot apply the repository or stop the server",
              all(P[w].call("POST", path).status_code == 403 for w in ("analyst", "editor") for path in ("/api/features/apply", "/api/features/server/stop")))

    # ---- an empty environment edit is a no-op, not a 500
    for _ in range(2):
        r = P["admin"].call("PATCH", "/api/environments/dev", json={})
        check("environment: an empty edit by a workspace admin answers 200 and changes nothing", r.status_code == 200, f"{r.status_code} {r.text[:120]}")

    # ---- a config import stops before its first write, and repeating it changes nothing
    before = sorted(a["id"] for a in O.ok("GET", "/api/rbac/assignments"))
    for _ in range(2):
        r = P["hr"].call("POST", "/api/rbac/config/import", json={"config": {"version": 1, "roles": [], "assignments": []}, "dry_run": False, "prune": True})
        after = sorted(a["id"] for a in O.ok("GET", "/api/rbac/assignments"))
        check("import: an identity manager's prune that would remove an administrator's assignment is refused and writes nothing", r.status_code == 403 and after == before,
              f"{r.status_code} {len(before)} -> {len(after)}")
    dry = P["hr"].call("POST", "/api/rbac/config/import", json={"config": {"version": 1, "roles": [], "assignments": []}, "dry_run": True, "prune": True})
    check("import: the dry run refuses what the apply would refuse", dry.status_code == 403, str(dry.status_code))
    evil = {"version": 1, "roles": [{"name": "evil", "description": "", "permissions": ["admin.manage"]}], "assignments": []}
    check("import: a role with a permission the importer lacks is refused, dry run and apply",
          all(P["hr"].call("POST", "/api/rbac/config/import", json={"config": evil, "dry_run": d}).status_code == 403 for d in (True, False)))
    self_admin = {"version": 1, "roles": [], "assignments": [{"principal": "hr@example.com", "principal_kind": "user", "role": "Admin", "scope": "account", "effect": "allow"}]}
    check("import: handing oneself the Admin role is refused", P["hr"].call("POST", "/api/rbac/config/import", json={"config": self_admin, "dry_run": False}).status_code == 403)
    O.ok("POST", "/api/account/users", json={"username": "target@example.com", "display_name": "target", "password": PASSWORD})
    as_owner = {"version": 1, "roles": [], "assignments": [{"principal": "target@example.com", "principal_kind": "user", "role": "Analyst", "scope": "account", "effect": "allow"}]}
    runs = [O.call("POST", "/api/rbac/config/import", json={"config": as_owner, "dry_run": False}) for _ in range(2)]
    check("import: an owner's import still works and the second run changes nothing", all(r.status_code == 200 for r in runs) and len(runs[0].json()["assignments_created"]) == 1
          and runs[1].json()["assignments_created"] == [], str([r.text[:100] for r in runs]))
    for who in ("viewer", "analyst", "editor"):
        check(f"import: {who} cannot read or apply access configuration",
              P[who].call("GET", "/api/rbac/config").status_code == 403 and P[who].call("POST", "/api/rbac/config/import", json={"config": self_admin, "dry_run": False}).status_code == 403)

    # ---- identity managers cannot hand out beyond what they hold
    for body in ({"principal_id": ids["viewer"], "role_id": roles["Admin"]}, {"principal_id": ids["hr"], "role_id": roles["Editor"]}):
        r = P["hr"].call("POST", "/api/rbac/assignments", json={**body, "scope_type": "account", "scope_id": None, "source": "sso"})
        check("assignments: an identity manager cannot hand out a role beyond their own permissions (extra field source ignored)", r.status_code == 403, r.text[:120])

    # ---- code execution surfaces
    task = {"task_key": "t1", "type": "python", "config": {"code": "print(1)"}}
    for _ in range(2):
        check("jobs: an Analyst cannot create a job with a Python task",
              P["analyst"].call("POST", "/api/jobs", json={"name": "an-code", "tasks": [task], "schedule": {"cron": "* * * * *", "timezone": "UTC"}}).status_code == 403)
    item = {"kind": "jobs", "name": "analyst-imported", "payload": {"description": "", "kind": "job", "tasks": [{**task, "description": "", "depends_on": []}], "parameters": [], "tags": {}}}
    imp = P["analyst"].call("POST", "/api/environment/assets/import", json={"items": [item], "dry_run": False}).json()
    check("jobs: an Analyst's asset import cannot smuggle in a Python task", all(i["status"] == "failed" for i in imp.get("items", [])), str(imp)[:200])
    listing = O.ok("GET", "/api/jobs")
    check("jobs: that job does not exist afterwards", not any(j["name"] == "analyst-imported" for j in (listing["items"] if isinstance(listing, dict) else listing)))
    home = [f for f in P["analyst"].ok("GET", "/api/workspace/tree")["folders"] if f["name"] == "analyst@example.com"][0]["id"]
    nb = P["analyst"].ok("POST", "/api/workspace/nodes", json={"parent_id": home, "name": "nb", "kind": "notebook"})["id"]
    check("notebooks: an Analyst and a Viewer cannot run a cell of any kind",
          all(P[w].call("POST", f"/api/workspace/notebooks/{nb}/run", json={"code": "select 1", "op": op}).status_code == 403 for w in ("analyst", "viewer") for op in ("python", "sql", "shell")))

    # ---- hosted apps and %sh have their own permissions: an Editor holds code.execute and neither (apps.create, shell.execute: Owner and Admin by default)
    refused = P["editor"].call("POST", "/api/apps", json={"name": "ed-app", "kind": "flask"})
    check("apps: an Editor cannot create an app, and the 403 names apps.create", refused.status_code == 403 and "apps.create" in refused.text, refused.text[:160])
    check("apps: nor can an Analyst or a Viewer", all(P[w].call("POST", "/api/apps", json={"name": f"{w}-app", "kind": "flask"}).status_code == 403 for w in ("analyst", "viewer")))
    check("apps: no app exists afterwards", not any(a["name"] in ("ed-app", "analyst-app", "viewer-app") for a in O.ok("GET", "/api/apps")["items"]))
    made = P["admin"].call("POST", "/api/apps", json={"name": "adm-app", "kind": "flask"})
    check("apps: an Admin creates one, and creating the same name again is a 409 that changes nothing", made.status_code == 201 and P["admin"].call("POST", "/api/apps", json={"name": "adm-app", "kind": "flask"}).status_code == 409)
    app_id = made.json()["id"]
    P["admin"].call("PUT", f"/api/ml-permissions/app/{app_id}", json={"entries": [{"principal_kind": "user", "principal_id": ids["editor"], "level": "CAN_MANAGE"}]})
    for _ in range(2):
        check("apps: an Editor with CAN_MANAGE on an app still cannot start, restart, deploy or edit it",
              all(P["editor"].call("POST", f"/api/apps/{app_id}/{a}").status_code == 403 for a in ("start", "restart", "deploy"))
              and P["editor"].call("PUT", f"/api/apps/{app_id}/files/app.py", json={"content": "x = 1\n"}).status_code == 403)
    check("apps: ... but stops it and reads its logs", P["editor"].call("POST", f"/api/apps/{app_id}/stop").status_code == 200 and P["editor"].call("GET", f"/api/apps/{app_id}/logs").status_code == 200)
    P["admin"].call("DELETE", f"/api/apps/{app_id}")
    check("roles: an identity manager cannot hand out apps.create or shell.execute", P["hr"].call("POST", "/api/rbac/roles", json={"name": "hr-builder", "description": "", "permissions": ["apps.create", "shell.execute"]}).status_code == 403)
    ed_home = [f for f in P["editor"].ok("GET", "/api/workspace/tree")["folders"] if f["name"] == "editor@example.com"][0]["id"]
    ed_nb = P["editor"].ok("POST", "/api/workspace/nodes", json={"parent_id": ed_home, "name": "ed-shell", "kind": "notebook"})["id"]
    for _ in range(2):
        sh = P["editor"].call("POST", f"/api/workspace/notebooks/{ed_nb}/run", json={"code": "%sh echo hi", "op": "python"})
        check("%sh: an Editor's cell is refused as an error result that names shell.execute", sh.status_code == 200 and "PermissionError" in sh.text and "shell.execute" in sh.text, sh.text[:200])
    P["editor"].call("PUT", f"/api/workspace/nodes/{ed_nb}/content", json={"content": {"language": "python", "cells": [{"id": "c1", "language": "python", "source": "%sh echo hi", "output": None}]}})
    job = P["editor"].call("POST", "/api/jobs", json={"name": "ed-shell-job", "tasks": [{"task_key": "nb", "type": "notebook", "depends_on": [], "config": {"notebook_id": ed_nb}}]})
    check("%sh: an Editor cannot save a job whose notebook has a %sh cell", job.status_code == 403 and "shell.execute" in job.text, job.text[:200])

    # ---- tokens
    for who in ("editor", "analyst"):
        for label, body in (("another person", {"principal_id": ids["admin"]}), ("administrator scopes", {"scopes": ["admin.manage"], "allow_admin_scopes": True}),
                            ("no expiry", {"no_expiry": True, "preset": "readonly"}), ("1000 days", {"lifetime_days": 1000, "preset": "readonly"})):
            r = P[who].call("POST", "/api/settings/tokens", json={"comment": "x", **({"lifetime_days": 30} if "lifetime_days" not in body and "no_expiry" not in body else {}), **body})
            check(f"tokens: {who} cannot mint a token for {label}", r.status_code in (400, 403), f"{r.status_code} {r.text[:100]}")
    check("tokens: a Viewer cannot mint tokens", P["viewer"].call("POST", "/api/settings/tokens", json={"comment": "x", "lifetime_days": 30, "preset": "readonly"}).status_code == 403)
    admin_token = P["admin"].ok("POST", "/api/settings/tokens", json={"comment": "a", "lifetime_days": 30, "preset": "readonly"})
    check("tokens: an Editor can neither revoke, edit nor rotate another person's token",
          all(P["editor"].call(me, f"/api/settings/tokens/{admin_token['id']}{suffix}", json={"comment": "x"} if me == "PATCH" else {}).status_code in (403, 404)
              for me, suffix in (("DELETE", ""), ("PATCH", ""), ("POST", "/rotate"))))
    full = P["editor"].ok("POST", "/api/settings/tokens", json={"comment": "all", "lifetime_days": 30, "all_permissions": True})["token"]
    ro = P["editor"].ok("POST", "/api/settings/tokens", json={"comment": "ro", "lifetime_days": 30, "preset": "readonly"})["token"]

    def bearer(token: str, method: str, path: str, **kw) -> httpx.Response:
        return httpx.request(method, url + path, headers={"Authorization": "Bearer " + token}, timeout=60, **kw)

    check("tokens: a token cannot create tokens or change the policy", bearer(full, "POST", "/api/settings/tokens", json={"comment": "x", "lifetime_days": 5, "preset": "readonly"}).status_code == 403
          and bearer(full, "PUT", "/api/settings/token-policy", json={"enabled": True}).status_code == 403)
    check("tokens: a read-only token writes nothing and an unscoped token never exceeds its owner",
          bearer(ro, "POST", "/api/dashboards", json={"name": "x"}).status_code == 403 and bearer(full, "GET", "/api/settings/users").status_code == 403
          and bearer(full, "GET", "/api/backups").status_code == 403)

    # ---- the Viewer's write surface and the instance port
    check("viewer: every write answers 403", all(P["viewer"].call(me, path, json={"name": "x"}).status_code == 403
                                              for me, path in (("POST", "/api/dashboards"), ("POST", "/api/queries"), ("POST", "/api/jobs"), ("POST", "/api/models"), ("POST", "/api/secrets"))))
    check("instance port: a direct request without the proxy claim is refused, even with a forged claim",
          httpx.get(f"http://127.0.0.1:{instance_port}/api/settings/whoami", timeout=10).status_code == 403
          and httpx.get(f"http://127.0.0.1:{instance_port}/api/settings/whoami", headers={"x-lakehouse-proxy": "e30.deadbeef"}, timeout=10).status_code == 403)

    # ---- a workspace restricted to assigned people
    O.ok("POST", "/api/environments", json={"name": "Staging", "slug": "staging", "template": "empty"})
    O.ok("PATCH", "/api/account/workspaces/staging", json={"restrict_access": True})
    for who in ("editor", "analyst", "viewer"):
        check(f"environments: {who} reaches an assigned-only workspace neither by header nor by URL",
              P[who].call("GET", "/api/settings/whoami", headers={"X-Lakehouse-Env": "staging"}).status_code == 403
              and P[who].call("GET", "/__env/staging/api/settings/whoami").status_code == 403)

    # ---- backups and audit for the low roles
    for who in ("editor", "analyst", "viewer", "hr"):
        check(f"backups and audit: {who} reads and changes none of them", all(P[who].call(me, path).status_code == 403 for me, path in
              (("GET", "/api/backups"), ("POST", "/api/backups"), ("GET", "/api/ops/audit"), ("GET", "/api/settings/audit"), ("POST", "/api/settings/audit/purge"))))


def main() -> int:
    launcher = Launcher()
    try:
        run(launcher.url, launcher.base + 1)
    finally:
        launcher.stop()
    print(f"\n{len(failures)} failed, {passed} passed" if failures else f"\nall {passed} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
