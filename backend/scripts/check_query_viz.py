#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the visualizations saved on a query (/api/query-assets/{id}/visualizations), LAKEHOUSE_AUTH=enabled. Exits non-zero on any failure.

    cd backend && uv run python scripts/check_query_viz.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME:

  types      all eighteen types (the nine of the first release and box, cohort, combo, funnel, map, pivot, sankey, sunburst, word cloud) are accepted with a
             realistic config and read back unchanged; the frontend's VizType union, its VIZ_TYPES list and the backend list name the same types
  rejected   an unknown type, a type that is not text, a config that is not an object and an empty name answer 422 or 400 on create and on update, and add nothing
  twice      the same update sent twice answers the same and changes nothing the second time; deleting twice answers 200 then 404; an unknown query answers 404 to an
             administrator and is refused like a private one to everyone else
  old        a config saved by the first release (a bar chart with only its original fields) comes back byte for byte, also after an update that does not send it
  switching  changing a saved chart to a new type and back keeps the config that was sent with each change
  access     no token answers 401; a person with no access to the query is refused; a person who may only view it can list but not create, change or delete;
             an editor and an administrator can do all of it
"""
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import get_args

HOME = tempfile.mkdtemp(prefix="lh-queryviz-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.routers.query_assets import VizType  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def token(p: dict, **kw) -> dict[str, str]:
    kw = kw or {"all_permissions": True, "allow_admin": True}
    return {"Authorization": f"Bearer {settings_store.create_token(p['id'], creator=p, comment='query viz check', lifetime_days=1, **kw)[1]}"}


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    return p, token(p, all_permissions=True, allow_admin=False)


# The first release stored exactly these fields for a bar chart; nothing was ever added to them.
OLD_BAR = {
    "x": "region", "ys": [{"column": "revenue", "agg": "sum"}], "group": None, "size": None, "horizontal": False, "legend": "auto", "legendOrder": "normal",
    "stacking": "stack", "normalize": False, "missing": "zero", "xAxis": {"scale": "auto", "name": "", "hideLabels": False, "hide": False},
    "yAxis": {"scale": "auto", "name": "", "min": "", "max": "", "hide": False}, "series": {}, "colors": {}, "labels": False, "bins": 10, "counterLabel": "",
}

CONFIGS: dict[str, dict] = {
    "bar": OLD_BAR,
    "line": {**OLD_BAR, "x": "day"},
    "area": {**OLD_BAR, "stacking": "group"},
    "pie": {**OLD_BAR, "x": "region", "legend": "bottom"},
    "scatter": {**OLD_BAR, "x": "price", "ys": [{"column": "qty", "agg": "first"}]},
    "bubble": {**OLD_BAR, "x": "price", "ys": [{"column": "qty", "agg": "first"}], "size": "tax"},
    "histogram": {**OLD_BAR, "x": "price", "ys": [], "bins": 20},
    "heatmap": {**OLD_BAR, "x": "region", "group": "status", "scale": "viridis", "heatLabels": False},
    "counter": {**OLD_BAR, "x": None, "ys": [{"column": "revenue", "agg": "avg"}], "counterLabel": "Average revenue"},
    "box": {**OLD_BAR, "x": "region", "ys": [{"column": "revenue", "agg": "first"}], "outliers": False},
    "cohort": {**OLD_BAR, "x": "cohort_month", "group": "months", "size": "size", "ys": [{"column": "active", "agg": "sum"}], "normalize": True, "interval": "month"},
    "combo": {**OLD_BAR, "x": "day", "ys": [{"column": "revenue", "agg": "sum"}, {"column": "orders", "agg": "avg"}],
              "seriesKind": {"SUM(revenue)": "bar", "AVG(orders)": "line"}, "seriesAxis": {"AVG(orders)": "right"}, "series": {"SUM(revenue)": "Revenue"}},
    "funnel": {**OLD_BAR, "x": "step", "ys": [{"column": "users", "agg": "sum"}], "labels": True},
    "map": {**OLD_BAR, "x": "country", "ys": [{"column": "revenue", "agg": "sum"}], "mapMode": "choropleth", "geometry": "us-states", "lat": None, "lon": None, "scale": "greens"},
    "pivot": {**OLD_BAR, "x": None, "pivotRows": ["region"], "pivotCols": ["status"], "ys": [{"column": "revenue", "agg": "sum"}], "pivotTotals": True},
    "sankey": {**OLD_BAR, "x": "source", "group": "target", "ys": [{"column": "flow", "agg": "sum"}]},
    "sunburst": {**OLD_BAR, "x": None, "levels": ["region", "status"], "ys": [{"column": "revenue", "agg": "sum"}]},
    "wordcloud": {**OLD_BAR, "x": "comment", "ys": [], "minLength": 4, "minFrequency": 2},
}


def frontend_types() -> tuple[set[str], set[str]]:
    """The VizType union of frontend/src/components/sql/types.ts and the ids of VIZ_TYPES in viz/model.ts."""
    src = (ROOT.parent / "frontend/src/components/sql/types.ts").read_text()
    union = re.search(r"export type VizType =([^;]*);", src)
    model = (ROOT.parent / "frontend/src/components/sql/viz/model.ts").read_text()
    listed = re.search(r"export const VIZ_TYPES[^=]*=\s*\[(.*?)\n\];", model, re.S)
    return (set(re.findall(r'"(\w+)"', union.group(1))) if union else set(), set(re.findall(r'type: "(\w+)"', listed.group(1))) if listed else set())


def main() -> int:
    client = TestClient(app)
    owner = settings_store.owner()
    settings_store.update_token_policy({"allow_admin_scopes": True})
    admin_h = token(owner)
    alice, a = person("alice@example.com", "Editor")
    bob, b = person("bob@example.com", "Analyst")
    vera, v = person("vera@example.com", "Viewer")

    q = client.post("/api/queries", headers=a, json={"name": "viz check query", "statement": "select 1 as x"}).json()
    base = f"/api/query-assets/{q['id']}/visualizations"

    def listing(h: dict = a) -> list[dict]:
        r = client.get(base, headers=h)
        return r.json() if r.status_code == 200 else []

    backend_types = set(get_args(VizType))
    union, listed = frontend_types()
    check("types: the backend accepts eighteen types", len(backend_types) == 18 and set(CONFIGS) == backend_types, str(sorted(backend_types ^ set(CONFIGS))))
    check("types: the frontend VizType union and the backend list are the same", union == backend_types, str(sorted(union ^ backend_types)))
    check("types: every type is in the editor's VIZ_TYPES, once", listed == backend_types, str(sorted(listed ^ backend_types)))

    created: dict[str, dict] = {}
    for kind, config in CONFIGS.items():
        r = client.post(base, headers=a, json={"name": f"{kind} chart", "type": kind, "config": config})
        ok = r.status_code == 201 and r.json()["type"] == kind and r.json()["config"] == config
        check(f"types: {kind} is created and read back unchanged", ok, f"{r.status_code} {r.text[:160]}")
        if r.status_code == 201:
            created[kind] = r.json()
    stored = {x["type"]: x for x in listing()}
    check("types: the list shows all eighteen in the order they were made", [x["type"] for x in listing()] == list(CONFIGS), str([x["type"] for x in listing()]))
    check("types: reading the list again gives the same configs", all(stored.get(k, {}).get("config") == c for k, c in CONFIGS.items()))

    before = listing()
    for body, label in (({"name": "x", "type": "gauge", "config": {}}, "an unknown type"), ({"name": "x", "type": 7, "config": {}}, "a type that is not text"),
                        ({"name": "x", "type": "box", "config": []}, "a config that is a list"), ({"name": "x", "type": "box", "config": "text"}, "a config that is text"),
                        ({"name": "", "type": "box", "config": {}}, "an empty name"), ({"name": "   ", "type": "box", "config": {}}, "a blank name"),
                        ({"type": "box", "config": {}}, "no name"), ({"name": "x", "config": {}}, "no type")):
        r = client.post(base, headers=a, json=body)
        check(f"rejected: create with {label} answers 422 or 400", r.status_code in (400, 422), f"{r.status_code} {r.text[:120]}")
    box_id = created["box"]["id"]
    for body, label in (({"type": "gauge"}, "an unknown type"), ({"type": None}, "a null type"), ({"config": []}, "a config that is a list"), ({"config": None}, "a null config"),
                        ({"name": ""}, "an empty name"), ({"name": "   "}, "a blank name"), ({"name": None}, "a null name")):
        r = client.patch(f"{base}/{box_id}", headers=a, json=body)
        check(f"rejected: update with {label} answers 422 or 400", r.status_code in (400, 422), f"{r.status_code} {r.text[:120]}")
    check("rejected: nothing was added or changed by the refused calls", listing() == before)

    body = {"name": "box renamed", "type": "funnel", "config": CONFIGS["funnel"]}
    first = client.patch(f"{base}/{box_id}", headers=a, json=body)
    snapshot = listing()
    second = client.patch(f"{base}/{box_id}", headers=a, json=body)
    again = listing()
    strip = lambda items: [{k: x[k] for k in ("id", "name", "type", "config", "position")} for x in items]  # noqa: E731
    check("twice: the update answers the same and the second changes nothing else", first.status_code == 200 and second.status_code == 200
          and {k: first.json()[k] for k in ("id", "name", "type", "config")} == {k: second.json()[k] for k in ("id", "name", "type", "config")} and strip(snapshot) == strip(again)
          and len(again) == len(before), f"{first.status_code} {second.status_code}")
    gone = client.delete(f"{base}/{created['wordcloud']['id']}", headers=a)
    gone_again = client.delete(f"{base}/{created['wordcloud']['id']}", headers=a)
    check("twice: deleting answers 200 then 404 and the list lost exactly one", gone.status_code == 200 and gone_again.status_code == 404 and len(listing()) == len(before) - 1, f"{gone.status_code} {gone_again.status_code}")
    unknown = (("GET", "", None), ("POST", "", {"name": "x", "type": "box", "config": {}}), ("PATCH", "/x", {"name": "y"}), ("DELETE", "/x", None))
    check("twice: an unknown query answers 404 to an administrator on every verb", all(client.request(m, f"/api/query-assets/nope/visualizations{s}", headers=admin_h, json=j).status_code == 404 for m, s, j in unknown))
    check("twice: an unknown query is refused like a private one to an editor", all(client.request(m, f"/api/query-assets/nope/visualizations{s}", headers=a, json=j).status_code in (403, 404) for m, s, j in unknown))
    check("twice: an unknown visualization answers 404", client.patch(f"{base}/nope", headers=a, json={"name": "y"}).status_code == 404)

    bar_id = created["bar"]["id"]
    client.patch(f"{base}/{bar_id}", headers=a, json={"name": "bar renamed"})
    after = next(x for x in listing() if x["id"] == bar_id)
    check("old: a first release bar config comes back byte for byte after an update that did not send it", json.dumps(after["config"], sort_keys=True) == json.dumps(OLD_BAR, sort_keys=True) and after["name"] == "bar renamed")

    line_id = created["line"]["id"]
    to_sankey = client.patch(f"{base}/{line_id}", headers=a, json={"type": "sankey", "config": CONFIGS["sankey"]})
    to_line = client.patch(f"{base}/{line_id}", headers=a, json={"type": "line", "config": CONFIGS["line"]})
    check("switching: a chart changed to a new type and back keeps the config sent with each change", to_sankey.status_code == 200 and to_sankey.json()["type"] == "sankey"
          and to_sankey.json()["config"] == CONFIGS["sankey"] and to_line.json()["type"] == "line" and to_line.json()["config"] == CONFIGS["line"])
    only_type = client.patch(f"{base}/{line_id}", headers=a, json={"type": "map"})
    check("switching: a type change alone keeps the stored config", only_type.status_code == 200 and only_type.json()["type"] == "map" and only_type.json()["config"] == CONFIGS["line"])

    new = {"name": "access probe", "type": "pivot", "config": CONFIGS["pivot"]}
    check("access: no token answers 401 for list, create, update and delete", all(client.request(m, f"{base}{s}", json=j).status_code == 401 for m, s, j in (
        ("GET", "", None), ("POST", "", new), ("PATCH", f"/{bar_id}", {"name": "z"}), ("DELETE", f"/{bar_id}", None))))
    denied = lambda r: r.status_code in (403, 404)  # noqa: E731
    check("access: a person with no access is refused to list, create, update and delete", denied(client.get(base, headers=b)) and denied(client.post(base, headers=b, json=new))
          and denied(client.patch(f"{base}/{bar_id}", headers=b, json={"name": "z"})) and denied(client.delete(f"{base}/{bar_id}", headers=b)))
    client.put(f"/api/ml-permissions/query/{q['id']}", headers=a, json={"entries": [{"principal_kind": "user", "principal_id": vera["id"], "level": "CAN_VIEW"}]})
    count = len(listing())
    check("access: a viewer can list but not create, change or delete", client.get(base, headers=v).status_code == 200 and len(listing(v)) == count
          and denied(client.post(base, headers=v, json=new)) and denied(client.patch(f"{base}/{bar_id}", headers=v, json={"name": "z"})) and denied(client.delete(f"{base}/{bar_id}", headers=v))
          and len(listing()) == count and next(x for x in listing() if x["id"] == bar_id)["name"] == "bar renamed")
    r_edit = client.post(base, headers=a, json=new)
    r_admin = client.post(base, headers=admin_h, json={**new, "name": "admin probe"})
    check("access: the editor and an administrator can create", r_edit.status_code == 201 and r_admin.status_code == 201, f"{r_edit.status_code} {r_admin.status_code}")
    return 0 if not failures else 1


try:
    code = main()
finally:
    shutil.rmtree(HOME, ignore_errors=True)
print(f"\n{len(failures)} failed" if failures else "\nall passed")
sys.exit(code)
