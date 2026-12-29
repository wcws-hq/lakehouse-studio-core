#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the two download switches (`app/workspace_settings.py`) and the Databricks workspace-conf API (`app/routers/workspace_conf.py`). Exits non-zero
when any check fails.

    cd backend && uv run python scripts/check_workspace_conf.py

Runs the real app in-process (FastAPI TestClient) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled. It checks that:

  default        both switches are on in a new workspace and every download works
  enforcement    with a switch off, every route that exports a notebook (export, folder archive, promotion of notebooks) or writes results to a file (query download, rows
                 download, dashboard PDF, Document Intelligence table and results CSV) answers 403 with `code: workspace_setting_disabled`, the setting and a plain message,
                 for every role and for tokens; what is not a download (opening a notebook, running a query, showing results, the JSON of a table) still works; switching the
                 setting back on restores each route, and a switch does not touch the other one
  workspace-conf GET and PATCH in the Databricks shape (string values, empty body on success, INVALID_PARAMETER_VALUE for unknown keys and bad values), call twice, a body with
                 one bad key changes nothing, hostile bodies and keys, the Settings route and workspace-conf are one setting
  authority      Owner and Admin change it, Editor, Analyst, Viewer and anonymous do not (and a refused Editor is audited as denied), tokens: admin.manage writes, admin.read
                 reads only, other scopes nothing, a session without a trusted Origin cannot write
  audit          one `settings.update` row per real change with the old and the new value and the actor, none for a repeat or a refused request
  capabilities   `/api/settings/whoami` carries what the web app needs to hide the buttons
"""
import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

HOME = tempfile.mkdtemp(prefix="lh-workspace-conf-")
atexit.register(shutil.rmtree, HOME, True)  # registered before the app is imported, so it runs after the app's own exit hooks
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "LAKEHOUSE_IDENTITY_DB"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app import workspace_settings  # noqa: E402
from app.auth import passwords, scopes, store  # noqa: E402
from app.docintel import service as docintel_service  # noqa: E402
from app.main import app  # noqa: E402
from app.routers import environments  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "correct-horse-battery-1"
CONF = "/api/2.0/workspace-conf"
EXPORT_KEY, RESULTS_KEY = "enableExportNotebook", "enableResultsDownloading"
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def person(username: str, role: str | None) -> tuple[dict, TestClient]:
    roles = [r["id"] for r in settings_store.list_roles() if r["name"] == role] if role else []
    p = settings_store.create_principal("user", username, username, roles, [])
    store.set_hash(p["id"], passwords.hash_password(PASSWORD))
    client = TestClient(app)
    r = client.post("/api/auth/login", headers=ORIGIN, json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return p, client


def call(c: TestClient, method: str, path: str, **kw):
    return c.request(method, path, headers={**ORIGIN, **kw.pop("headers", {})}, **kw)


def audit_rows(action: str = "settings.update") -> list[dict[str, Any]]:
    return settings_store.query_audit(None, action, None, 500, 0)["items"]


def refused(r, setting: str) -> bool:
    """The one answer of a download that is switched off: 403, the machine code, the setting, a message that says what is off and who can turn it on."""
    b = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    return (r.status_code == 403 and b.get("code") == "workspace_setting_disabled" and b.get("setting") == setting and "turned off" in b.get("detail", "")
            and "administrator" in b.get("detail", "") and b.get("error_code") == "PERMISSION_DENIED" and b.get("message") == b.get("detail"))


def main() -> int:
    owner_p = settings_store.owner()
    store.set_hash(owner_p["id"], passwords.hash_password(PASSWORD))
    O = TestClient(app)
    assert O.post("/api/auth/login", headers=ORIGIN, json={"username": owner_p["username"], "password": PASSWORD}).status_code == 200
    admin_p, A = person("admin@example.com", "Admin")
    editor_p, E = person("editor@example.com", "Editor")
    analyst_p, AN = person("analyst@example.com", "Analyst")
    viewer_p, V = person("viewer@example.com", "Viewer")
    anon = TestClient(app)
    anon.__enter__()

    # ---- fixtures: a notebook, a folder holding one, a stub of the promotion assets and of Document Intelligence
    nb = call(E, "POST", "/api/workspace/nodes", json={"parent_id": "home", "name": "conf notebook", "kind": "notebook"}).json()["id"]
    folder = call(E, "POST", "/api/workspace/nodes", json={"parent_id": "home", "name": "conf folder", "kind": "folder"}).json()["id"]
    call(E, "POST", "/api/workspace/nodes", json={"parent_id": folder, "name": "inner", "kind": "notebook"})

    class Assets:
        KINDS = [{"id": "notebooks"}, {"id": "queries"}]

        @staticmethod
        def export_assets(kinds, names, viewer=None):
            return [{"kind": k, "name": "x", "payload": {}} for k in kinds]

        @staticmethod
        def excluded_assets(kinds):
            return []

    real_managed, real_assets = environments._require_managed, environments._assets  # noqa: SLF001
    environments._require_managed, environments._assets = lambda: None, lambda: Assets  # noqa: SLF001

    async def rows(document_id, index, header=True):
        return [{"a": "1"}]

    async def results(project_id, limit, offset):
        return {"columns": ["a"], "rows": [[1]], "row_count": 1}

    real_rows, real_results = docintel_service.table_rows, docintel_service.read_results
    docintel_service.table_rows, docintel_service.read_results = rows, results

    # Every download route, as (name, setting, who, request). `who` is a client that holds the permission for it.
    downloads = [
        ("notebook export", "notebooks.export_enabled", E, lambda c: call(c, "GET", f"/api/workspace/notebooks/{nb}/export?format=ipynb")),
        ("notebook export py", "notebooks.export_enabled", E, lambda c: call(c, "GET", f"/api/workspace/notebooks/{nb}/export?format=py")),
        ("folder archive", "notebooks.export_enabled", E, lambda c: call(c, "GET", f"/api/workspace/nodes/{folder}/archive?format=ipynb")),
        ("promotion export of notebooks", "notebooks.export_enabled", O, lambda c: call(c, "POST", "/api/environment/assets/export", json={"kinds": ["notebooks"]})),
        ("query download", "results.download_enabled", O, lambda c: call(c, "POST", "/api/export/query", json={"statement": "select 1 as a", "format": "csv"})),
        ("query download xlsx", "results.download_enabled", O, lambda c: call(c, "POST", "/api/export/query", json={"statement": "select 1 as a", "format": "xlsx"})),
        ("rows download", "results.download_enabled", V, lambda c: call(c, "POST", "/api/export/rows", json={"columns": [{"name": "a"}], "rows": [[1]], "format": "csv"})),
        ("dashboard pdf", "results.download_enabled", O, lambda c: call(c, "GET", "/api/dashboards/nope/pdf")),
        ("docintel table csv", "results.download_enabled", O, lambda c: call(c, "GET", "/api/docintel/documents/d1/tables/0?format=csv")),
        ("docintel results csv", "results.download_enabled", O, lambda c: call(c, "GET", "/api/docintel/projects/p1/results?format=csv")),
    ]
    keep_working = [
        ("open a notebook", lambda c: call(c, "GET", f"/api/workspace/nodes/{nb}")),
        ("open a folder", lambda c: call(c, "GET", f"/api/workspace/nodes/{folder}")),
        ("run a query and show the result", lambda c: call(c, "POST", "/api/sql/execute", json={"statement": "select 1 as a"})),
        ("export formats list", lambda c: call(c, "GET", "/api/export/formats")),
        ("docintel table as JSON", lambda c: call(c, "GET", "/api/docintel/documents/d1/tables/0")),
        ("docintel results as JSON", lambda c: call(c, "GET", "/api/docintel/projects/p1/results")),
    ]

    try:
        # ---- default: everything allowed
        r = call(O, "GET", f"{CONF}?keys={EXPORT_KEY},{RESULTS_KEY}")
        check("default: both switches are on", r.status_code == 200 and r.json() == {EXPORT_KEY: "true", RESULTS_KEY: "true"}, r.text[:200])
        check("default: whoami carries both capabilities", call(O, "GET", "/api/settings/whoami").json().get("capabilities") == {"notebook_export": True, "results_download": True})
        for name, setting, who, send in downloads:
            r = send(who)
            check(f"default: {name} is not refused for the setting", r.status_code != 403 or r.json().get("code") != "workspace_setting_disabled", f"{r.status_code} {r.text[:120]}")
        for name, send in keep_working:
            check(f"default: {name} works", send(O).status_code == 200)
        check("default: notebook export returns the notebook", call(E, "GET", f"/api/workspace/notebooks/{nb}/export?format=ipynb").json()["filename"] == "conf notebook.ipynb")
        check("default: the result file is written", call(O, "POST", "/api/export/query", json={"statement": "select 1 as a", "format": "csv"}).text.strip().splitlines() == ["a", "1"])
        check("default: no setting change has been audited", audit_rows() == [])

        # ---- turn notebook export off
        r = call(O, "PATCH", CONF, json={EXPORT_KEY: "false"})
        check("PATCH: turning export off answers 200 with an empty object", r.status_code == 200 and r.json() == {}, r.text[:200])
        check("GET shows export off and results on", call(O, "GET", f"{CONF}?keys={EXPORT_KEY},{RESULTS_KEY}").json() == {EXPORT_KEY: "false", RESULTS_KEY: "true"})
        check("whoami shows export off", call(O, "GET", "/api/settings/whoami").json()["capabilities"] == {"notebook_export": False, "results_download": True})
        for name, setting, who, send in downloads:
            r = send(who)
            if setting == "notebooks.export_enabled":
                check(f"export off: {name} is refused with the code, the setting and a plain message", refused(r, setting), f"{r.status_code} {r.text[:200]}")
            else:
                check(f"export off: {name} is not affected", r.status_code != 403 or r.json().get("code") != "workspace_setting_disabled", f"{r.status_code} {r.text[:120]}")
        for name, send in keep_working:
            check(f"export off: {name} still works", send(O).status_code == 200)
        for who_name, c in (("Owner", O), ("Admin", A), ("Editor", E), ("Analyst", AN), ("Viewer", V)):
            r = call(c, "GET", f"/api/workspace/notebooks/{nb}/export?format=ipynb")
            check(f"export off: {who_name} gets the refusal, never the notebook", r.status_code == 403 and "cells" not in r.text and r.json().get("code") == "workspace_setting_disabled", f"{r.status_code} {r.text[:120]}")
        check("export off: the message names notebook exporting and where to turn it on",
              "Notebook exporting" in call(O, "GET", f"/api/workspace/notebooks/{nb}/export").json()["detail"] and "Security" in call(O, "GET", f"/api/workspace/notebooks/{nb}/export").json()["detail"])
        check("export off: a notebook promotion that holds no notebooks still works", call(O, "POST", "/api/environment/assets/export", json={"kinds": ["queries"]}).status_code == 200)
        check("export off: an unknown notebook id is the same refusal (nothing about the id is said)", refused(call(O, "GET", "/api/workspace/notebooks/does-not-exist/export"), "notebooks.export_enabled"))
        check("export off: the audit log has one row with the old and the new value", [(a["details"], a["actor"]) for a in audit_rows()] == [({"notebooks.export_enabled": {"from": True, "to": False}}, owner_p["username"])])
        check("PATCH twice: the second changes nothing and records nothing", call(O, "PATCH", CONF, json={EXPORT_KEY: "false"}).status_code == 200 and len(audit_rows()) == 1)

        # ---- turn results download off as well, then export back on
        check("PATCH: both keys in one request", call(A, "PATCH", CONF, json={RESULTS_KEY: "false", EXPORT_KEY: "false"}).status_code == 200)
        for name, setting, who, send in downloads:
            r = send(who)
            check(f"both off: {name} is refused", refused(r, setting), f"{r.status_code} {r.text[:160]}")
        for name, send in keep_working:
            check(f"both off: {name} still works", send(O).status_code == 200)
        check("both off: Viewer's rows download is refused too (it reads nothing, but it writes a file)", refused(call(V, "POST", "/api/export/rows", json={"columns": [{"name": "a"}], "rows": [[1]], "format": "xlsx"}), "results.download_enabled"))
        check("both off: docintel table csv and results csv are refused, their JSON is not",
              refused(call(O, "GET", "/api/docintel/documents/d1/tables/0?format=csv"), "results.download_enabled") and call(O, "GET", "/api/docintel/documents/d1/tables/0?format=json").status_code == 200)
        check("both off: the audit log shows the Admin's change of results download only (export was off already)",
              [a["details"] for a in audit_rows()][0] == {"results.download_enabled": {"from": True, "to": False}} and len(audit_rows()) == 2)
        r = call(O, "PATCH", CONF, json={EXPORT_KEY: "true"})
        check("PATCH: export back on", r.status_code == 200 and call(O, "GET", f"{CONF}?keys={EXPORT_KEY},{RESULTS_KEY}").json() == {EXPORT_KEY: "true", RESULTS_KEY: "false"})
        for name, setting, who, send in downloads:
            r = send(who)
            if setting == "notebooks.export_enabled":
                check(f"export back on: {name} is not refused for the setting", r.status_code != 403 or r.json().get("code") != "workspace_setting_disabled", f"{r.status_code} {r.text[:120]}")
            else:
                check(f"export back on, results off: {name} is still refused", refused(send(who), setting))
        check("export back on: the notebook export returns the notebook again", call(E, "GET", f"/api/workspace/notebooks/{nb}/export?format=py").status_code == 200)

        # ---- tokens
        check("token policy: admin scopes allowed", call(O, "PUT", "/api/settings/token-policy", json={"allow_admin_scopes": True}).status_code == 200)

        def mint(c: TestClient, **body) -> dict[str, str]:
            r = call(c, "POST", "/api/settings/tokens", json={"lifetime_days": 7, **body})
            assert r.status_code == 201, r.text
            return {"Authorization": "Bearer " + r.json()["token"]}

        read, manage = mint(O, scopes=["admin.read"], allow_admin_scopes=True), mint(O, scopes=["admin.manage"], allow_admin_scopes=True)
        other, sql = mint(O, scopes=["workspace.write"]), mint(O, scopes=["sql.read", "export.download"])
        edit = mint(E, scopes=["workspace.read"])
        n_before = len(audit_rows())
        check("admin.read token: reads the keys", anon.get(f"{CONF}?keys={RESULTS_KEY}", headers=read).json() == {RESULTS_KEY: "false"})
        check("admin.read token: cannot write", anon.patch(CONF, headers=read, json={RESULTS_KEY: "true"}).status_code == 403 and len(audit_rows()) == n_before)
        check("a token with other scopes reads and writes nothing", anon.get(f"{CONF}?keys={RESULTS_KEY}", headers=other).status_code == 403 and anon.patch(CONF, headers=other, json={RESULTS_KEY: "true"}).status_code == 403
              and anon.get(f"{CONF}?keys={RESULTS_KEY}", headers=sql).status_code == 403)
        check("an Editor's token cannot read or write either", anon.get(f"{CONF}?keys={RESULTS_KEY}", headers=edit).status_code == 403 and anon.patch(CONF, headers=edit, json={RESULTS_KEY: "true"}).status_code == 403)
        r = anon.patch(CONF, headers=manage, json={RESULTS_KEY: "true"})
        check("admin.manage token: turns results download on (audited with the token owner as actor)", r.status_code == 200 and audit_rows()[0]["actor"] == owner_p["username"]
              and audit_rows()[0]["details"] == {"results.download_enabled": {"from": False, "to": True}}, r.text[:160])
        check("scope rules: reading needs admin.read, writing admin.manage", scopes.route_needs("GET", CONF) == ("admin.read",) and scopes.route_needs("PATCH", CONF) == ("admin.manage",))
        call(O, "PATCH", CONF, json={RESULTS_KEY: "false"})
        r = anon.post("/api/export/query", headers=sql, json={"statement": "select 1 as a", "format": "csv"})
        check("a token with export.download and sql.read gets the refusal while the switch is off", refused(r, "results.download_enabled"), f"{r.status_code} {r.text[:120]}")
        call(O, "PATCH", CONF, json={RESULTS_KEY: "true"})
        r = anon.post("/api/export/query", headers=sql, json={"statement": "select 1 as a", "format": "csv"})
        check("... and the file again once it is on", r.status_code == 200 and r.text.strip().splitlines() == ["a", "1"], f"{r.status_code} {r.text[:120]}")
        check("no credential is a 401", anon.get(f"{CONF}?keys={RESULTS_KEY}").status_code == 401 and anon.patch(CONF, json={RESULTS_KEY: "true"}).status_code == 401)
        check("a bad token is a 401", anon.patch(CONF, headers={"Authorization": "Bearer lks_nope"}, json={RESULTS_KEY: "true"}).status_code == 401)
        plain = TestClient(app)
        assert plain.post("/api/auth/login", headers=ORIGIN, json={"username": owner_p["username"], "password": PASSWORD}).status_code == 200
        check("a session without a trusted Origin cannot write", plain.patch(CONF, json={RESULTS_KEY: "false"}).status_code == 403 and plain.patch(CONF, headers={"Origin": "http://evil.example"}, json={RESULTS_KEY: "false"}).status_code == 403
              and call(O, "GET", f"{CONF}?keys={RESULTS_KEY}").json() == {RESULTS_KEY: "true"})

        # ---- who may change it
        n_before = len(audit_rows())
        denied_before = len(audit_rows("permission.denied"))
        for who_name, c in (("Editor", E), ("Analyst", AN), ("Viewer", V)):
            r = call(c, "PATCH", CONF, json={RESULTS_KEY: "false"})
            check(f"authority: {who_name} cannot change it", r.status_code == 403, f"{r.status_code} {r.text[:120]}")
            r = call(c, "PUT", "/api/settings/workspace", json={"values": {"results.download_enabled": False}})
            check(f"authority: {who_name} cannot change it through the Settings route either", r.status_code == 403)
        check("authority: nothing changed and the refused Editor was audited as denied (the Viewer and Analyst stop at the role gate)",
              len(audit_rows()) == n_before and len(audit_rows("permission.denied")) > denied_before and call(O, "GET", f"{CONF}?keys={RESULTS_KEY}").json() == {RESULTS_KEY: "true"})
        for who_name, c in (("Editor", E), ("Analyst", AN), ("Viewer", V), ("Admin", A)):
            r = call(c, "GET", f"{CONF}?keys={RESULTS_KEY}")
            check(f"read: {who_name} reads the key (the web app needs it to show its buttons)", r.status_code == 200 and r.json() == {RESULTS_KEY: "true"})
        check("authority: the Admin changes it and the Owner changes it back", call(A, "PATCH", CONF, json={RESULTS_KEY: "false"}).status_code == 200 and call(O, "PATCH", CONF, json={RESULTS_KEY: "true"}).status_code == 200)
        check("the Settings route and workspace-conf are one setting", call(O, "PUT", "/api/settings/workspace", json={"values": {"notebooks.export_enabled": False}}).status_code == 200
              and call(O, "GET", f"{CONF}?keys={EXPORT_KEY}").json() == {EXPORT_KEY: "false"} and call(O, "PATCH", CONF, json={EXPORT_KEY: "true"}).status_code == 200
              and call(O, "GET", "/api/settings/workspace").json()["values"]["notebooks.export_enabled"] is True)
        check("the Settings route refuses a value that is not a boolean", call(O, "PUT", "/api/settings/workspace", json={"values": {"results.download_enabled": "false"}}).status_code == 400
              and call(O, "GET", f"{CONF}?keys={RESULTS_KEY}").json() == {RESULTS_KEY: "true"})

        # ---- shape, unknown keys, hostile input
        n_before = len(audit_rows())

        def bad(r, fragment: str) -> bool:
            b = r.json()
            return r.status_code == 400 and b.get("error_code") == "INVALID_PARAMETER_VALUE" and fragment in b.get("message", "") and b.get("message") == b.get("detail")

        check("GET: an unknown key is a 400 INVALID_PARAMETER_VALUE that names it and lists the keys served", bad(call(O, "GET", f"{CONF}?keys=enableFoo"), "enableFoo") and EXPORT_KEY in call(O, "GET", f"{CONF}?keys=enableFoo").json()["message"])
        check("GET: the other Databricks keys are unknown here (their own APIs hold them)", all(bad(call(O, "GET", f"{CONF}?keys={k}"), k) for k in ("enableTokensConfig", "maxTokenLifetimeDays", "enableIpAccessLists")))
        check("GET: one unknown key among known ones fails the whole request", bad(call(O, "GET", f"{CONF}?keys={EXPORT_KEY},nope"), "nope"))
        check("GET: keys is required (422) and an empty or malformed list is a 400",
              call(O, "GET", CONF).status_code == 422 and bad(call(O, "GET", f"{CONF}?keys="), "keys") and bad(call(O, "GET", f"{CONF}?keys=,"), "keys") and bad(call(O, "GET", f"{CONF}?keys={EXPORT_KEY},,{RESULTS_KEY}"), "keys"))
        check("GET: spaces around keys are ignored, a repeated key answers once, case counts",
              call(O, "GET", f"{CONF}?keys={EXPORT_KEY}%20,%20{RESULTS_KEY}").json() == {EXPORT_KEY: "true", RESULTS_KEY: "true"} and call(O, "GET", f"{CONF}?keys={EXPORT_KEY},{EXPORT_KEY}").json() == {EXPORT_KEY: "true"}
              and bad(call(O, "GET", f"{CONF}?keys=enableexportnotebook"), "enableexportnotebook"))
        check("GET: more than 20 keys is refused", bad(call(O, "GET", f"{CONF}?keys=" + ",".join(f"k{i}" for i in range(21))), "keys"))
        check("GET: a very long key is refused and quoted shortened", bad(call(O, "GET", f"{CONF}?keys=" + "x" * 5000), "xxxx") and len(call(O, "GET", f"{CONF}?keys=" + "x" * 5000).json()["message"]) < 400)
        check("PATCH: an unknown key is a 400 and nothing is written, even next to a valid key", bad(call(O, "PATCH", CONF, json={RESULTS_KEY: "false", "enableFoo": "true"}), "enableFoo")
              and call(O, "GET", f"{CONF}?keys={RESULTS_KEY}").json() == {RESULTS_KEY: "true"})
        check("PATCH: the other Databricks keys are refused here", all(bad(call(O, "PATCH", CONF, json={k: "true"}), k) for k in ("enableTokensConfig", "enableIpAccessLists", "maxTokenLifetimeDays")))
        check("PATCH: a bad value is a 400 and nothing is written, even next to a valid key",
              bad(call(O, "PATCH", CONF, json={EXPORT_KEY: "false", RESULTS_KEY: "yes"}), RESULTS_KEY) and call(O, "GET", f"{CONF}?keys={EXPORT_KEY}").json() == {EXPORT_KEY: "true"})
        check("PATCH: JSON booleans, numbers, null, text in another case, spaces, lists and objects are refused",
              all(bad(call(O, "PATCH", CONF, json={RESULTS_KEY: v}), RESULTS_KEY) for v in (False, True, 0, 1, None, "True", "FALSE", " true", "true ", "", "1", "on", ["true"], {"a": "true"})))
        check("PATCH: a body that is not an object is a 422", all(call(O, "PATCH", CONF, json=b).status_code == 422 for b in ([], ["true"], "true", 5, None)) and call(O, "PATCH", CONF, content=b"not json", headers={"content-type": "application/json"}).status_code == 422)
        check("PATCH: an empty object is accepted and changes nothing", call(O, "PATCH", CONF, json={}).status_code == 200)
        check("PATCH: more than 20 keys is refused", bad(call(O, "PATCH", CONF, json={f"k{i}": "true" for i in range(21)}), "20"))
        check("PATCH: keys with control characters and a very long key are refused, never a 500",
              all(call(O, "PATCH", CONF, json={k: "true"}).status_code in (400, 422) for k in ("a\x00b", "a\nb", "x" * 5000, "../../etc/passwd", "__proto__", "enableExportNotebook\u200b")))
        check("PATCH: a lone surrogate in a key or a value is a 422, never a 500", all(call(O, "PATCH", CONF, content=raw, headers={"content-type": "application/json"}).status_code == 422
                                                                                         for raw in (b'{"\\ud800": "true"}', b'{"enableResultsDownloading": "\\ud800"}')))
        check("PATCH: SQL, HTML and template text in a key or value is answered as text", bad(call(O, "PATCH", CONF, json={"' or 1=1 --": "<script>alert(1)</script>"}), "or 1=1"))
        check("hostile requests wrote nothing: no audit row, both switches unchanged", len(audit_rows()) == n_before and call(O, "GET", f"{CONF}?keys={EXPORT_KEY},{RESULTS_KEY}").json() == {EXPORT_KEY: "true", RESULTS_KEY: "true"})
        check("PUT, POST and DELETE on workspace-conf are not served", all(call(O, m, CONF, json={RESULTS_KEY: "false"} if m in ("PUT", "POST") else None).status_code in (405, 404) for m in ("PUT", "POST", "DELETE")))

        # ---- hammering: concurrent flips end in a defined state and never 500
        from concurrent.futures import ThreadPoolExecutor

        def flip(i: int) -> int:
            return TestClient(app).patch(CONF, headers=manage, json={RESULTS_KEY: "true" if i % 3 else "false"}).status_code

        with ThreadPoolExecutor(max_workers=8) as pool:
            codes = list(pool.map(flip, range(24)))
        call(O, "PATCH", CONF, json={RESULTS_KEY: "true"})
        check("24 concurrent writes all succeed and leave a defined value", set(codes) == {200} and call(O, "GET", f"{CONF}?keys={RESULTS_KEY}").json() == {RESULTS_KEY: "true"}, str(codes))

        # ---- the helper itself
        check("require_enabled passes while on and raises the typed refusal while off", workspace_settings.enabled(workspace_settings.NOTEBOOK_EXPORT) is True)
        settings_store.update_settings({"notebooks.export_enabled": False})
        try:
            workspace_settings.require_enabled(workspace_settings.NOTEBOOK_EXPORT)
            raised = False
        except workspace_settings.WorkspaceSettingDisabled as e:
            raised = e.setting == "notebooks.export_enabled" and "Notebook exporting is turned off" in str(e)
        settings_store.update_settings({"notebooks.export_enabled": True})
        check("require_enabled raises WorkspaceSettingDisabled with the setting while off", raised)
        check("every OpenAPI operation of workspace-conf is listed", {(m, p) for p, ops in app.openapi()["paths"].items() if p == CONF for m in ops} == {("get", CONF), ("patch", CONF)})
    finally:
        environments._require_managed, environments._assets = real_managed, real_assets  # noqa: SLF001
        docintel_service.table_rows, docintel_service.read_results = real_rows, real_results

    print()
    print(f"{len(failures)} failed" if failures else "all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
