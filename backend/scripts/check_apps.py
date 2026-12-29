#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for hosted apps with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_apps.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME and starts real app processes. Checks that:

  access        an app is invisible (404, also through the proxy) to a person with no grant; CAN_USE opens the proxy and nothing else;
                CAN_MANAGE edits; a second delete is a 404
  deploy        a crashing app fails its deployment (400, history says failed); an app that never answers is stopped and shown as crashed;
                a second deploy while one runs is a 409; a deployment cut off by a restart is recorded as failed
  identity      the app receives X-Forwarded-User/Email/Preferred-Username of the visitor, and a header the browser sent with those names is replaced
  lifecycle     start twice is idempotent; stop ends the process; delete kills the process and removes the folder
  build         creating, starting, restarting, deploying and editing the source of an app need apps.create (Owner and Admin by default, never Editor): an Editor who owns an
                app can still stop, delete and read it; a custom role with apps.create builds without code.execute; a token needs the apps.manage scope
"""
import atexit
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-apps-", dir="/tmp")  # short: pip's package proxy listens on a unix socket in it, and socket paths are limited to about 100 characters
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.apps import manager as apps_manager  # noqa: E402
from app.auth import rbac_admin  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import apps as apps_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    token = settings_store.create_token(p["id"], creator=p, comment="apps check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]
    return p, {"Authorization": f"Bearer {token}"}


ECHO = ("import json\nfrom flask import Flask, request\napp = Flask(__name__)\n"
        "@app.route('/')\ndef r():\n    return json.dumps(dict(request.headers))\n")


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def main() -> None:
    apps_manager.STARTUP_TIMEOUT_SECONDS = 3
    apps_manager.DEPLOY_WAIT_SECONDS = 10
    settings_store.update_token_policy({"allow_admin_scopes": True})  # an Admin's all-permissions token needs this switch
    with TestClient(app, base_url="http://localhost:3000", headers={"Origin": "http://localhost:3000"}) as c:
        apps_manager.manager.startup()
        alice, ah = person("alice@example.com", "Admin")  # apps need apps.create, which only Owner and Admin hold by default
        bob, bh = person("bob@example.com", "Editor")
        carol, ch = person("carol@example.com", "Admin")

        def mk(headers: dict, name: str, code: str) -> str:
            r = c.post("/api/apps", json={"name": name, "kind": "flask"}, headers=headers)
            assert r.status_code == 201, r.text
            i = r.json()["id"]
            assert c.put(f"/api/apps/{i}/files/app.py", json={"content": code}, headers=headers).status_code == 200
            return i

        a = mk(ah, "echo", ECHO)
        check("create twice with the same name is a 409", c.post("/api/apps", json={"name": "echo", "kind": "flask"}, headers=ch).status_code == 409)
        r = c.post(f"/api/apps/{a}/deploy", headers=ah)
        check("deploy answers 200 and the app is running", r.status_code == 200 and r.json()["status"] == "running")
        pid = r.json()["pid"]
        check("deploy history has one succeeded entry", [d["status"] for d in c.get(f"/api/apps/{a}/deployments", headers=ah).json()["items"]] == ["succeeded"])
        check("start on a running app is idempotent (same pid)", c.post(f"/api/apps/{a}/start", headers=ah).json()["pid"] == pid)

        # access
        check("no grant: get is 404", c.get(f"/api/apps/{a}", headers=bh).status_code == 404)
        check("no grant: proxy is 404 not 403", c.get(f"/api/apps/{a}/proxy/", headers=bh).status_code == 404)
        check("no grant: list is empty", c.get("/api/apps", headers=bh).json()["items"] == [])
        grant = lambda level: c.put(f"/api/ml-permissions/app/{a}", json={"entries": [{"principal_kind": "user", "principal_id": bob["id"], "level": level}]}, headers=ah)
        check("owner of the app shares CAN_USE", grant("CAN_USE").status_code == 200)
        check("CAN_USE: proxy opens", c.get(f"/api/apps/{a}/proxy/", headers=bh).status_code == 200)
        check("CAN_USE: logs are refused (404)", c.get(f"/api/apps/{a}/logs", headers=bh).status_code in (403, 404))
        check("CAN_USE: stop is refused", c.post(f"/api/apps/{a}/stop", headers=bh).status_code == 403)
        check("CAN_USE: delete is refused", c.delete(f"/api/apps/{a}", headers=bh).status_code == 403)
        check("CAN_USE: the view hides the server folder", c.get(f"/api/apps/{a}", headers=bh).json()["directory"] is None)
        check("owner of the app shares CAN_MANAGE", grant("CAN_MANAGE").status_code == 200)
        check("CAN_MANAGE: logs readable", c.get(f"/api/apps/{a}/logs", headers=bh).status_code == 200)

        # identity headers
        got = c.get(f"/api/apps/{a}/proxy/", headers={**bh, "X-Forwarded-Email": "evil@x.com", "X-Forwarded-User": "evil"}).json()
        check("app sees the visitor's email", got.get("X-Forwarded-Email") == "bob@example.com")
        check("app sees the visitor's id as X-Forwarded-User", got.get("X-Forwarded-User") == bob["id"])
        check("app sees the preferred username", got.get("X-Forwarded-Preferred-Username") == "bob@example.com")
        check("app sees X-Forwarded-Host", bool(got.get("X-Forwarded-Host")))
        check("no credentials reach the app", "Authorization" not in got and "Cookie" not in got)

        # crash, hang, concurrent deploy
        crash = mk(ah, "crash", "raise SystemExit(3)\n")
        r = c.post(f"/api/apps/{crash}/deploy", headers=ah)
        check("crashing app: deploy is 400 with the exit code", r.status_code == 400 and "code 3" in r.json()["detail"])
        check("crashing app: status crashed, deployment failed", c.get(f"/api/apps/{crash}", headers=ah).json()["status"] == "crashed"
              and c.get(f"/api/apps/{crash}/deployments", headers=ah).json()["items"][0]["status"] == "failed")
        hang = mk(ah, "hang", "import time\nprint('hi', flush=True)\ntime.sleep(1000)\n")
        results: list[int] = []
        t = threading.Thread(target=lambda: results.append(c.post(f"/api/apps/{hang}/deploy", headers=ah).status_code))
        t.start()
        time.sleep(1.0)
        check("second deploy while one runs is 409", c.post(f"/api/apps/{hang}/deploy", headers=ah).status_code == 409)
        t.join()
        view = c.get(f"/api/apps/{hang}", headers=ah).json()
        check("app that never answers: deploy 400", results == [400])
        check("app that never answers: stopped and shown crashed", view["status"] == "crashed" and view["pid"] is None)
        check("its log says why", "stopped by Lakehouse Studio" in c.get(f"/api/apps/{hang}/logs", headers=ah).json()["text"])
        dep = apps_store.add_deployment(hang, "workspace")
        apps_store.fail_interrupted_deployments()
        check("a deployment cut off by a restart is failed", [d for d in apps_store.list_deployments(hang) if d["id"] == dep["id"]][0]["status"] == "failed")

        # apps.create: a separate permission on top of the object level (CAN_MANAGE). An Editor holds code.execute and still cannot create, start, restart, deploy or edit.
        editor_role = next(r["id"] for r in settings_store.list_roles() if r["name"] == "Editor")
        denied = c.post("/api/apps", json={"name": "nope", "kind": "flask"}, headers=bh)
        why = denied.json().get("detail", "")
        check("Editor: creating an app is a 403 that names apps.create and who can grant it", denied.status_code == 403 and "apps.create" in why and "administrator" in why)
        check("Editor: ... and nothing was created", all(i["name"] != "nope" for i in c.get("/api/apps", headers=ah).json()["items"]))
        check("Editor: the app list and templates still open", c.get("/api/apps", headers=bh).status_code == 200 and c.get("/api/apps/templates", headers=bh).status_code == 200)
        erin, eh = person("erin@example.com", "Admin")
        mine = mk(eh, "mine", ECHO)
        check("Admin: creates, edits the source, deploys and the app runs", c.post(f"/api/apps/{mine}/deploy", headers=eh).json().get("status") == "running")
        settings_store.update_principal(erin["id"], "user", None, None, [editor_role], None)  # erin now holds Editor and still owns the app
        blocked = {
            "start": c.post(f"/api/apps/{mine}/start", headers=eh), "restart": c.post(f"/api/apps/{mine}/restart", headers=eh), "deploy": c.post(f"/api/apps/{mine}/deploy", headers=eh),
            "edit source": c.put(f"/api/apps/{mine}/files/app.py", json={"content": "x = 1\n"}, headers=eh), "add a file": c.put(f"/api/apps/{mine}/files/extra.py", json={"content": ""}, headers=eh),
            "delete a file": c.delete(f"/api/apps/{mine}/files/extra.py", headers=eh),
        }
        check("Editor who owns an app: start, restart, deploy and every source edit are 403 with apps.create named",
              all(r.status_code == 403 and "apps.create" in r.json()["detail"] for r in blocked.values()), str({k: r.status_code for k, r in blocked.items()}))
        check("Editor who owns an app: the source is unchanged by the refused edit", "x = 1" not in c.get(f"/api/apps/{mine}/files/app.py", headers=eh).json()["content"])
        check("Editor who owns an app: reads its logs and source", c.get(f"/api/apps/{mine}/logs", headers=eh).status_code == 200 and c.get(f"/api/apps/{mine}/files/app.py", headers=eh).status_code == 200)
        mine_pid = c.get(f"/api/apps/{mine}", headers=eh).json()["pid"]
        check("Editor who owns an app: can still stop it, twice", c.post(f"/api/apps/{mine}/stop", headers=eh).json()["status"] == "stopped" and not pid_alive(mine_pid) and c.post(f"/api/apps/{mine}/stop", headers=eh).status_code == 200)
        check("Editor who owns an app: can still delete it", c.delete(f"/api/apps/{mine}", headers=eh).status_code == 204)
        mine2 = mk(ch, "mine2", ECHO)
        grant_edit = c.put(f"/api/ml-permissions/app/{mine2}", json={"entries": [{"principal_kind": "user", "principal_id": bob["id"], "level": "CAN_MANAGE"}]}, headers=ch)
        check("Editor with CAN_MANAGE granted on someone else's app: start is still 403 for want of apps.create", grant_edit.status_code == 200 and c.post(f"/api/apps/{mine2}/start", headers=bh).status_code == 403)
        check("Editor with CAN_MANAGE: stop and logs work", c.post(f"/api/apps/{mine2}/stop", headers=bh).status_code == 200 and c.get(f"/api/apps/{mine2}/logs", headers=bh).status_code == 200)
        c.delete(f"/api/apps/{mine2}", headers=ch)
        # a custom role that holds apps.create (and not code.execute) can build; the permission, not code.execute, is what the routes ask. It also needs catalog.write: the coarse gate treats a role with no write permission as read-only.
        builder_role = rbac_admin.create_role(alice, "App builder", "Builds hosted apps", ["catalog.read", "catalog.write", "apps.create"])
        hana, hh = person("hana@example.com", "App builder")
        built = mk(hh, "hana-app", ECHO)
        check("custom role with apps.create: creates, edits and deploys (without code.execute)", c.post(f"/api/apps/{built}/deploy", headers=hh).json().get("status") == "running" and "code.execute" not in builder_role["permissions"])
        check("custom role with apps.create: restarts and stops", c.post(f"/api/apps/{built}/restart", headers=hh).status_code == 200 and c.post(f"/api/apps/{built}/stop", headers=hh).status_code == 200)
        c.delete(f"/api/apps/{built}", headers=hh)
        # tokens fail closed: the scope must carry the permission
        read_token = {"Authorization": "Bearer " + settings_store.create_token(alice["id"], creator=alice, comment="apps read", lifetime_days=1, scopes=["apps.read", "apps.use"])[1]}
        run_token = {"Authorization": "Bearer " + settings_store.create_token(alice["id"], creator=alice, comment="notebook scope", lifetime_days=1, scopes=["workspace.run"])[1]}
        manage_token = {"Authorization": "Bearer " + settings_store.create_token(alice["id"], creator=alice, comment="apps manage", lifetime_days=1, scopes=["apps.manage"])[1]}
        check("token without the apps scope: an Admin's token cannot create an app (read and use scopes, or the notebook scope)",
              c.post("/api/apps", json={"name": "tok1", "kind": "flask"}, headers=read_token).status_code == 403 and c.post("/api/apps", json={"name": "tok2", "kind": "flask"}, headers=run_token).status_code == 403)
        tokened = c.post("/api/apps", json={"name": "tok3", "kind": "flask"}, headers=manage_token)
        check("token with apps.manage: an Admin's token creates and deletes an app", tokened.status_code == 201 and c.delete(f"/api/apps/{tokened.json()['id']}", headers=manage_token).status_code == 204, tokened.text[:200])
        try:
            settings_store.create_token(bob["id"], creator=bob, comment="editor apps", lifetime_days=1, scopes=["apps.manage"])
            minted = True
        except settings_store.Invalid:
            minted = False
        check("an Editor cannot put apps.manage on a token: it needs apps.create on the role", not minted)

        # requirements.txt: installed from the wheel cache (offline mode: nothing is downloaded) before the process starts, output in the app log, a failure fails the deployment
        from app.sandbox.packages import envs as pkg_envs
        from pkgwheel import make_wheel

        fname, wheel_bytes = make_wheel("appdep", "1.0")
        check("requirements: an administrator uploads a wheel and turns on offline mode", c.post("/api/sandbox/packages/wheels", headers=ah, files={"file": (fname, wheel_bytes, "application/octet-stream")}).status_code == 200
              and c.put("/api/sandbox/packages", headers=ah, json={"offline": True}).status_code == 200)
        reqapp = mk(ah, "withreq", "import appdep\nfrom flask import Flask\napp = Flask(__name__)\n@app.route('/')\ndef r():\n    return str(appdep.VALUE)\n")
        check("requirements: requirements.txt is saved with the source", c.put(f"/api/apps/{reqapp}/files/requirements.txt", json={"content": "# deps\nappdep==1.0\n"}, headers=ah).status_code == 200)
        r = c.post(f"/api/apps/{reqapp}/deploy", headers=ah)
        check("requirements: deploy installs them and the app imports the package", r.status_code == 200 and r.json()["status"] == "running" and c.get(f"/api/apps/{reqapp}/proxy/", headers=ah).text == "142", r.text[:300])
        log = c.get(f"/api/apps/{reqapp}/logs", headers=ah).json()["text"]
        check("requirements: pip's output and the result are in the app log", "installing requirements.txt (1 package)" in log and "Successfully installed appdep-1.0" in log and "requirements.txt installed" in log, log[-400:])
        check("requirements: the running app holds its environment (the cache cannot evict it)", any(h.startswith("app-") for hs in pkg_envs._holds.values() for h in hs))
        r = c.post(f"/api/apps/{reqapp}/restart", headers=ah)
        log = c.get(f"/api/apps/{reqapp}/logs", headers=ah).json()["text"]
        check("requirements: a restart is a cache hit (no second pip run)", r.status_code == 200 and log.count("Successfully installed appdep-1.0") == 1 and "already installed" in log, log[-300:])
        c.post(f"/api/apps/{reqapp}/stop", headers=ah)
        check("requirements: stopping the app releases its environment", not any(h.startswith("app-") for hs in pkg_envs._holds.values() for h in hs))
        assert c.put(f"/api/apps/{reqapp}/files/requirements.txt", json={"content": "nosuchapp==9.9\n"}, headers=ah).status_code == 200
        r = c.post(f"/api/apps/{reqapp}/deploy", headers=ah)
        check("requirements: a requirement that cannot be installed fails the deployment with the pip reason", r.status_code == 400 and "requirements.txt could not be installed" in r.json()["detail"]
              and "Offline mode is on: nosuchapp==9.9 is not in the wheel cache" in r.json()["detail"], r.text[:300])
        check("requirements: the deployment is recorded as failed, the app is not running and the log says why", c.get(f"/api/apps/{reqapp}/deployments", headers=ah).json()["items"][0]["status"] == "failed"
              and c.get(f"/api/apps/{reqapp}", headers=ah).json()["status"] != "running" and "Offline mode is on" in c.get(f"/api/apps/{reqapp}/logs", headers=ah).json()["text"])
        assert c.put(f"/api/apps/{reqapp}/files/requirements.txt", json={"content": "appdep==1.0\n"}, headers=ah).status_code == 200
        assert c.put("/api/sandbox/packages", headers=ah, json={"mode": "block-list", "packages": ["appdep"]}).status_code == 200
        r = c.post(f"/api/apps/{reqapp}/deploy", headers=ah)
        check("requirements: a package the policy blocks fails the deployment with the administrator's sentence", r.status_code == 400 and "appdep is blocked by the package policy set by your administrator (block list)." in r.json()["detail"], r.text[:300])
        assert c.put("/api/sandbox/packages", headers=ah, json={"mode": "any", "packages": []}).status_code == 200
        c.delete(f"/api/apps/{reqapp}", headers=ah)

        # stop / delete
        check("stop ends the process", c.post(f"/api/apps/{a}/stop", headers=ah).json()["status"] == "stopped" and not pid_alive(pid))
        check("stop twice is idempotent", c.post(f"/api/apps/{a}/stop", headers=ah).status_code == 200)
        r = c.post(f"/api/apps/{a}/start", headers=ah)
        pid2, folder = r.json()["pid"], Path(r.json()["directory"])
        check("delete kills the process and removes the folder", c.delete(f"/api/apps/{a}", headers=ah).status_code == 204 and not pid_alive(pid2) and not folder.exists())
        check("second delete is 404", c.delete(f"/api/apps/{a}", headers=ah).status_code == 404)
        for i in (crash, hang):
            c.delete(f"/api/apps/{i}", headers=ah)
        apps_manager.manager.shutdown()
        atexit.unregister(apps_manager.manager.shutdown)
    shutil.rmtree(HOME, ignore_errors=True)
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    sys.exit(1 if failures else 0)


main()
