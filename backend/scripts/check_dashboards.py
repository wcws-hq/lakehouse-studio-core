#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for dashboards with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_dashboards.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME:

  levels      CAN_VIEW opens a published dashboard and runs its datasets (Databricks: view, interact, refresh), the draft needs CAN_EDIT, clone needs only CAN_VIEW
  concurrency a stale draft save or publish answers 409 and writes nothing, a fresh revision saves, asking twice is safe
  chart types the cohort, sunburst, wordcloud and map chart types save (twice is safe), an unknown type is refused, a CAN_VIEW person cannot save
  limits      15 pages, 100 datasets and 100 widgets per page are refused with a 400
  search      the list finds page names, widget titles and dataset names
  favorites   a star belongs to the person who set it
  schedules   10 per dashboard, a person subscribes and unsubscribes themselves (also a read-only role), both calls are idempotent, others cannot edit the schedule
"""
import os
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-dashboards-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.stores import jobs as jobs_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    token = settings_store.create_token(p["id"], creator=p, comment="dashboards check", lifetime_days=1, all_permissions=True, allow_admin=False)[1]
    return p, {"Authorization": f"Bearer {token}"}


def definition(datasets: list | None = None, pages: list | None = None) -> dict:
    return {"version": 2, "datasets": datasets if datasets is not None else [{"id": "d1", "name": "numbers", "sql": "select 1 as a", "catalog": "", "schema": "", "params": []}],
            "pages": pages if pages is not None else [{"id": "p1", "name": "Sales overview", "widgets": []}], "global_filters": [], "settings": {"canvas_width": "fluid"}}


def text_widget(i: int, title: str = "") -> dict:
    return {"id": f"w{i}", "type": "text", "title": title, "x": 0, "y": i, "w": 2, "h": 1, "text": "x"}


def main() -> int:
    client = TestClient(app)
    alice, a = person("alice@example.com", "Editor")
    bob, b = person("bob@example.com", "Analyst")
    vera, v = person("vera@example.com", "Viewer")

    made = client.post("/api/dashboards", headers=a, json={"name": "Quarterly", "draft": definition()})
    did = made.json()["id"]
    share = lambda entries: client.put(f"/api/ml-permissions/dashboard/{did}", headers=a, json={"entries": [  # noqa: E731
        {"principal_kind": "user", "principal_id": who["id"], "level": level} for who, level in entries]})
    run = lambda h, version="published": client.post(f"/api/dashboards/{did}/datasets/d1/run", headers=h, json={"version": version})  # noqa: E731

    # levels ------------------------------------------------------------------------------------------------------------------------
    check("levels: an unpublished dashboard has no published run (404)", run(a).status_code == 404)
    check("levels: publish (200)", client.post(f"/api/dashboards/{did}/publish", headers=a, json={"credentials": "publisher"}).status_code == 200)
    check("levels: a person with no access cannot open it (403)", client.get(f"/api/dashboards/{did}", headers=b).status_code == 403)
    check("levels: share CAN_VIEW with the analyst and the viewer role (200)", share([(bob, "CAN_VIEW"), (vera, "CAN_VIEW")]).status_code == 200)
    opened = client.get(f"/api/dashboards/{did}", headers=b)
    check("levels: CAN_VIEW opens it but may not edit it", opened.status_code == 200 and opened.json()["editable"] is False)
    ran = run(b)
    check("levels: CAN_VIEW runs a published dataset (Databricks: CAN VIEW can refresh)", ran.status_code == 200 and ran.json()["rows"] == [[1]], ran.text[:200])
    check("levels: ... also a read-only role", run(v).status_code == 200)
    check("levels: ... but not the draft (403)", run(b, "draft").status_code == 403)
    check("levels: an unknown dataset is a 404", client.post(f"/api/dashboards/{did}/datasets/nope/run", headers=b, json={"version": "published"}).status_code == 404)
    copy = client.post(f"/api/dashboards/{did}/duplicate", headers=b)
    check("levels: CAN_VIEW clones it (200), the copy is the clone maker's own and unpublished",
          copy.status_code == 200 and copy.json()["owner"] == "bob@example.com" and copy.json()["published"] is False, copy.text[:200])
    check("levels: a read-only role cannot clone (403)", client.post(f"/api/dashboards/{did}/duplicate", headers=v).status_code == 403)
    client.put(f"/api/dashboards/{did}/draft", headers=a, json={"draft": definition(pages=[{"id": "p1", "name": "Draft only page", "widgets": []}])})
    clone_of_published = client.get(f"/api/dashboards/{copy.json()['id']}", headers=b).json()["draft"]["pages"][0]["name"]
    check("levels: a viewer's clone is the published version, not the draft", clone_of_published == "Sales overview", clone_of_published)

    # concurrency -------------------------------------------------------------------------------------------------------------------
    rev = client.get(f"/api/dashboards/{did}", headers=a).json()["draft_rev"]
    first = client.put(f"/api/dashboards/{did}/draft", headers=a, json={"draft": definition(), "base_rev": rev})
    check("concurrency: a save on the revision just read succeeds and returns the next one", first.status_code == 200 and first.json()["draft_rev"] == rev + 1, first.text[:200])
    stale = client.put(f"/api/dashboards/{did}/draft", headers=a, json={"draft": definition(pages=[{"id": "p9", "name": "Lost edit", "widgets": []}]), "base_rev": rev})
    check("concurrency: a stale save is refused (409)", stale.status_code == 409, stale.text[:200])
    kept = client.get(f"/api/dashboards/{did}", headers=a).json()
    check("concurrency: ... and nothing was written", kept["draft"]["pages"][0]["name"] == "Sales overview" and kept["draft_rev"] == rev + 1)
    check("concurrency: asking again with the stale revision is refused again (409)",
          client.put(f"/api/dashboards/{did}/draft", headers=a, json={"draft": definition(), "base_rev": rev}).status_code == 409)
    check("concurrency: a publish of a draft someone else changed is refused (409)",
          client.post(f"/api/dashboards/{did}/publish", headers=a, json={"credentials": "publisher", "base_rev": rev}).status_code == 409)
    now = kept["draft_rev"]
    check("concurrency: a publish on the current revision works, twice", all(client.post(f"/api/dashboards/{did}/publish", headers=a, json={"credentials": "publisher", "base_rev": now}).status_code == 200 for _ in range(2)))
    check("concurrency: a save without a revision still works (imports and the API)", client.put(f"/api/dashboards/{did}/draft", headers=a, json={"draft": definition()}).status_code == 200)

    # limits ------------------------------------------------------------------------------------------------------------------------
    pages = [{"id": f"p{i}", "name": f"P{i}", "widgets": []} for i in range(16)]
    check("limits: 15 pages are fine, 16 are refused (400)",
          client.post("/api/dashboards", headers=a, json={"name": "fifteen", "draft": definition(pages=pages[:15])}).status_code == 200
          and client.post("/api/dashboards", headers=a, json={"name": "sixteen", "draft": definition(pages=pages)}).status_code == 400)
    many = [{"id": f"d{i}", "name": f"d{i}", "sql": "select 1", "catalog": "", "schema": "", "params": []} for i in range(101)]
    check("limits: 101 datasets are refused (400)", client.post("/api/dashboards", headers=a, json={"name": "many datasets", "draft": definition(datasets=many)}).status_code == 400)
    widgets = [text_widget(i) for i in range(101)]
    check("limits: 101 widgets on a page are refused (400)",
          client.post("/api/dashboards", headers=a, json={"name": "many widgets", "draft": definition(pages=[{"id": "p1", "name": "P", "widgets": widgets}])}).status_code == 400)

    # chart types -------------------------------------------------------------------------------------------------------------------
    chart_widget = lambda chart: {"id": f"w-{chart}", "type": "visualization", "title": chart, "x": 0, "y": 0, "w": 3, "h": 4, "dataset_id": "d1", "viz": {"chart": chart}}  # noqa: E731
    on_page = lambda *charts: definition(pages=[{"id": "p1", "name": "Charts", "widgets": [chart_widget(c) for c in charts]}])  # noqa: E731
    for chart in ("cohort", "sunburst", "wordcloud", "map"):
        saves = [client.put(f"/api/dashboards/{did}/draft", headers=a, json={"draft": on_page(chart)}) for _ in range(2)]
        check(f"chart types: {chart} is accepted, saving it twice is safe", all(s.status_code == 200 for s in saves), saves[0].text[:200])
    client.put(f"/api/dashboards/{did}/draft", headers=a, json={"draft": on_page("cohort", "sunburst", "wordcloud", "map")})
    kept_types = [w["viz"]["chart"] for w in client.get(f"/api/dashboards/{did}", headers=a).json()["draft"]["pages"][0]["widgets"]]
    check("chart types: a page with all four keeps them in order", kept_types == ["cohort", "sunburst", "wordcloud", "map"], str(kept_types))
    refused = client.put(f"/api/dashboards/{did}/draft", headers=a, json={"draft": on_page("waterfall")})
    check("chart types: a type that does not exist is refused (400) and the draft is untouched", refused.status_code == 400
          and len(client.get(f"/api/dashboards/{did}", headers=a).json()["draft"]["pages"][0]["widgets"]) == 4, refused.text[:200])
    check("chart types: a CAN_VIEW person cannot save one (403)", client.put(f"/api/dashboards/{did}/draft", headers=b, json={"draft": on_page("map")}).status_code == 403)

    # search ------------------------------------------------------------------------------------------------------------------------
    found = lambda q: [d["name"] for d in client.get("/api/dashboards", headers=a, params={"q": q}).json()["dashboards"]]  # noqa: E731
    client.post("/api/dashboards", headers=a, json={"name": "Plain", "draft": definition(
        datasets=[{"id": "d1", "name": "revenue by region", "sql": "select 1", "catalog": "", "schema": "", "params": []}],
        pages=[{"id": "p1", "name": "Margins page", "widgets": [text_widget(1, "Churn counter")]}])})
    check("search: finds a dashboard by dataset name, page name and widget title",
          found("revenue by") == ["Plain"] and found("margins") == ["Plain"] and found("CHURN") == ["Plain"], f"{found('revenue by')} {found('margins')} {found('CHURN')}")
    check("search: the name still matches, % is an ordinary character, nothing matches nonsense", "Quarterly" in found("quarter") and found("%") == [] and found("zzz-none") == [])

    # favorites ---------------------------------------------------------------------------------------------------------------------
    check("favorites: alice stars it (200)", client.patch(f"/api/dashboards/{did}", headers=a, json={"starred": True}).status_code == 200)
    mine = [d["id"] for d in client.get("/api/dashboards", headers=a, params={"favorites": "true"}).json()["dashboards"]]
    check("favorites: it is in her favorites", mine == [did], str(mine))
    check("favorites: it is not bob's favorite and not starred for him",
          client.get("/api/dashboards", headers=b, params={"favorites": "true"}).json()["dashboards"] == []
          and client.get(f"/api/dashboards/{did}", headers=b).json()["starred"] is False)
    check("favorites: starring twice is safe", client.patch(f"/api/dashboards/{did}", headers=a, json={"starred": True}).json()["starred"] is True)

    # schedules ---------------------------------------------------------------------------------------------------------------------
    sched = client.post(f"/api/dashboards/{did}/schedules", headers=a, json={"name": "daily", "cron": "0 8 * * *", "timezone": "UTC"})
    sid = sched.json()["id"]
    sub = lambda h, method: client.request(method, f"/api/dashboards/{did}/schedules/{sid}/subscription", headers=h)  # noqa: E731
    check("schedules: create (200)", sched.status_code == 200 and sched.json()["subscribed"] is False)
    check("schedules: CAN_VIEW subscribes herself (200), asking twice is safe", sub(b, "PUT").json()["subscribed"] is True and sub(b, "PUT").json()["subscribed"] is True)
    check("schedules: a read-only role subscribes too (Databricks consumer access)", sub(v, "PUT").status_code == 200)
    listed = client.get(f"/api/dashboards/{did}/schedules", headers=a).json()["schedules"][0]["subscribers"]
    check("schedules: editors see each address once", sorted(listed) == ["bob@example.com", "vera@example.com"], str(listed))
    seen = client.get(f"/api/dashboards/{did}/schedules", headers=b).json()["schedules"][0]
    check("schedules: a viewer learns only whether she is subscribed, never who else is", seen["subscribers"] == [] and seen["subscribed"] is True)
    check("schedules: unsubscribing twice is safe", sub(b, "DELETE").json()["subscribed"] is False and sub(b, "DELETE").json()["subscribed"] is False)
    stamp = jobs_store.get_job(sid)["updated_at"]
    jobs_store.set_next_run(sid, 1)  # a fire that is already due
    same = client.patch(f"/api/dashboards/{did}/schedules/{sid}", headers=a, json={"cron": "0 8 * * *", "timezone": "UTC", "paused": False})
    check("schedules: a PATCH that changes nothing writes nothing (updated_at and a due next run stay)",
          same.status_code == 200 and jobs_store.get_job(sid)["updated_at"] == stamp and jobs_store.get_job(sid)["next_run_at"] == 1, same.text[:200])
    check("schedules: a viewer cannot edit the schedule (403)", client.patch(f"/api/dashboards/{did}/schedules/{sid}", headers=b, json={"paused": True}).status_code == 403)
    check("schedules: an unknown schedule is a 404", client.put(f"/api/dashboards/{did}/schedules/99999/subscription", headers=b).status_code == 404)
    codes = [client.post(f"/api/dashboards/{did}/schedules", headers=a, json={"name": f"s{i}", "cron": f"{i} 9 * * *", "timezone": "UTC"}).status_code for i in range(10)]
    check("schedules: a dashboard holds 10 schedules, the 11th is refused (400)", codes == [200] * 9 + [400], str(codes))

    # the original stays unchanged by all of the above
    check("the dashboard itself is untouched by clones and subscriptions", client.get(f"/api/dashboards/{did}", headers=a).json()["owner"] == "alice@example.com")

    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
