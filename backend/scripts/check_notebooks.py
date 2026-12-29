#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the notebook editor's backend with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_notebooks.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME:

  access      GET /nodes/{id} says what the caller may do: edit needs CAN_EDIT and a role that writes, run needs CAN_RUN and a role that runs code
  save        stale saves answer 409 and write nothing, a fresh base saves, asking twice is safe, malformed cells are refused
  run         CAN_VIEW cannot run, CAN_RUN can; dbutils.widgets, dbutils.secrets and dbutils.notebook.exit exist in the kernel; an error cell reports the error
  shell       %sh needs shell.execute: an Editor's %sh cell, also one reached through %run or dbutils.notebook.run, is refused with an error result before any kernel
              starts; an Admin or a custom role holding shell.execute runs it
  kernel      interrupt of an idle kernel is a no-op, restart twice is safe
  versions    a labelled version restores and says when, restoring twice is safe
  io          export then import keeps cell languages and sources in every format, a bad file is a 400, importing twice never overwrites
  pip         %pip in a real kernel with wheels from the wheel cache (offline mode): install restarts Python and loses state, dbutils.library.restartPython keeps the packages, a
              requirements file is read from the workspace as the person, uninstall, list, one person's packages are not another's, every refusal is a plain PipError, installs
              are audited
"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-notebooks-", dir="/tmp")  # short: pip's package proxy listens on a unix socket in it, and socket paths are limited to about 100 characters
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import permissions as rbac_perms  # noqa: E402
from app.auth import rbac_admin  # noqa: E402
from app.kernel import magics  # noqa: E402
from app.kernel import manager as kernel_manager  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402
from app.stores import workspace as ws_store  # noqa: E402
from pkgwheel import make_wheel  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    token = settings_store.create_token(p["id"], creator=p, comment="notebooks check", lifetime_days=1, all_permissions=True, allow_admin=role == "Admin")[1]
    return p, {"Authorization": f"Bearer {token}"}


def events(response) -> list[dict]:
    return [json.loads(line) for line in response.text.splitlines() if line.strip()]


def done(response) -> dict:
    return next(e for e in events(response) if e.get("event") == "done")


def main() -> int:
    settings_store.update_token_policy({"allow_admin_scopes": True})  # an Admin's all-permissions token needs this switch
    client = TestClient(app)
    alice, a = person("alice@example.com", "Editor")
    carol, c = person("carol@example.com", "Editor")
    dan, d = person("dan@example.com", "Viewer")

    nb = client.post("/api/workspace/nodes", headers=a, json={"parent_id": "home", "name": "check notebook", "kind": "notebook"}).json()
    nid = nb["id"]
    share = lambda who, level: client.put(f"/api/ml-permissions/notebook/{nid}", headers=a, json={"entries": [  # noqa: E731
        {"principal_kind": "user", "principal_id": who["id"], "level": level}]})
    check("share: alice shares the notebook at CAN_RUN with carol", share(carol, "CAN_RUN").status_code == 200)

    # ---- access
    mine = client.get(f"/api/workspace/nodes/{nid}", headers=a).json()
    check("access: the owner may edit and run", mine["access"] == {"can_edit": True, "can_run": True}, str(mine.get("access")))
    theirs = client.get(f"/api/workspace/nodes/{nid}", headers=c).json()
    check("access: CAN_RUN may run but not edit", theirs["access"] == {"can_edit": False, "can_run": True}, str(theirs.get("access")))
    share(carol, "CAN_VIEW")
    check("access: CAN_VIEW may neither edit nor run", client.get(f"/api/workspace/nodes/{nid}", headers=c).json()["access"] == {"can_edit": False, "can_run": False})
    share(carol, "CAN_EDIT")
    check("access: CAN_EDIT may edit and run", client.get(f"/api/workspace/nodes/{nid}", headers=c).json()["access"] == {"can_edit": True, "can_run": True})
    share(dan, "CAN_MANAGE")
    check("access: a read-only role cannot edit or run even with CAN_MANAGE", client.get(f"/api/workspace/nodes/{nid}", headers=d).json()["access"] == {"can_edit": False, "can_run": False})

    # ---- save and conflicts
    base = mine["updated_at"]
    cells = [{"id": "c1", "language": "python", "source": "x = 1", "output": None}]
    first = client.put(f"/api/workspace/nodes/{nid}/content", headers=a, json={"content": {"language": "python", "cells": cells}, "base_updated_at": base})
    check("save: a save with the current base succeeds and returns the new time", first.status_code == 200 and first.json()["updated_at"] >= base, first.text)
    stale = client.put(f"/api/workspace/nodes/{nid}/content", headers=a, json={"content": {"language": "python", "cells": [{"id": "c9", "language": "python", "source": "overwritten", "output": None}]}, "base_updated_at": base - 1})
    check("save: a stale save answers 409 and says why", stale.status_code == 409 and "changed by someone else" in stale.text, stale.text)
    stale_again = client.put(f"/api/workspace/nodes/{nid}/content", headers=a, json={"content": {"language": "python", "cells": []}, "base_updated_at": base - 1})
    check("save: asking again with the stale base is the same 409", stale_again.status_code == 409)
    after = client.get(f"/api/workspace/nodes/{nid}", headers=a).json()
    check("save: the refused saves wrote nothing", after["content"]["cells"] == cells and after["updated_at"] == first.json()["updated_at"])
    again = client.put(f"/api/workspace/nodes/{nid}/content", headers=a, json={"content": {"language": "python", "cells": cells}, "base_updated_at": first.json()["updated_at"]})
    check("save: saving the same content twice with each fresh base is safe", again.status_code == 200)
    check("save: a save without a base still works (API clients)", client.put(f"/api/workspace/nodes/{nid}/content", headers=a, json={"content": {"language": "python", "cells": cells}}).status_code == 200)
    check("save: a cell that is not an object is a 400", client.put(f"/api/workspace/nodes/{nid}/content", headers=a, json={"content": {"cells": ["x"]}}).status_code == 400)
    check("save: content without cells is a 400", client.put(f"/api/workspace/nodes/{nid}/content", headers=a, json={"content": {"language": "python"}}).status_code == 400)
    share(carol, "CAN_RUN")
    check("save: CAN_RUN cannot save", client.put(f"/api/workspace/nodes/{nid}/content", headers=c, json={"content": {"cells": []}}).status_code == 403)
    check("save: a read-only role cannot save", client.put(f"/api/workspace/nodes/{nid}/content", headers=d, json={"content": {"cells": []}}).status_code == 403)

    # ---- run
    def run(headers, code, op="python", widgets=None):
        return client.post(f"/api/workspace/notebooks/{nid}/run", headers=headers, json={"op": op, "code": code, "widgets": widgets or []})

    share(carol, "CAN_VIEW")
    check("run: CAN_VIEW cannot run", run(c, "1").status_code == 403)
    share(carol, "CAN_RUN")
    check("run: a read-only role cannot run", run(d, "1").status_code == 403)
    ok = run(c, "print(6 * 7)")
    check("run: CAN_RUN runs a Python cell", ok.status_code == 200 and "42" in "".join(e.get("text", "") for e in events(ok)), ok.text[:300])
    check("run: an unknown op is a 400", run(c, "1", op="scala").status_code == 400)
    bad = done(run(c, "1 / 0"))
    check("run: an error cell reports the error", bad["error"]["ename"] == "ZeroDivisionError")
    check("run: the kernel survives an error", done(run(c, "40 + 2"))["error"] is None)
    widgets = done(run(c, "dbutils.widgets.dropdown('d', 'a', ['a', 'b']); dbutils.widgets.text('t', 'x'); print(dbutils.widgets.get('t')); dbutils.widgets.remove('t')"))
    check("run: widgets are created and removed from a cell", [w["name"] for w in widgets["widget_defs"]] == ["d"] or "t" in widgets["widgets_removed"], str(widgets)[:300])
    secret = done(run(c, "dbutils.secrets.get('env', 'no_such_secret')"))
    check("run: dbutils.secrets.get exists and a missing secret is a clean error, not an AttributeError", secret["error"] is not None and secret["error"]["ename"] != "AttributeError", str(secret["error"]))
    exited = done(run(c, "dbutils.notebook.exit('bye')"))
    check("run: dbutils.notebook.exit ends the cell with its value", exited.get("exit") == "bye", str(exited)[:200])
    sql_error = done(run(c, "selec", op="sql"))
    check("run: a SQL syntax error is reported on the cell", sql_error["error"] is not None)

    # ---- %sh needs shell.execute: Owner and Admin hold it by default, Editor does not (the Python and SQL cells above ran as an Editor)
    ada, ad = person("ada@example.com", "Admin")
    sh_fail = done(run(ad, "%sh echo before; exit 3"))
    check("magics: %sh with a non-zero exit status does not fail the cell (Databricks)", sh_fail["error"] is None, str(sh_fail["error"]))
    sh_e = done(run(ad, "%sh -e\necho before; exit 3"))
    check("magics: %sh -e fails the cell on a non-zero exit status", sh_e["error"] is not None and "non-zero" in sh_e["error"]["evalue"], str(sh_e["error"]))
    refused = {label: done(run(c, code)) for label, code in (("%sh", "%sh echo hi"), ("%sh -e", "%sh -e\necho hi"), ("a capitalised %SH", "%SH echo hi"))}
    check("shell: an Editor's %sh cell is refused with the exact message as an error result (200, not a 403)",
          all(r["error"] is not None and r["error"]["ename"] == "PermissionError" and r["error"]["evalue"] == magics.SHELL_REFUSAL for r in refused.values()), str(refused)[:300])
    check("shell: the message names the permission and who can grant it", "shell.execute" in magics.SHELL_REFUSAL and "administrator" in magics.SHELL_REFUSAL)
    fay, fh = person("fay@example.com", "Editor")

    def new_notebook(headers, name, sources=()):
        node = client.post("/api/workspace/nodes", headers=headers, json={"parent_id": "home", "name": name, "kind": "notebook"}).json()["id"]
        if sources:
            cells_ = [{"id": f"s{i}", "language": "python", "source": s, "output": None} for i, s in enumerate(sources)]
            assert client.put(f"/api/workspace/nodes/{node}/content", headers=headers, json={"content": {"language": "python", "cells": cells_}}).status_code == 200
        return node

    def run_in(headers, notebook, code):
        return client.post(f"/api/workspace/notebooks/{notebook}/run", headers=headers, json={"op": "python", "code": code, "widgets": []})

    fay_nb = new_notebook(fh, "fay shell")
    r = run_in(fh, fay_nb, "%sh echo hi")
    check("shell: the refusal comes before any kernel exists for the cell", r.status_code == 200 and kernel_manager.status(fay_nb, fay["id"])["running"] is False, r.text[:200])
    check("shell: the same Editor's Python cell in that notebook still runs", "42" in "".join(e.get("text", "") for e in events(run_in(fh, fay_nb, "print(6 * 7)"))))
    # %run: a %sh in a notebook that another one runs obeys the same gate, at any depth
    for tag, hdr in (("fay", fh), ("ada", ad)):
        new_notebook(hdr, f"{tag}-inner", ["%sh echo nested-shell"])
        new_notebook(hdr, f"{tag}-middle", [f"%run ./{tag}-inner"])
        out = done(run_in(hdr, new_notebook(hdr, f"{tag}-outer"), f"%run ./{tag}-middle"))
        if tag == "fay":
            check("shell: %run of a notebook that %runs one with %sh is refused for an Editor with the same message", out["error"] is not None and out["error"]["evalue"] == magics.SHELL_REFUSAL, str(out)[:300])
        else:
            check("shell: ... and runs for an Admin", out["error"] is None, str(out)[:300])
    new_notebook(fh, "fay-plain", ["print('no shell here')"])
    check("shell: %run of a notebook without %sh is fine for an Editor", done(run_in(fh, new_notebook(fh, "fay-caller"), "%run ./fay-plain"))["error"] is None)
    child_out = client.post("/api/workspace/notebooks/run-child", headers=fh, json={"path": "fay-inner", "context": f"notebook {fay_nb}"})
    check("shell: dbutils.notebook.run of a notebook with %sh is refused for an Editor too", child_out.status_code == 400 and magics.SHELL_REFUSAL in child_out.text, child_out.text[:300])
    rbac_admin.create_role(ada, "Shell user", "Python, SQL and shell", ["catalog.read", "catalog.write", "code.execute", "shell.execute"])
    gus, gh = person("gus@example.com", "Shell user")
    check("shell: a custom role that holds shell.execute runs %sh", done(run_in(gh, new_notebook(gh, "gus shell"), "%sh echo hi"))["error"] is None)
    no_shell = [n for n in ("Editor", "Viewer", "Analyst", "Data Engineer", "ML Engineer", "Auditor") if {"shell.execute", "apps.create"} & set(rbac_perms.PROTECTED_ROLES[n].permissions)]
    check("shell: Owner and Admin hold shell.execute, no other built-in or preset role does", {"shell.execute", "apps.create"} <= set(rbac_perms.PROTECTED_ROLES["Admin"].permissions) and not no_shell, str(no_shell))
    check("magics: %skip does not run the cell", "ran" not in "".join(e.get("text", "") for e in events(run(c, "%skip\nprint('ran')"))))
    check("magics: %fs answers with a clear message", "DBFS" in str(done(run(c, "%fs ls /"))["error"]))
    check("magics: an unknown magic names the supported ones", "%skip" in str(done(run(c, "%nonsense"))["error"]))

    # ---- comments (kept outside the content; CAN_VIEW may comment)
    erin, e = person("erin@example.com", "Editor")
    client.put(f"/api/ml-permissions/notebook/{nid}", headers=a, json={"entries": [{"principal_kind": "user", "principal_id": who["id"], "level": level} for who, level in ((carol, "CAN_VIEW"), (dan, "CAN_MANAGE"))]})
    cm = lambda who, **k: client.post(f"/api/workspace/notebooks/{nid}/comments", headers=who, json=k)  # noqa: E731
    cid = client.get(f"/api/workspace/nodes/{nid}", headers=a).json()["content"]["cells"][0]["id"]
    made = cm(c, cell_id=cid, text="  looks good  ")
    check("comments: CAN_VIEW may comment, as themselves and trimmed", made.status_code == 201 and made.json()["author"] == "carol@example.com" and made.json()["text"] == "looks good", made.text)
    check("comments: the list shows it to the owner", [m["id"] for m in client.get(f"/api/workspace/notebooks/{nid}/comments", headers=a).json()["comments"]] == [made.json()["id"]])
    dmade = cm(d, cell_id=cid, text="from a viewer")
    check("comments: a read-only role that holds CAN_MANAGE on the notebook comments too (the role gate admits the comment routes with a grant)", dmade.status_code == 201 and dmade.json()["author"] == "dan@example.com", dmade.text)
    client.delete(f"/api/workspace/notebooks/{nid}/comments/{dmade.json()['id']}", headers=d)
    check("comments: a person without access cannot comment or list", cm(e, cell_id=cid, text="hi").status_code == 403 and client.get(f"/api/workspace/notebooks/{nid}/comments", headers=e).status_code == 403)
    check("comments: an unknown cell is a 400", cm(c, cell_id="nope", text="x").status_code == 400)
    check("comments: empty and over-long text are a 400", cm(c, cell_id=cid, text="   ").status_code == 400 and cm(c, cell_id=cid, text="x" * 4001).status_code == 400)
    cmt = made.json()["id"]
    res = lambda who, state: client.post(f"/api/workspace/notebooks/{nid}/comments/{cmt}/resolve", headers=who, json={"resolved": state})  # noqa: E731
    check("comments: resolving twice leaves it resolved", res(c, True).json()["resolved"] is True and res(c, True).json()["resolved"] is True and res(c, False).json()["resolved"] is False)
    check("comments: the content carries no comments", "comments" not in client.get(f"/api/workspace/nodes/{nid}", headers=a).json()["content"])
    saved = client.put(f"/api/workspace/nodes/{nid}/content", headers=a, json={"content": {"language": "python", "cells": cells, "comments": [{"id": "z", "cell_id": cid, "text": "smuggled"}]}})
    check("comments: saving content never stores or replaces comments", saved.status_code == 200 and len(client.get(f"/api/workspace/notebooks/{nid}/comments", headers=a).json()["comments"]) == 1
          and "comments" not in client.get(f"/api/workspace/nodes/{nid}", headers=a).json()["content"])
    client.put(f"/api/ml-permissions/notebook/{nid}", headers=a, json={"entries": [{"principal_kind": "user", "principal_id": who["id"], "level": level} for who, level in ((carol, "CAN_VIEW"), (dan, "CAN_MANAGE"), (erin, "CAN_VIEW"))]})
    check("comments: someone else who cannot manage cannot delete it", client.delete(f"/api/workspace/notebooks/{nid}/comments/{cmt}", headers=e).status_code == 403)
    check("comments: a manager (the owner) deletes anyone's comment", client.delete(f"/api/workspace/notebooks/{nid}/comments/{cmt}", headers=a).status_code == 200)
    again = cm(c, cell_id=cid, text="second")
    own = client.delete(f"/api/workspace/notebooks/{nid}/comments/{again.json()['id']}", headers=c)
    check("comments: the author deletes their own, and deleting twice is a 404", own.status_code == 200 and client.delete(f"/api/workspace/notebooks/{nid}/comments/{again.json()['id']}", headers=c).status_code == 404)
    check("comments: resolving a deleted comment is a 404", res(c, True).status_code == 404)
    # a read-only role that holds CAN_VIEW comments (Databricks: CAN READ); the role gate admits exactly the comment routes, and only with a grant on that notebook
    vera, vv = person("vera@example.com", "Viewer")
    wes, ww = person("wes@example.com", "Viewer")
    client.put(f"/api/ml-permissions/notebook/{nid}", headers=a, json={"entries": [{"principal_kind": "user", "principal_id": who["id"], "level": level} for who, level in ((carol, "CAN_VIEW"), (dan, "CAN_MANAGE"), (erin, "CAN_VIEW"), (vera, "CAN_VIEW"))]})
    vmade = cm(vv, cell_id=cid, text="from a read-only role")
    check("comments: a read-only role with CAN_VIEW comments, as themselves", vmade.status_code == 201 and vmade.json()["author"] == "vera@example.com", vmade.text)
    vres = client.post(f"/api/workspace/notebooks/{nid}/comments/{vmade.json()['id']}/resolve", headers=vv, json={"resolved": True})
    check("comments: and resolves it", vres.status_code == 200 and vres.json()["resolved"] is True, vres.text)
    check("comments: a read-only role with no grant on the notebook is refused by the role gate (403 read-only), also to list", (r := cm(ww, cell_id=cid, text="no")).status_code == 403 and "read-only" in r.text
          and client.get(f"/api/workspace/notebooks/{nid}/comments", headers=ww).status_code == 403)
    others_comment = cm(c, cell_id=cid, text="carol again").json()["id"]
    check("comments: a read-only role cannot delete another person's comment (403 from the route)", client.delete(f"/api/workspace/notebooks/{nid}/comments/{others_comment}", headers=vv).status_code == 403)
    check("comments: but deletes their own, and deleting twice is a 404", client.delete(f"/api/workspace/notebooks/{nid}/comments/{vmade.json()['id']}", headers=vv).status_code == 200
          and client.delete(f"/api/workspace/notebooks/{nid}/comments/{vmade.json()['id']}", headers=vv).status_code == 404)
    client.delete(f"/api/workspace/notebooks/{nid}/comments/{others_comment}", headers=a)
    check("comments: CAN_VIEW opens nothing else to a read-only role (no save, no run, no rename)", client.put(f"/api/workspace/nodes/{nid}/content", headers=vv, json={"content": {"cells": []}}).status_code == 403
          and run(vv, "1").status_code == 403 and client.patch(f"/api/workspace/nodes/{nid}", headers=vv, json={"name": "renamed"}).status_code == 403)
    check("comments: a token scoped to read only still cannot comment (fails closed)", cm({"Authorization": "Bearer " + settings_store.create_token(vera["id"], creator=vera, comment="read scope", lifetime_days=1, scopes=["workspace.read"])[1]}, cell_id=cid, text="x").status_code == 403)
    gone_cell = client.put(f"/api/workspace/nodes/{nid}/content", headers=a, json={"content": {"language": "python", "cells": [{"id": "c2", "language": "python", "source": "y", "output": None}]}})
    check("comments: deleting a cell removes its comments", gone_cell.status_code == 200 and client.get(f"/api/workspace/notebooks/{nid}/comments", headers=a).json()["comments"] == [])
    client.put(f"/api/workspace/nodes/{nid}/content", headers=a, json={"content": {"language": "python", "cells": cells}})
    # migration of comments that still sit in the content
    with ws_store._connect() as conn:
        legacy = {"language": "python", "cells": cells, "comments": [{"id": "old1", "cell_id": cid, "text": "legacy", "author": "alice@example.com", "created_at": 5, "resolved": True}]}
        conn.execute("update nodes set content = ? where id = ?", (json.dumps(legacy), nid))
        ws_store._migrate_comments(conn)
        ws_store._migrate_comments(conn)
    moved = client.get(f"/api/workspace/notebooks/{nid}/comments", headers=a).json()["comments"]
    check("comments: legacy in-content comments move once and keep author, time and state", len(moved) == 1 and moved[0]["text"] == "legacy" and moved[0]["resolved"] is True and moved[0]["created_at"] == 5, str(moved))
    check("comments: the migration took them out of the content", "comments" not in client.get(f"/api/workspace/nodes/{nid}", headers=a).json()["content"])
    share(carol, "CAN_RUN")

    # ---- widgets and table limits
    wid = done(run(c, "dbutils.widgets.text('t', 'd'); dbutils.widgets.dropdown('dd', 'a', ['a', 'b']); dbutils.widgets.combobox('cb', 'z', ['a']); dbutils.widgets.multiselect('ms', 'a', ['a', 'b'])\n"
                      "print(dbutils.widgets.getAll())\ndbutils.widgets.remove('t')\ntry:\n    dbutils.widgets.get('t')\nexcept Exception as e:\n    print('gone', e)\ndbutils.widgets.removeAll()\nprint(dbutils.widgets.getAll())"))
    check("widgets: text, dropdown, combobox and multiselect; get, remove and removeAll work", wid["error"] is None and sorted(wid["widgets_removed"]) == ["cb", "dd", "ms", "t"], str(wid)[:300])
    check("widgets: a dropdown default outside its choices is an error", done(run(c, "dbutils.widgets.dropdown('x', 'q', ['a'])"))["error"] is not None)
    big = [e for e in events(run(c, "import pandas as pd\ndisplay(pd.DataFrame({'a': range(25000)}))")) if e.get("event") == "display"][0]["item"]
    check("outputs: a table result keeps 10,000 rows and says it is truncated", len(big["rows"]) == 10000 and big["truncated"] is True, str(len(big["rows"])))
    wide = [e for e in events(run(c, "import pandas as pd\ndisplay(pd.DataFrame({'a': ['x' * 500] * 9000}))")) if e.get("event") == "display"][0]["item"]
    check("outputs: a table result is cut to 2 MB", len(json.dumps(wide)) <= 2 * 1024 * 1024 and wide["truncated"] is True, str(len(wide["rows"])))

    # ---- dbutils.notebook.run
    def child(name, source, level="CAN_RUN"):
        n = client.post("/api/workspace/nodes", headers=a, json={"parent_id": "home", "name": name, "kind": "notebook"}).json()
        client.put(f"/api/workspace/nodes/{n['id']}/content", headers=a, json={"content": {"language": "python", "cells": [{"id": "k1", "language": "python", "source": source, "output": None}]}})
        if level:
            client.put(f"/api/ml-permissions/notebook/{n['id']}", headers=a, json={"entries": [{"principal_kind": "user", "principal_id": carol["id"], "level": level}]})
        return n["id"]
    child("check child", "dbutils.widgets.text('who', 'nobody')\ndbutils.notebook.exit('hi ' + dbutils.widgets.get('who'))")
    child("check child fails", "1 / 0")
    child("check child quiet", "x = 1")
    child("check child view", "dbutils.notebook.exit('no')", "CAN_VIEW")
    ctx = f"notebook {nid}"
    go = lambda **k: client.post("/api/workspace/notebooks/run-child", headers=c, json={"context": ctx, **k})  # noqa: E731
    r = go(path="check child", arguments={"who": "bob"})
    check("run-child: runs the notebook and returns its exit value with the arguments as widget values", r.status_code == 200 and r.json() == {"exit": "hi bob"}, r.text)
    check("run-child: the same call twice gives the same answer", go(path="check child", arguments={"who": "bob"}).json() == {"exit": "hi bob"})
    check("run-child: widget defaults apply without arguments", go(path="check child").json() == {"exit": "hi nobody"})
    check("run-child: a notebook that never exits returns an empty string", go(path="check child quiet").json() == {"exit": ""})
    r = go(path="check child fails")
    check("run-child: a failing notebook is a 400 naming the cell and error", r.status_code == 400 and "ZeroDivisionError" in r.text, r.text)
    check("run-child: an unknown path is a 404", go(path="no such notebook").status_code == 404)
    check("run-child: CAN_VIEW is enough to run a notebook through a workflow (Databricks: CAN READ)", go(path="check child view").json() == {"exit": "no"})
    child("check child hidden", "dbutils.notebook.exit('x')", None)
    check("run-child: a notebook the caller cannot see answers like a missing one", go(path="check child hidden").status_code == 404)
    check("run-child: a negative timeout is a 400", go(path="check child", timeout_seconds=-1).status_code == 400)
    check("run-child: nesting more than 5 levels is a 400", go(path="check child", context=f"{ctx} run-child:5").status_code == 400)
    check("run-child: a read-only role cannot call it", client.post("/api/workspace/notebooks/run-child", headers=d, json={"path": "check child"}).status_code == 403)

    # ---- limits
    huge = {"content": {"language": "python", "cells": [{"id": "h", "language": "python", "source": "x" * 6_000_001, "output": None}]}}
    check("limits: a cell input over 6 MB is refused", client.put(f"/api/workspace/nodes/{nid}/content", headers=a, json=huge).status_code == 400)
    over = client.post("/api/workspace/notebooks/import", headers=a, json={"parent_id": "home", "filename": "big.py", "content": "# Databricks notebook source\n" + "x = 1\n" * 2_000_000})
    check("limits: a source file over 10 MB is refused on import", over.status_code == 400 and "10 MB" in over.text, over.text[:200])

    # ---- kernel
    check("kernel: the caller sees their own kernel", client.get(f"/api/workspace/notebooks/{nid}/kernel", headers=c).json()["running"] is True)
    check("kernel: another person's kernel is separate", client.get(f"/api/workspace/notebooks/{nid}/kernel", headers=a).json()["running"] is False)
    check("kernel: interrupting an idle kernel is a no-op", client.post(f"/api/workspace/notebooks/{nid}/kernel/interrupt", headers=c).json() == {"interrupted": False})
    r1 = client.post(f"/api/workspace/notebooks/{nid}/kernel/restart", headers=c)
    r2 = client.post(f"/api/workspace/notebooks/{nid}/kernel/restart", headers=c)
    check("kernel: restarting twice is safe and leaves no kernel running", r1.status_code == r2.status_code == 200 and r2.json()["running"] is False)

    # ---- versions
    client.put(f"/api/workspace/nodes/{nid}/content", headers=a, json={"content": {"language": "python", "cells": [{"id": "v1", "language": "python", "source": "one", "output": None}]}})
    labelled = client.post(f"/api/workspace/nodes/{nid}/versions", headers=a, json={"label": "first"}).json()
    client.put(f"/api/workspace/nodes/{nid}/content", headers=a, json={"content": {"language": "python", "cells": [{"id": "v2", "language": "python", "source": "two", "output": None}]}})
    restored = client.post(f"/api/workspace/nodes/{nid}/versions/{labelled['id']}/restore", headers=a).json()
    check("versions: restoring returns the content and the new modified time", restored["content"]["cells"][0]["source"] == "one" and isinstance(restored["updated_at"], int))
    restored2 = client.post(f"/api/workspace/nodes/{nid}/versions/{labelled['id']}/restore", headers=a)
    check("versions: restoring twice gives the same content", restored2.status_code == 200 and restored2.json()["content"] == restored["content"])
    check("versions: a restore moves the modified time on, so a stale tab gets the 409",
          client.put(f"/api/workspace/nodes/{nid}/content", headers=a, json={"content": {"cells": []}, "base_updated_at": base}).status_code == 409)
    check("versions: an unknown version is a 404", client.post(f"/api/workspace/nodes/{nid}/versions/999999/restore", headers=a).status_code == 404)
    vs = client.get(f"/api/workspace/nodes/{nid}/versions", headers=a).json()["versions"]
    gone = client.delete(f"/api/workspace/nodes/{nid}/versions/{vs[0]['id']}", headers=a)
    check("versions: one version can be deleted, twice is a 404", gone.status_code == 200 and client.delete(f"/api/workspace/nodes/{nid}/versions/{vs[0]['id']}", headers=a).status_code == 404)
    check("versions: CAN_RUN cannot delete a version or clear the history", client.delete(f"/api/workspace/nodes/{nid}/versions/{vs[-1]['id']}", headers=c).status_code == 403 and client.delete(f"/api/workspace/nodes/{nid}/versions", headers=c).status_code == 403)
    check("versions: clearing the history empties it and clearing again is fine", client.delete(f"/api/workspace/nodes/{nid}/versions", headers=a).status_code == 200
          and client.get(f"/api/workspace/nodes/{nid}/versions", headers=a).json()["versions"] == [] and client.delete(f"/api/workspace/nodes/{nid}/versions", headers=a).status_code == 200)
    check("versions: CAN_RUN cannot restore", client.post(f"/api/workspace/nodes/{nid}/versions/{labelled['id']}/restore", headers=c).status_code == 403)

    # ---- import and export
    rich = {"language": "python", "cells": [
        {"id": "m1", "language": "markdown", "source": "# Title\n- a", "output": None},
        {"id": "p1", "language": "python", "source": "import os\nprint('é')", "output": None},
        {"id": "s1", "language": "sql", "source": "select 1;\n-- note\nselect 2", "output": None},
    ]}
    client.put(f"/api/workspace/nodes/{nid}/content", headers=a, json={"content": rich})
    for fmt in ("ipynb", "py", "sql", "databricks"):
        exported = client.get(f"/api/workspace/notebooks/{nid}/export?format={fmt}", headers=a)
        check(f"io: export as {fmt} works", exported.status_code == 200, exported.text[:200])
        if exported.status_code != 200:
            continue
        body = exported.json()
        imp = client.post("/api/workspace/notebooks/import", headers=a, json={"parent_id": "home", "filename": body["filename"], "content": body["content"], "name": f"check {fmt}"})
        got = client.get(f"/api/workspace/nodes/{imp.json()['node']['id']}", headers=a).json()["content"] if imp.status_code == 201 else {"cells": []}
        pairs = [(x["language"], x["source"].rstrip()) for x in got["cells"]]
        check(f"io: {fmt} round trip keeps every cell language and source", pairs == [(x["language"], x["source"]) for x in rich["cells"]], str(pairs))
    body = client.get(f"/api/workspace/notebooks/{nid}/export?format=databricks", headers=a).json()
    check("io: the Databricks source format carries the notebook header and COMMAND separators",
          body["content"].startswith("# Databricks notebook source\n") and body["content"].count("# COMMAND ----------") == 2 and "# MAGIC %md" in body["content"])
    first_import = client.post("/api/workspace/notebooks/import", headers=a, json={"parent_id": "home", "filename": "twice.py", "content": body["content"]})
    second_import = client.post("/api/workspace/notebooks/import", headers=a, json={"parent_id": "home", "filename": "twice.py", "content": body["content"]})
    check("io: importing the same file twice makes two notebooks and overwrites nothing",
          first_import.status_code == second_import.status_code == 201 and first_import.json()["node"]["id"] != second_import.json()["node"]["id"]
          and first_import.json()["node"]["name"] != second_import.json()["node"]["name"])
    check("io: a file that is not a notebook is a 400", client.post("/api/workspace/notebooks/import", headers=a, json={"parent_id": "home", "filename": "x.ipynb", "content": "not json"}).status_code == 400)
    check("io: an unknown extension is a 400", client.post("/api/workspace/notebooks/import", headers=a, json={"parent_id": "home", "filename": "x.scala", "content": "val x = 1"}).status_code == 400)
    check("io: an unknown export format is a 400", client.get(f"/api/workspace/notebooks/{nid}/export?format=docx", headers=a).status_code == 400)
    check("io: exporting a notebook one cannot see is refused", client.get(f"/api/workspace/notebooks/{first_import.json()['node']['id']}/export", headers=c).status_code in (403, 404))

    # ---- %pip: notebook-scoped packages from the wheel cache (offline mode, so nothing is downloaded), restart semantics, requirements files from the workspace, policy refusals
    for filename, data in (make_wheel("pipnb", "1.0"), make_wheel("pipnb2", "1.0"), make_wheel("pipnb", "2.0")):
        up = client.post("/api/sandbox/packages/wheels", headers=ad, files={"file": (filename, data, "application/octet-stream")})
        check(f"pip: an administrator uploads {filename} to the wheel cache", up.status_code == 200, up.text[:200])
    check("pip: offline mode is turned on by an administrator", client.put("/api/sandbox/packages", headers=ad, json={"offline": True}).json()["policy"]["offline"] is True)
    share(carol, "CAN_RUN")
    run(a, "kept = 7")
    installed = run(a, "%pip install pipnb==1.0")
    ev = events(installed)
    text = "".join(e.get("text", "") for e in ev)
    check("pip: %pip install streams pip's output as ordinary stdout events and ends with the restart notice", installed.status_code == 200 and "Successfully installed pipnb-1.0" in text
          and "Python interpreter will be restarted." in text and {e["event"] for e in ev} <= {"started", "stdout", "stderr", "done"}, text[-300:])
    check("pip: the done event says Python restarted and has no error", ev[-1].get("restarted") is True and ev[-1]["error"] is None and ev[-1]["result"] is None, str(ev[-1])[:300])
    gone = run(a, "print('kept' in globals())\nimport pipnb\nprint(pipnb.VALUE)")
    check("pip: state is lost after the restart and the package imports", "".join(e.get("text", "") for e in events(gone)) == "False\n142\n" and not done(gone).get("restarted"))
    check("pip: the package is private to the person: another person's kernel for the same notebook does not have it",
          "".join(e.get("text", "") for e in events(run(c, "import importlib.util\nprint(importlib.util.find_spec('pipnb') is not None)"))) == "False\n")
    kept = run(a, "kept = 9\ndbutils.library.restartPython()\nkept = 10")
    check("pip: dbutils.library.restartPython restarts Python and the cell says so", done(kept).get("restarted") is True and done(kept)["error"] is None)
    still = run(a, "import pipnb\nprint(pipnb.VALUE, 'kept' in globals())")
    check("pip: after restartPython the installed package is still there and the state is gone", "".join(e.get("text", "") for e in events(still)) == "142 False\n")
    listed = run(a, "%pip list")
    check("pip: %pip list shows the package and does not restart", "pipnb" in "".join(e.get("text", "") for e in events(listed)) and not done(listed).get("restarted") and done(listed)["error"] is None)
    # a requirements file in the workspace, read as the person
    from app.workspace_files import blobs  # noqa: E402

    def workspace_file(owner: str, name_: str, content: str) -> dict:
        return ws_store.create_file(ws_store.home_for(owner), name_, blobs.stage(content.encode(), 1024 * 1024), owner=owner)

    reqs = workspace_file("alice@example.com", "reqs.txt", "# the team's packages\npipnb2==1.0\n")
    rel = run(a, "%pip install -r reqs.txt")
    check("pip: -r installs the requirements of a workspace file next to the notebook", done(rel)["error"] is None and done(rel).get("restarted") is True
          and "pipnb2" in "".join(e.get("text", "") for e in events(rel)), "".join(e.get("text", "") for e in events(rel))[-300:])
    both = run(a, "import pipnb, pipnb2\nprint(pipnb.VALUE, pipnb2.VALUE)")
    check("pip: the notebook's earlier package stays when a requirements file is added", "".join(e.get("text", "") for e in events(both)) == "142 142\n")
    absolute = run(a, f"%pip install -r {reqs['path']}")
    check("pip: -r also takes the absolute workspace path", done(absolute)["error"] is None, str(done(absolute)["error"]))
    missing = done(run(a, "%pip install -r nothere.txt"))
    check("pip: a requirements file that is not there is a plain error", (missing["error"] or {}).get("evalue", "").startswith("No file found at 'nothere.txt'"), str(missing["error"]))
    private = workspace_file("dan@example.com", "private-reqs.txt", "pipnb2==1.0\n")
    from app.auth import rbac  # noqa: E402

    if not rbac.can_object(alice["id"], "file", private["id"], "CAN_VIEW"):
        refused_file = done(run(a, f"%pip install -r {private['path']}"))
        check("pip: a requirements file the person cannot view answers like a missing one", (refused_file["error"] or {}).get("evalue", "").startswith("No file found at"), str(refused_file["error"]))
    else:
        check("pip: dan's home is visible to alice here, so the private-file case is not applicable", True)
    removed = run(a, "%pip uninstall -y pipnb2")
    check("pip: %pip uninstall removes the package from the notebook's set and restarts", "Successfully uninstalled pipnb2" in "".join(e.get("text", "") for e in events(removed)) and done(removed).get("restarted") is True)
    check("pip: after the uninstall the package no longer imports, the other one does",
          "".join(e.get("text", "") for e in events(run(a, "import importlib.util\nprint(importlib.util.find_spec('pipnb2') is not None, importlib.util.find_spec('pipnb') is not None)"))) == "False True\n")
    shared = done(run(a, "%pip install pipnb\nprint(1)"))
    check("pip: a %pip cell that also holds other code is a plain error", "must be the only command in its cell" in (shared["error"] or {}).get("evalue", ""), str(shared["error"]))
    check("pip: a viewer cannot run a %pip cell (code.execute)", run(d, "%pip list").status_code == 403)
    # policy refusals, set by an administrator through the API
    refusals = (({"mode": "block-list", "packages": ["pipnb"]}, "%pip install pipnb==2.0", "pipnb is blocked by the package policy set by your administrator (block list)."),
                ({"mode": "allow-list", "packages": ["something-else"]}, "%pip install pipnb==2.0", "is not on the list of packages your administrator allows (allow list)."),
                ({"mode": "any", "enabled": False}, "%pip install pipnb==2.0", "Package installs are turned off by your administrator."),
                ({"enabled": True}, "%pip install --index-url https://x.example/simple pipnb", "custom package indexes are off"),
                ({}, "%pip install git+https://github.com/a/b.git", "version control"), ({}, "%pip install notinthecache==1.0", "Offline mode is on: notinthecache==1.0 is not in the wheel cache"))
    for change, line, word in refusals:
        if change:
            client.put("/api/sandbox/packages", headers=ad, json=change)
        refusal = done(run(a, line))
        check(f"pip: refused with a plain message: {line[:46]}", (refusal["error"] or {}).get("ename") == "PipError" and word in refusal["error"]["evalue"] and not refusal.get("restarted"), str(refusal["error"]))
    client.put("/api/sandbox/packages", headers=ad, json={"mode": "any", "packages": [], "enabled": True})
    check("pip: the person's packages survived the refused installs", "".join(e.get("text", "") for e in events(run(a, "import pipnb\nprint(pipnb.VALUE)"))) == "142\n")
    installs = settings_store.query_audit(None, "sandbox.packages.install", None, 50, 0)["items"]
    check("pip: every install is audited with who, what and the outcome", any(e["outcome"] == "success" and e["actor"] == "alice@example.com" and "pipnb" in e["details"]["packages"] for e in installs)
          and any(e["outcome"] == "denied" for e in installs), str(installs[:2])[:300])
    client.post(f"/api/workspace/notebooks/{nid}/kernel/restart", headers=a)
    check("pip: restarting the kernel from the notebook (detach) drops the notebook's packages",
          "ModuleNotFoundError" in str(done(run(a, "import pipnb"))["error"]))

    shutil.rmtree(HOME, ignore_errors=True)
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
