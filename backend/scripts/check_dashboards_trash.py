#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the dashboard Trash with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_dashboards_trash.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME:

  levels      deleting, restoring and deleting for good need CAN_MANAGE (a read-only role is refused whatever its list says), a person with no access gets 403
  twice       a second delete, restore or permanent delete answers 404 and changes nothing
  hidden      a trashed dashboard is gone from lists, favorites, Home, Recents, the workspace folder and Discover, and shows in the workspace Trash
  refused     it cannot be opened, edited, published, refreshed, cloned, exported, scheduled or subscribed to (404 "in the Trash") by people who could see it
  schedules   they are paused (not deleted) while trashed, a restore resumes exactly the ones that were running, the scheduler never claims them
  for good    permanent delete, Empty Trash and the 30 day sweep remove schedules, viewer list and access list; the sweep runs through a time hook
  readers     the other readers of dashboards (environment promotion, onboarding counts, the resolver) ignore a trashed one
"""
import os
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-dash-trash-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app import dashboard_refresh  # noqa: E402
from app.main import app  # noqa: E402
from app.routers import discover  # noqa: E402
from app.routers import jobs as jobs_router  # noqa: E402
from app.stores import dashboards as store  # noqa: E402
from app.stores import jobs as jobs_store  # noqa: E402
from app.stores import notify as notify_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402
from app.stores import workspace, workspace_items  # noqa: E402

failures: list[str] = []
DAY = 86_400_000


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    token = settings_store.create_token(p["id"], creator=p, comment="trash check", lifetime_days=1, all_permissions=True, allow_admin=False)[1]
    return p, {"Authorization": f"Bearer {token}"}


def definition(name: str = "Sales overview") -> dict:
    return {"version": 2, "datasets": [{"id": "d1", "name": "numbers", "sql": "select 1 as a", "catalog": "", "schema": "", "params": []}],
            "pages": [{"id": "p1", "name": name, "widgets": []}], "global_filters": [], "settings": {"canvas_width": "fluid"}}


def main() -> int:
    client = TestClient(app)
    alice, a = person("alice@example.com", "Editor")
    bob, b = person("bob@example.com", "Analyst")
    carol, c = person("carol@example.com", "Analyst")
    vera, v = person("vera@example.com", "Viewer")
    def make(headers: dict, name: str, published: bool = True) -> str:
        did = client.post("/api/dashboards", headers=headers, json={"name": name, "draft": definition()}).json()["id"]
        if published:
            client.post(f"/api/dashboards/{did}/publish", headers=headers, json={"credentials": "publisher"})
        return did

    def share(headers: dict, did: str, entries: list) -> None:
        r = client.put(f"/api/ml-permissions/dashboard/{did}", headers=headers, json={"entries": [
            {"principal_kind": "user", "principal_id": who["id"], "level": level} for who, level in entries]})
        assert r.status_code == 200, r.text

    def schedule(headers: dict, did: str, name: str, paused: bool = False) -> int:
        r = client.post(f"/api/dashboards/{did}/schedules", headers=headers, json={"name": name, "cron": "0 8 * * *", "timezone": "UTC", "paused": paused})
        assert r.status_code == 200, r.text
        return r.json()["id"]

    trash = lambda h, did: client.delete(f"/api/dashboards/{did}", headers=h)  # noqa: E731
    restore = lambda h, did: client.post(f"/api/workspace/items/dashboard/{did}/restore", headers=h)  # noqa: E731
    purge = lambda h, did: client.delete(f"/api/workspace/nodes/{did}", headers=h)  # noqa: E731
    ids = lambda r, key="dashboards": [d["id"] for d in r.json()[key]]  # noqa: E731
    in_trash = lambda r: r.status_code == 404 and "in the Trash" in r.json().get("detail", "")  # noqa: E731
    trashed_listing = lambda h: [i["id"] for i in client.get("/api/workspace/nodes", headers=h, params={"view": "trash", "kind": "dashboard"}).json()["items"]]  # noqa: E731

    # levels -------------------------------------------------------------------------------------------------------------------------
    x = make(a, "Matrix")
    for level, delete_code in (("CAN_VIEW", 403), ("CAN_RUN", 403), ("CAN_EDIT", 403)):
        share(a, x, [(bob, level), (vera, "CAN_MANAGE")])
        r = trash(b, x)
        check(f"levels: {level} cannot move a dashboard to the Trash ({delete_code})", r.status_code == delete_code and client.get(f"/api/dashboards/{x}", headers=b).status_code == 200, r.text[:160])
    check("levels: a read-only role is refused even with CAN_MANAGE on the list (403)", trash(v, x).status_code == 403 and client.get(f"/api/dashboards/{x}", headers=a).status_code == 200)
    check("levels: a person with no access is refused (403)", trash(c, x).status_code == 403)
    share(a, x, [(bob, "CAN_MANAGE")])
    r = trash(b, x)
    check("levels: CAN_MANAGE moves it to the Trash (200)", r.status_code == 200 and r.json()["trashed"] is True and isinstance(r.json()["trashed_at"], int), r.text[:160])
    check("levels: the person who trashed it is recorded", store.summary(x, trashed=True)["trashed_by"] == "bob@example.com")

    # twice --------------------------------------------------------------------------------------------------------------------------
    again = trash(b, x)
    check("twice: a second delete answers 404 'in the Trash'", in_trash(again), again.text[:160])
    check("twice: ... also for the owner", in_trash(trash(a, x)))
    check("twice: ... a person with no access still gets 403, not the 404 that would reveal it", trash(c, x).status_code == 403)
    check("twice: the generic workspace route says the same", in_trash(client.post(f"/api/workspace/items/dashboard/{x}/trash", headers=a)))

    # restore levels -----------------------------------------------------------------------------------------------------------------
    share(a, x, [(bob, "CAN_EDIT"), (vera, "CAN_MANAGE")])
    check("levels: CAN_EDIT cannot restore (403)", restore(b, x).status_code == 403)
    check("levels: a read-only role cannot restore (403)", restore(v, x).status_code == 403)
    check("levels: a person with no access cannot restore (403)", restore(c, x).status_code == 403)
    check("levels: CAN_EDIT cannot delete it for good (403)", purge(b, x).status_code == 403)
    check("levels: a read-only role cannot delete it for good (403)", purge(v, x).status_code == 403)
    check("levels: ... and it is still in the Trash", store.is_trashed(x))
    r = restore(a, x)
    check("levels: the owner restores it (200), trashed_at is empty again", r.status_code == 200 and r.json()["trashed_at"] is None, r.text[:160])
    check("levels: restoring twice answers 404 and changes nothing", restore(a, x).status_code == 404 and client.get(f"/api/dashboards/{x}", headers=a).status_code == 200)
    check("levels: a live dashboard cannot be deleted for good (not 200)", purge(a, x).status_code != 200 and client.get(f"/api/dashboards/{x}", headers=a).status_code == 200)

    # hidden and refused -------------------------------------------------------------------------------------------------------------
    y = make(a, "Quarterly revenue")
    share(a, y, [(bob, "CAN_VIEW")])
    client.patch(f"/api/dashboards/{y}", headers=a, json={"starred": True})
    client.get(f"/api/dashboards/{y}", headers=a)  # opened once: Recents and Popular know it
    client.put(f"/api/notifications/dashboards/{y}/viewers", headers=a, json={"users": [bob["id"]], "groups": [], "emails": [], "on_refresh": False})
    sid_run = schedule(a, y, "daily")
    sid_off = schedule(a, y, "weekly, paused by its owner", paused=True)
    check("hidden: a live dashboard is in the list, favorites and Home", y in ids(client.get("/api/dashboards", headers=a)) and y in ids(client.get("/api/dashboards", headers=a, params={"favorites": "true"}))
          and y in client.get("/api/home", headers=a).text)
    level = lambda h: next(d["my_level"] for d in client.get("/api/dashboards", headers=h).json()["dashboards"] if d["id"] == y)  # noqa: E731
    share(a, y, [(bob, "CAN_VIEW"), (vera, "CAN_MANAGE")])
    check("hidden: the list says what each person may do (my_level), so the buttons follow it", level(a) == "CAN_MANAGE" and level(b) == "CAN_VIEW" and level(v) == "CAN_VIEW", f"{level(a)} {level(b)} {level(v)}")
    share(a, y, [(bob, "CAN_EDIT")])
    check("hidden: ... CAN_EDIT is CAN_EDIT", level(b) == "CAN_EDIT")
    share(a, y, [(bob, "CAN_VIEW")])
    r = trash(a, y)
    check("hidden: the owner moves it to the Trash (200)", r.status_code == 200)
    check("hidden: it is gone from the list, search, favorites and popular", all(y not in ids(client.get("/api/dashboards", headers=a, params=p))
                                                                              for p in ({}, {"q": "quarterly"}, {"favorites": "true"}, {"popular": "true"}, {"published": "true"})))
    check("hidden: ... and for a person it was shared with", y not in ids(client.get("/api/dashboards", headers=b)))
    home = client.get("/api/home", headers=a).text + client.get("/api/home/recents", headers=a).text
    check("hidden: ... and from Home and Recents", y not in home)
    folder = client.get("/api/workspace/nodes", headers=a, params={"view": "folder", "parent": "home", "recursive": "true"}).json()["items"]
    check("hidden: ... and from the workspace folder and favorites listings", y not in [i["id"] for i in folder]
          and y not in [i["id"] for i in client.get("/api/workspace/nodes", headers=a, params={"view": "favorites"}).json()["items"]])
    check("hidden: it is in the workspace Trash for the owner and a person who can view it, not for a stranger",
          y in trashed_listing(a) and y in trashed_listing(b) and y not in trashed_listing(c), f"{trashed_listing(a)} {trashed_listing(b)} {trashed_listing(c)}")
    item = next(i for i in client.get("/api/workspace/nodes", headers=a, params={"view": "trash", "kind": "dashboard"}).json()["items"] if i["id"] == y)
    check("hidden: the Trash row carries the time and the folder it comes back to", item["trashed_at"] and item["origin_path"].startswith("/Users/alice@example.com"), str(item))
    rows = lambda h: {i["id"]: i for i in client.get("/api/workspace/nodes", headers=h, params={"view": "trash", "kind": "dashboard"}).json()["items"]}  # noqa: E731
    check("hidden: the Trash tells each person whether they may restore or delete for good (can_manage)", rows(a)[y]["can_manage"] is True and rows(b)[y]["can_manage"] is False, f"{rows(a)[y].get('can_manage')} {rows(b)[y].get('can_manage')}")
    check("hidden: Discover does not index it", y not in [r["asset_id"].split(":", 1)[1] for r in discover._collect_dashboards()])
    check("hidden: the store's own listings skip it (lists, Home, counts)",
          y not in [d["id"] for d in store.list_dashboards()] and y not in [d["id"] for d in store.resources("recent", 100)] and store.counts()["total"] == 1,
          str(store.counts()))

    base = f"/api/dashboards/{y}"
    refused = {
        "open (GET)": client.get(base, headers=a), "rename (PATCH)": client.patch(base, headers=a, json={"name": "x"}), "star (PATCH)": client.patch(base, headers=b, json={"starred": True}),
        "save the draft (PUT)": client.put(f"{base}/draft", headers=a, json={"draft": definition()}), "publish": client.post(f"{base}/publish", headers=a, json={"credentials": "publisher"}),
        "unpublish": client.delete(f"{base}/publish", headers=a), "export": client.get(f"{base}/export", headers=a), "clone": client.post(f"{base}/duplicate", headers=a),
        "refresh a dataset (published)": client.post(f"{base}/datasets/d1/run", headers=b, json={"version": "published"}),
        "refresh a dataset (draft)": client.post(f"{base}/datasets/d1/run", headers=a, json={"version": "draft"}),
        "list schedules": client.get(f"{base}/schedules", headers=a), "add a schedule": client.post(f"{base}/schedules", headers=a, json={"name": "n", "cron": "0 9 * * *", "timezone": "UTC"}),
        "change a schedule": client.patch(f"{base}/schedules/{sid_run}", headers=a, json={"paused": False}), "run a schedule now": client.post(f"{base}/schedules/{sid_run}/run", headers=a),
        "subscribe": client.put(f"{base}/schedules/{sid_run}/subscription", headers=b), "viewer list": client.get(f"/api/notifications/dashboards/{y}/viewers", headers=a),
    }
    check("refused: nothing works on a trashed dashboard (404 'in the Trash')", all(in_trash(r) for r in refused.values()), str({k: (r.status_code, r.text[:60]) for k, r in refused.items() if not in_trash(r)}))
    check("refused: the workspace clone route refuses it too (404)", client.post(f"/api/workspace/items/dashboard/{y}/clone", headers=a, json={}).status_code == 404)
    check("refused: a person with no access still gets 403 for the same calls", client.get(base, headers=c).status_code == 403 and client.post(f"{base}/duplicate", headers=c).status_code == 403)
    check("refused: the workspace item view still shows it (to restore it)", client.get(f"/api/workspace/items/dashboard/{y}", headers=a).json()["trashed_at"] is not None)
    check("refused: its schedule task fails with the reason instead of refreshing",
          dashboard_refresh.run_dashboard_task({"dashboard_id": y, "subscribers": [], "subject": "", "use_filters": False, "filter_values": {}}, lambda _l: None, lambda: False)
          == (False, store.IN_TRASH))

    # schedules ----------------------------------------------------------------------------------------------------------------------
    run_job, off_job = jobs_store.get_job(sid_run), jobs_store.get_job(sid_off)
    check("schedules: both still exist, both are paused, neither has a next run",
          run_job is not None and off_job is not None and run_job["schedule"]["paused"] is True and off_job["schedule"]["paused"] is True
          and run_job["next_run_at"] is None and off_job["next_run_at"] is None, str((run_job or {}).get("schedule")))
    with store._connect() as con:
        recorded = con.execute("select trash_paused from dashboards where id = ?", (y,)).fetchone()[0]
    check("schedules: ... only the one that was running is recorded", recorded == f"[{sid_run}]", recorded)
    launched: list[int] = []
    real_launch = jobs_router.launch_run
    jobs_router.launch_run = lambda job, trigger, **kw: launched.append(job["id"]) or 0  # type: ignore[assignment]
    try:
        far = jobs_store.now_ms() + 400 * DAY
        due = [j["id"] for j in jobs_store.due_jobs(far)]
        jobs_router._tick_schedules(far)
    finally:
        jobs_router.launch_run = real_launch
    check("schedules: the scheduler finds none of them due, even a year from now, and launches nothing", sid_run not in due and sid_off not in due and sid_run not in launched and sid_off not in launched, f"{due} {launched}")

    # restore ------------------------------------------------------------------------------------------------------------------------
    check("restore: a person with CAN_VIEW cannot restore (403)", restore(b, y).status_code == 403)
    r = restore(a, y)
    check("restore: the owner restores it (200)", r.status_code == 200 and r.json()["trashed_at"] is None, r.text[:160])
    run_job, off_job = jobs_store.get_job(sid_run), jobs_store.get_job(sid_off)
    check("restore: the schedule that was running runs again with a next run", run_job["schedule"]["paused"] is False and isinstance(run_job["next_run_at"], int) and run_job["next_run_at"] > jobs_store.now_ms(), str(run_job["next_run_at"]))
    check("restore: the one its owner had paused stays paused", off_job["schedule"]["paused"] is True and off_job["next_run_at"] is None)
    check("restore: it is back in the list, favorites and Home, with its star, access list and viewer list",
          y in ids(client.get("/api/dashboards", headers=a)) and y in ids(client.get("/api/dashboards", headers=a, params={"favorites": "true"}))
          and client.get(f"/api/dashboards/{y}", headers=b).status_code == 200 and notify_store.get_viewers(y)["users"] == [bob["id"]])
    check("restore: published runs and schedules work again", client.post(f"{base}/datasets/d1/run", headers=b, json={"version": "published"}).status_code == 200
          and len(client.get(f"{base}/schedules", headers=a).json()["schedules"]) == 2)
    check("restore: restoring again is a 404 and leaves the schedules alone", restore(a, y).status_code == 404 and jobs_store.get_job(sid_run)["schedule"]["paused"] is False)
    trash(a, y)
    trash(a, y)
    restore(a, y)
    check("restore: trash, trash, restore leaves one running schedule (nothing was recorded twice)", jobs_store.get_job(sid_run)["schedule"]["paused"] is False and jobs_store.get_job(sid_off)["schedule"]["paused"] is True)

    # for good -----------------------------------------------------------------------------------------------------------------------
    share(a, y, [(bob, "CAN_MANAGE")])
    trash(a, y)
    check("for good: a person who cannot manage it cannot delete it for good (403)", purge(c, y).status_code == 403 and store.is_trashed(y))
    r = purge(b, y)
    check("for good: CAN_MANAGE deletes it for good (200)", r.status_code == 200 and r.json()["deleted"] == 1, r.text[:160])
    with store._connect() as con:
        left = con.execute("select count(*) from dashboards where id = ?", (y,)).fetchone()[0]
    check("for good: the dashboard, its schedules, viewer list and access list are gone",
          left == 0 and jobs_store.get_job(sid_run) is None and jobs_store.get_job(sid_off) is None and notify_store.get_viewers(y)["users"] == []
          and client.get(f"/api/ml-permissions/dashboard/{y}", headers=a).json().get("entries", []) == [])
    check("for good: doing it twice answers 404", purge(b, y).status_code in (403, 404) and purge(a, y).status_code in (403, 404))

    # Empty Trash: only what the caller manages --------------------------------------------------------------------------------------
    mine, theirs = make(a, "Mine to empty"), make(b, "Bob's, alice may only edit")
    share(b, theirs, [(alice, "CAN_EDIT")])
    trash(a, mine)
    client.post(f"/api/workspace/items/dashboard/{theirs}/trash", headers=b)
    r = client.delete("/api/workspace/trash", headers=a)
    check("for good: Empty Trash answers 200", r.status_code == 200, r.text[:160])
    check("for good: ... her own is gone, bob's stays", not [d for d in store.list_trashed() if d["id"] == mine] and [d for d in store.list_trashed() if d["id"] == theirs], str(store.list_trashed()))
    check("for good: Empty Trash twice deletes nothing more", client.delete("/api/workspace/trash", headers=a).json()["deleted"] == 0)
    check("for good: bob empties his own", client.delete("/api/workspace/trash", headers=b).json()["deleted"] >= 1 and not store.list_trashed())

    # 30 days ------------------------------------------------------------------------------------------------------------------------
    old, fresh = make(a, "Old one"), make(a, "Fresh one")
    sid_old = schedule(a, old, "old schedule")
    trash(a, old)
    trash(a, fresh)
    at = store.summary(old, trashed=True)["trashed_at"]
    check("30 days: at 29 days nothing is deleted", workspace_items.purge_expired(at + 29 * DAY) == 0 and store.is_trashed(old))
    first = workspace_items.purge_expired(at + 31 * DAY)
    check("30 days: after 31 days both are deleted, with the schedule", first == 2 and not store.list_trashed() and jobs_store.get_job(sid_old) is None, f"{first} {store.list_trashed()}")
    check("30 days: running the sweep again deletes nothing", workspace_items.purge_expired(at + 62 * DAY) == 0)

    # readers ------------------------------------------------------------------------------------------------------------------------
    z = make(a, "Promoted")
    trash(a, z)
    from app.env import assets  # noqa: E402
    names = []
    try:
        handler = assets._Dashboards()
        names = [n for n, _ in handler.names()]
    except Exception as e:  # noqa: BLE001
        check("readers: the environment promotion handler lists dashboards", False, repr(e))
    check("readers: environment promotion does not offer a trashed dashboard", "Promoted" not in names, str(names))
    check("readers: the resolver still knows its creator (so restore is authorized)", workspace is not None and store.owner_of(z) == "alice@example.com" and z in store.owner_index())
    restore(a, z)
    check("readers: after a restore it is offered again", store.is_trashed(z) is False and z in [d["id"] for d in store.list_dashboards()])

    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
