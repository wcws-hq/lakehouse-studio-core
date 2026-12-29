#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for dashboard files (Databricks `.lvdash.json`) with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_dashboards_lvdash.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME and the hand written Databricks style file
scripts/fixtures/sales.lvdash.json (written from docs.databricks.com: datasets with queryLines and parameters, a global filters page, a page of the original 6 column
grid, a GRID_V1 page, widgets of every type the docs show):

  import     the Databricks file becomes a dashboard: datasets, parameters, pages, global filters, widgets of 14 types, theme colors; a preview creates nothing
  report     everything that cannot be mapped is named in `not_imported` or `adjusted`, never dropped without a word
  export     the file has the Databricks shape (queryLines, pageType, layout of widget and position, field names equal to the encodings, widths inside 6 columns)
  round trip export then import gives the same dashboard back (apart from the histogram, which the export names as left out), twice
  formats    the Lakeview API envelope (serialized_dashboard), the older `query` string and the Lakehouse export of before are read too
  bad files  not JSON, not an object, no pages, wrong version, too large, too deep, over the dashboard limits: a 400 with a message, nothing created
  levels     export needs CAN_EDIT, import needs a role that can write
"""
import json
import os
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-dash-lvdash-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app import dashboard_lvdash  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import dashboards as store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sales.lvdash.json"
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    token = settings_store.create_token(p["id"], creator=p, comment="lvdash check", lifetime_days=1, all_permissions=True, allow_admin=False)[1]
    return p, {"Authorization": f"Bearer {token}"}


def main() -> int:
    client = TestClient(app)
    alice, a = person("alice@example.com", "Editor")
    bob, b = person("bob@example.com", "Analyst")
    vera, v = person("vera@example.com", "Viewer")
    text = FIXTURE.read_text()
    fixture = json.loads(text)
    count = lambda: len(store.list_dashboards())  # noqa: E731
    post = lambda body, h=a: client.post("/api/dashboards/import", headers=h, json=body)  # noqa: E731
    refused = lambda r, *words: r.status_code == 400 and all(w in r.json()["detail"] for w in words)  # noqa: E731

    # import --------------------------------------------------------------------------------------------------------------------------
    preview = post({"content": text, "name": "sales", "preview": True})
    check("import: a preview answers 200 and creates nothing", preview.status_code == 200 and count() == 0 and preview.json()["definition"]["version"] == 2, preview.text[:200])
    check("import: the preview twice is the same", post({"content": text, "name": "sales", "preview": True}).json() == preview.json())
    made = post({"content": text, "name": "Sales from Databricks"})
    check("import: creates the dashboard in the caller's name (200)", made.status_code == 200 and made.json()["owner"] == "alice@example.com" and made.json()["name"] == "Sales from Databricks" and count() == 1, made.text[:200])
    did = made.json()["id"]
    d = client.get(f"/api/dashboards/{did}", headers=a).json()["draft"]
    widgets = [w for p in d["pages"] for w in p["widgets"]]
    check("import: datasets, pages and global filters come across", [x["name"] for x in d["datasets"]] == ["Sales", "Orders", "Funnel"] and [p["name"] for p in d["pages"]] == ["Overview", "Details"]
          and len(d["global_filters"]) == 5, str([p["name"] for p in d["pages"]]))
    check("import: SQL lines are joined as written, the older `query` string is read, a dataset keeps its id (the Databricks name)",
          d["datasets"][0]["sql"].startswith("SELECT region, channel") and "\nFROM main.sales.orders\n" in d["datasets"][0]["sql"] and d["datasets"][1]["sql"].startswith("SELECT order_id, region")
          and d["datasets"][0]["id"] == "ds_sales")
    check("import: parameters keep type, default and MULTI", d["datasets"][0]["params"] == [{"name": "region_filter", "type": "string", "default": '["EMEA"]', "multiple": True},
                                                                                           {"name": "channel", "type": "string", "default": "Web", "multiple": False}], str(d["datasets"][0]["params"]))
    kinds = sorted({w["viz"]["chart"] for w in widgets if w["type"] == "visualization"})
    check("import: 14 chart types are mapped", kinds == sorted(["counter", "table", "bar", "line", "area", "pie", "scatter", "heatmap", "combo", "funnel", "box", "sankey", "pivot", "histogram"]), str(kinds))
    check("import: the text box keeps its Markdown", next(w for w in widgets if w["id"] == "title")["text"] == "# Sales overview\n\nOrders and revenue by region.")
    by_id = {w["id"]: w for w in widgets}
    check("import: a grouped bar with color, labels and a title with description", by_id["revenue-by-region"]["viz"]["stacking"] == "grouped" and by_id["revenue-by-region"]["viz"]["color"]["field"] == "channel"
          and by_id["revenue-by-region"]["viz"]["labels"] is True and by_id["revenue-by-region"]["show_description"] is True)
    check("import: a horizontal bar swaps the axes, a combo splits bars and lines, a pivot keeps rows, columns, values and totals",
          by_id["horizontal-bar"]["viz"]["swap_axes"] is True and by_id["combo-1"]["viz"]["series_kind"] == {"revenue": "bar", "margin": "line"}
          and by_id["pivot-1"]["viz"]["pivot_totals"] is True and len(by_id["pivot-1"]["viz"]["pivot_values"]) == 1)
    check("import: a table keeps column titles, order, alignment, visibility and page size", [c["title"] for c in by_id["orders-table"]["viz"]["columns"]] == ["Order", "Region", "Revenue"]
          and by_id["orders-table"]["viz"]["columns"][2]["visible"] is False and by_id["orders-table"]["viz"]["page_size"] == 50)
    check("import: DATE_TRUNC becomes a date bin and SUM an aggregate", by_id["revenue-trend"]["viz"]["x"]["bin"] == "month" and by_id["revenue-trend"]["viz"]["y"][0]["agg"] == "sum")
    gf = {w["id"]: w["filter"] for w in d["global_filters"]}
    check("import: filters keep their kind, field and parameter bindings across datasets and their default",
          gf["filter-region"]["kind"] == "multiple" and len(gf["filter-region"]["bindings"]) == 2 and gf["filter-region"]["default"] == '["EMEA", "APAC"]'
          and gf["filter-channel"]["bindings"] == [{"kind": "param", "dataset_id": "ds_sales", "param": "channel"}] and gf["filter-channel"]["default"] == "Web"
          and gf["filter-price"]["kind"] == "range" and gf["filter-customer"]["kind"] == "text" and gf["filter-dates"]["kind"] == "date_range", str(gf))
    check("import: the page of the 12 column grid is scaled to 6 columns", by_id["details-table"]["x"] == 0 and by_id["details-table"]["w"] == 4 and by_id["details-bar"]["x"] == 3 and by_id["details-bar"]["w"] == 3
          and all(w["x"] + w["w"] <= 6 for w in widgets), str([(w["id"], w["x"], w["w"]) for w in widgets if w["id"].startswith("details")]))
    check("import: the chart colors of the theme become a custom theme", d["settings"]["theme"] == {"id": "custom", "colors": fixture["uiSettings"]["theme"]["visualizationColors"]})
    check("import: the dashboard validates and saves again as it is", client.put(f"/api/dashboards/{did}/draft", headers=a, json={"draft": d}).status_code == 200)

    # report --------------------------------------------------------------------------------------------------------------------------
    report = made.json()["report"]
    skipped = " | ".join(f"{e['item']}: {e['reason']}" for e in report["not_imported"])
    changed = " | ".join(f"{e['item']}: {e['reason']}" for e in report["adjusted"])
    check("report: the map, the metric view expression, the range parameter and the theme fonts are in `not_imported`",
          all(k in skipped for k in ("Revenue by state", "Total revenue (metric view)", "date_range", "Theme settings")), skipped)
    check("report: every entry says what and why", all(e["item"] and e["reason"] for e in [*report["not_imported"], *report["adjusted"]]))
    check("report: the sparkline, annotations, color ramp, 3 sankey stages, histogram bin width, COUNT(*), a relative date default and the grid scaling are in `adjusted`",
          all(k in changed for k in ("sparkline", "annotations", "color ramps", "first two of 3", "bin width", "COUNT(*)", "relative default", "rescaled from 12 to 6")), changed)
    check("report: nothing of the fixture is lost without a mention: 23 widgets in the file, 21 imported, the other 2 named as not imported",
          len(widgets) == 20 - 2 + 3 and sum(1 for e in report["not_imported"] if e["item"].startswith("Widget")) == 2, f"{len(widgets)} {len(report['not_imported'])}")
    check("report: a plain file has an empty report", post({"content": json.dumps({"datasets": [], "pages": [{"name": "p", "displayName": "P", "layout": []}]}), "preview": True}).json()["report"]
          == {"not_imported": [], "adjusted": []})

    # export --------------------------------------------------------------------------------------------------------------------------
    exported = client.get(f"/api/dashboards/{did}/export", headers=a)
    out = exported.json()
    check("export: 200 with a .lvdash.json file name and the notes header", exported.status_code == 200 and "Sales from Databricks.lvdash.json" in exported.headers["content-disposition"]
          and isinstance(json.loads(exported.headers["x-export-notes"]), list), exported.headers.get("content-disposition", ""))
    check("export: datasets are name, displayName, queryLines (lines that keep their breaks) and parameters",
          all(isinstance(x["queryLines"], list) and "".join(x["queryLines"]) for x in out["datasets"]) and "".join(out["datasets"][0]["queryLines"]) == d["datasets"][0]["sql"]
          and out["datasets"][0]["parameters"][0] == {"displayName": "region_filter", "keyword": "region_filter", "dataType": "STRING", "complexType": "MULTI",
                                                      "defaultSelection": {"values": {"dataType": "STRING", "values": [{"value": "EMEA"}]}}}, str(out["datasets"][0].get("parameters")))
    pages = out["pages"]
    check("export: pages carry name, displayName, pageType and a layout; the filters go on a PAGE_TYPE_GLOBAL_FILTERS page",
          [p["pageType"] for p in pages] == ["PAGE_TYPE_CANVAS", "PAGE_TYPE_CANVAS", "PAGE_TYPE_GLOBAL_FILTERS"] and all(p["name"] and p["displayName"] for p in pages), str([p["pageType"] for p in pages]))
    entries = [e for p in pages for e in p["layout"]]
    check("export: every layout entry is {widget, position} with integer x, y, width, height inside 6 columns",
          all(set(e) == {"widget", "position"} and set(e["position"]) == {"x", "y", "width", "height"} and e["position"]["x"] + e["position"]["width"] <= 6 for e in entries))
    viz_entries = [e["widget"] for e in entries if "spec" in e["widget"] and not e["widget"]["spec"]["widgetType"].startswith(("filter", "range"))]

    def bound(w: dict) -> bool:
        names = {f["name"] for q in w["queries"] for f in q["query"]["fields"]}
        enc = json.dumps(w["spec"]["encodings"])
        used = {m for m in names if json.dumps(m) in enc}
        return bool(names) and used == names or w["spec"]["widgetType"] in ("table",) and used <= names
    check("export: each visualization has a main_query whose field names are the fieldNames of its encodings, and the spec version Databricks uses",
          all(w["queries"][0]["name"] == "main_query" and bound(w) for w in viz_entries)
          and {w["spec"]["widgetType"]: w["spec"]["version"] for w in viz_entries}["bar"] == 3 and {w["spec"]["widgetType"]: w["spec"]["version"] for w in viz_entries}["counter"] == 2
          and {w["spec"]["widgetType"]: w["spec"]["version"] for w in viz_entries}["combo"] == 1, str([w["name"] for w in viz_entries if not bound(w)]))
    bar = next(w for w in viz_entries if w["name"] == "revenue-by-region")
    check("export: an aggregated bar writes SUM(`revenue`) as sum(revenue), disaggregated false, grouped mark and the title frame",
          {"name": "sum(revenue)", "expression": "SUM(`revenue`)"} in bar["queries"][0]["query"]["fields"] and bar["queries"][0]["query"]["disaggregated"] is False
          and bar["spec"]["mark"] == {"layout": "group"} and bar["spec"]["frame"]["title"] == "Revenue by region" and bar["spec"]["encodings"]["y"]["fieldName"] == "sum(revenue)")
    text_box = next(e["widget"] for e in entries if e["widget"]["name"] == "title")
    check("export: a text widget is a multilineTextboxSpec without a spec", text_box["multilineTextboxSpec"]["lines"] == ["# Sales overview\n", "\n", "Orders and revenue by region."] and "spec" not in text_box)
    filt = next(e["widget"] for e in entries if e["widget"]["name"] == "filter-region")
    check("export: a filter has a query and an encodings field per binding, version 2", filt["spec"]["widgetType"] == "filter-multi-select" and filt["spec"]["version"] == 2
          and [f["queryName"] for f in filt["spec"]["encodings"]["fields"]] == [q["name"] for q in filt["queries"]] and len(filt["queries"]) == 2)
    notes = json.loads(exported.headers["x-export-notes"])
    check("export: what the file cannot carry is named (the histogram)", any("Price distribution" in n["item"] for n in notes), str(notes))
    check("export: twice gives the same file", client.get(f"/api/dashboards/{did}/export", headers=a).json() == out)
    check("export: the built in theme names have no file form and are named", any(n["item"] == "Theme" for n in dashboard_lvdash.write_file({**d, "settings": {"canvas_width": "fluid", "theme": {"id": "dark"}}})["notes"]))

    # round trip ----------------------------------------------------------------------------------------------------------------------
    again = post({"content": json.dumps(out), "name": "round trip"})
    back = client.get(f"/api/dashboards/{again.json()['id']}", headers=a).json()["draft"]
    back_widgets = {w["id"]: w for p in back["pages"] for w in p["widgets"]}
    expected = {k: w for k, w in by_id.items() if k != "hist-1"}
    check("round trip: nothing is reported as lost on the way back", again.json()["report"] == {"not_imported": [], "adjusted": []}, str(again.json()["report"]))
    check("round trip: datasets, global filters and theme come back identical", back["datasets"] == d["datasets"] and back["global_filters"] == d["global_filters"] and back["settings"] == d["settings"])
    check("round trip: every widget comes back identical, except the histogram the export named", back_widgets == expected, str([k for k in expected if back_widgets.get(k) != expected[k]]))
    second = client.get(f"/api/dashboards/{again.json()['id']}/export", headers=a).json()
    check("round trip: exporting the copy gives the same file again", second == out)

    # formats -------------------------------------------------------------------------------------------------------------------------
    api = {"dashboard_id": "04aab30f", "display_name": "Monthly Traffic Report", "warehouse_id": "47bb", "serialized_dashboard": json.dumps({"pages": [{"name": "b532570b", "displayName": "New Page"}]})}
    env = post({"content": api})
    check("formats: the Lakeview API object is read and names the dashboard by its display_name (the page has no layout)", env.status_code == 200 and env.json()["name"] == "Monthly Traffic Report"
          and client.get(f"/api/dashboards/{env.json()['id']}", headers=a).json()["draft"]["pages"][0]["name"] == "New Page", env.text[:200])
    minimal = post({"content": '{"pages":[{"name":"880de22a","displayName":"New Page"}]}', "name": "minimal"})
    check("formats: the smallest file Databricks writes (one empty page) imports", minimal.status_code == 200, minimal.text[:200])
    own = {"format": "lakehouse-dashboard", "version": 1, "name": "Old export", "draft": store.empty_definition()}
    old = post({"content": json.dumps(own)})
    check("formats: a Lakehouse export of before still imports, named by the file", old.status_code == 200 and old.json()["name"] == "Old export" and old.json()["source"] == "lakehouse", old.text[:200])
    check("formats: the file name wins over the name in the file", post({"content": json.dumps(own), "name": "Mine"}).json()["name"] == "Mine")
    scoped = post({"content": text, "preview": True, "catalog": "main", "schema": "sales"}).json()["definition"]["datasets"]
    check("formats: a default catalog and schema fill the datasets that name none", all(x["catalog"] == "main" and x["schema"] == "sales" for x in scoped))
    legacy = store.create("legacy", {"datasets": [], "widgets": []}, owner="alice@example.com")["id"]
    r = client.get(f"/api/dashboards/{legacy}/export", headers=a)
    check("formats: a draft still in the oldest format cannot be exported and says why (400)", refused(r, "old format", "editor"), r.text[:200])

    # bad files -----------------------------------------------------------------------------------------------------------------------
    before = count()
    page = {"name": "p", "displayName": "P", "layout": []}
    cases = {
        "not JSON": ({"content": "this is not json"}, ("not valid JSON",)),
        "an empty file": ({"content": ""}, ("not valid JSON",)),
        "a JSON list": ({"content": "[1, 2]"}, ("not a dashboard",)),
        "a JSON number": ({"content": "42"}, ("not a dashboard",)),
        "an object without pages": ({"content": '{"datasets": []}'}, ("not a dashboard file", "pages")),
        "pages that are not a list": ({"content": '{"pages": {"a": 1}}'}, ("not a dashboard file",)),
        "a Lakehouse export of a future version": ({"content": json.dumps({**own, "version": 9})}, ("unsupported export version",)),
        "a Lakehouse export with a broken draft": ({"content": json.dumps({**own, "draft": {"version": 2, "datasets": "x", "pages": [], "global_filters": [], "settings": {}}})}, ("not valid",)),
        "a serialized_dashboard that is not JSON": ({"content": {"serialized_dashboard": "{nope"}}, ("serialized_dashboard is not valid JSON",)),
        "a serialized_dashboard that is a list": ({"content": {"serialized_dashboard": "[]"}}, ("serialized_dashboard must hold",)),
        "a file over the size limit": ({"content": json.dumps({"pages": [page], "pad": "x" * (dashboard_lvdash.MAX_FILE_BYTES + 10)})}, ("larger than",)),
        "JSON nested too deeply": ({"content": "[" * 100_000 + "]" * 100_000}, ("not valid JSON",)),
        "16 pages": ({"content": json.dumps({"pages": [{**page, "name": f"p{i}"} for i in range(16)]})}, ("at most 15 pages",)),
        "101 datasets": ({"content": json.dumps({"datasets": [{"name": f"d{i}", "queryLines": ["select 1"]} for i in range(101)], "pages": [page]})}, ("at most 100 datasets",)),
        "101 widgets on a page": ({"content": json.dumps({"pages": [{**page, "layout": [{"widget": {"name": f"w{i}", "multilineTextboxSpec": {"lines": ["x"]}}, "position": {"x": 0, "y": i, "width": 1, "height": 1}} for i in range(101)]}]})},
                                  ("at most 100 widgets",)),
    }
    for label, (body, words) in cases.items():
        r = post(body)
        check(f"bad files: {label} answers 400 with a clear message and creates nothing", refused(r, *words) and count() == before, f"{r.status_code} {r.text[:200]}")
    check("bad files: a widget the importer cannot place is named, not a failure (200, in not_imported)",
          "no valid position" in json.dumps(post({"content": json.dumps({"pages": [{**page, "layout": [{"widget": {"name": "w", "multilineTextboxSpec": {"lines": ["x"]}}, "position": {"x": "a"}}]}]}), "preview": True}).json()["report"]))
    check("bad files: a dataset that no widget can read is named", "which is not in the file" in json.dumps(post({"content": json.dumps({"datasets": [], "pages": [{**page, "layout": [{"widget": {"name": "w", "queries": [
        {"name": "main_query", "query": {"datasetName": "ghost", "fields": [], "disaggregated": True}}], "spec": {"version": 2, "widgetType": "counter", "encodings": {}}}, "position": {"x": 0, "y": 0, "width": 2, "height": 2}}]}]}), "preview": True}).json()["report"]))

    # levels --------------------------------------------------------------------------------------------------------------------------
    check("levels: a read-only role cannot import (403)", post({"content": text}, v).status_code == 403 and count() == before)
    check("levels: a person with no access cannot export (403)", client.get(f"/api/dashboards/{did}/export", headers=b).status_code == 403)
    share = lambda level: client.put(f"/api/ml-permissions/dashboard/{did}", headers=a, json={"entries": [{"principal_kind": "user", "principal_id": bob["id"], "level": level}]})  # noqa: E731
    share("CAN_VIEW")
    check("levels: CAN_VIEW cannot export (403), CAN_EDIT can (200)", client.get(f"/api/dashboards/{did}/export", headers=b).status_code == 403 and (share("CAN_EDIT").status_code, client.get(f"/api/dashboards/{did}/export", headers=b).status_code) == (200, 200))
    check("levels: an analyst imports into their own name", post({"content": text, "name": "bobs"}, b).json()["owner"] == "bob@example.com")
    store.delete(legacy)

    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
