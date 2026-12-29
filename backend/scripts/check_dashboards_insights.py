#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for Dashboard Insights with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_dashboards_insights.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME. The model is a stub that records the messages it is sent, so
no gateway is needed.

  access      CAN_VIEW gets cards (a read-only role too), no access is a 403 before anything else, an unpublished dashboard is a 404, the published version is used
  no model    without a configured model the answer is a 400 that says what to set up, and no dataset is run for it
  prompt      the model is shown figures computed on the server (trend, outliers, top and bottom), the filter selections are applied on the server, nothing posted by the
              client reaches it, a pii tagged column and a column masked for the caller never reach it, and the policy's row cap applies
  errors      a governance refusal is a 403, a gateway failure a 502, both audited
  parsing     a reply that is not JSON gives no cards and a note (never a 500), cards that do not validate are dropped, fenced JSON is read
  statistics  trend direction, percent change, IQR outliers, top and bottom categories
"""
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

HOME = tempfile.mkdtemp(prefix="lh-dashboards-insights-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app import dashboard_insights  # noqa: E402
from app.ai import gateway as ai_gateway  # noqa: E402
from app.ai.governance import effective, templates  # noqa: E402
from app.auth import data_access  # noqa: E402
from app.engines import get_engine  # noqa: E402
from app.governance import data_policy  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import catalog as catalog_store  # noqa: E402
from app.stores import policies as policy_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []
MASK_TEXT = "MASKEDCITYVALUE"


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail[:300]}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    token = settings_store.create_token(p["id"], creator=p, comment="insights check", lifetime_days=1, all_permissions=True, allow_admin=False)[1]
    return p, {"Authorization": f"Bearer {token}"}


def chart(wid: str, title: str, kind: str, dataset: str, **viz) -> dict:
    return {"id": wid, "type": "visualization", "title": title, "x": 0, "y": 0, "w": 3, "h": 4, "dataset_id": dataset, "viz": {"chart": kind, **viz}}


def make_definition(extra_widgets: list | None = None) -> dict:
    datasets = [
        {"id": "d1", "name": "revenue", "sql": "select month, revenue from main.ins_sales order by month", "catalog": "", "schema": "", "params": []},
        {"id": "d2", "name": "customers", "sql": "select month, email, city from main.ins_sales", "catalog": "", "schema": "", "params": []},
    ]
    month_filter = {"id": "f1", "type": "filter", "title": "Month", "x": 0, "y": 0, "w": 2, "h": 1,
                    "filter": {"kind": "multiple", "bindings": [{"kind": "field", "dataset_id": "d1", "field": "month"}], "allow_all": True, "cascade": True, "default": ""}}
    widgets = [
        month_filter,
        chart("w1", "Revenue by month", "line", "d1", x={"field": "month"}, y=[{"field": "revenue", "agg": "sum"}]),
        chart("w2", "Customer rows", "table", "d2"),
        chart("w3", "Emails by city", "bar", "d2", x={"field": "city"}, y=[{"field": "email", "agg": "count"}]),
        {"id": "t1", "type": "text", "title": "", "x": 0, "y": 9, "w": 2, "h": 1, "text": "notes"},
        *(extra_widgets or []),
    ]
    return {"version": 2, "datasets": datasets, "pages": [{"id": "p1", "name": "Sales", "widgets": widgets}, {"id": "p2", "name": "Empty", "widgets": [
        {"id": "t2", "type": "text", "title": "", "x": 0, "y": 0, "w": 2, "h": 1, "text": "no charts here"}]}],
        "global_filters": [], "settings": {"canvas_width": "fluid"}}


class Model:
    """A stand-in for `gateway.chat` that records every call."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.reply: object = {"cards": []}

    async def __call__(self, purpose, messages, **kw):
        self.calls.append({"purpose": purpose, "messages": messages, **kw})
        if isinstance(self.reply, Exception):
            raise self.reply
        return {"content": self.reply if isinstance(self.reply, str) else json.dumps(self.reply), "model": "stub-model", "usage": {}, "failed": []}

    def prompt(self) -> str:
        return "\n".join(m["content"] for m in self.calls[-1]["messages"])

    def payload(self) -> dict:
        return json.loads(self.calls[-1]["messages"][1]["content"])


GOOD_CARDS = {"cards": [
    {"title": "Revenue is climbing", "kind": "trend", "text": "Revenue rose across the year.", "widget_id": "w1", "evidence": ["first 100", "last 1200"]},
    {"title": "July spike", "kind": "outlier", "text": "July is far above the other months.", "widget_id": "w1", "evidence": "5000 in July"},
]}


def statistics() -> None:
    up = dashboard_insights.series_stats(list("abcdef"), [10, 12, 15, 19, 22, 30], True)["trend"]
    check("statistics: a rising series is up with its percent change", up["direction"] == "up" and up["change_pct"] == 200.0 and up["first"] == 10 and up["last"] == 30, str(up))
    down = dashboard_insights.series_stats(list("abcd"), [40, 30, 20, 10], True)["trend"]
    check("statistics: a falling series is down", down["direction"] == "down" and down["change_pct"] == -75.0, str(down))
    flat = dashboard_insights.series_stats(list("abcde"), [100, 101, 99, 100, 100], True)["trend"]
    check("statistics: a series that wanders around one level is flat", flat["direction"] == "flat", str(flat))
    stats = dashboard_insights.series_stats(list("abcdefgh"), [10, 11, 12, 11, 10, 12, 11, 90], True)
    check("statistics: a value outside the 1.5 IQR fences is an outlier (high), the others are not", stats["outliers"] == [{"label": "h", "value": 90.0, "side": "high"}], str(stats.get("outliers")))
    check("statistics: fewer than four points have no outliers and no spread gives none", "outliers" not in dashboard_insights.series_stats(list("abc"), [1, 2, 300], False)
          and "outliers" not in dashboard_insights.series_stats(list("abcde"), [5, 5, 5, 5, 5], False))
    cat = dashboard_insights.series_stats(["north", "south", "east", "west"], [50, 30, 15, 5], False)
    check("statistics: categories are ranked with shares of the total, not given a trend", "trend" not in cat and cat["top"][0] == {"label": "north", "value": 50.0, "share_pct": 50.0}
          and cat["bottom"]["label"] == "west", str(cat))
    gaps = dashboard_insights.series_stats(list("abc"), [None, 4.0, None], True)
    check("statistics: missing values are skipped", gaps["points"] == 1 and "trend" not in gaps)


def parsing() -> None:
    ids = {"w1", "w2"}
    parse = dashboard_insights.parse_cards
    card = {"title": "T", "kind": "trend", "text": "x", "widget_id": "w1", "evidence": ["a"]}
    check("parsing: plain JSON cards are kept", parse(json.dumps({"cards": [card]}), ids) == [{**card}])
    check("parsing: fenced JSON is read", len(parse("```json\n" + json.dumps({"cards": [card]}) + "\n```", ids)) == 1)
    check("parsing: JSON inside chatter is read", len(parse("Here you go: " + json.dumps({"cards": [card]}) + " hope it helps", ids)) == 1)
    check("parsing: a bare list of cards is read", len(parse(json.dumps([card]), ids)) == 1)
    for bad in ("", "no json here", "{not json", '{"cards": "x"}', "null", "[1, 2]", "[" * 5000):
        check(f"parsing: {bad[:12]!r} gives no cards and does not raise", parse(bad, ids) == [])
    dropped = parse(json.dumps({"cards": [
        {**card, "kind": "prediction"}, {**card, "title": ""}, {**card, "text": 5}, {**card, "widget_id": "nope"}, "text", None, {**card, "title": "Kept", "widget_id": ""}, {**card, "title": "Kept"}]}), ids)
    check("parsing: cards with an unknown kind, no title, no text, an unknown chart, or that are not objects are dropped, repeats too",
          [c["title"] for c in dropped] == ["Kept"] and dropped[0]["widget_id"] is None, str(dropped))
    many = parse(json.dumps({"cards": [{**card, "title": f"T{i}"} for i in range(20)]}), ids)
    check("parsing: at most 8 cards", len(many) == 8)
    clipped = parse(json.dumps({"cards": [{**card, "title": "x" * 500, "text": "y" * 5000, "evidence": ["e" * 900, 7, "", "b", "c", "d", "e"]}]}), ids)[0]
    check("parsing: long text is clipped and evidence is strings only, at most four", len(clipped["title"]) == 80 and len(clipped["text"]) == 600
          and all(len(e) <= 200 for e in clipped["evidence"]) and len(clipped["evidence"]) == 4, str(clipped)[:200])


def main() -> int:
    statistics()
    parsing()
    client = TestClient(app)
    _, a = person("alice@example.com", "Editor")
    bob, b = person("bob@example.com", "Analyst")
    vera, v = person("vera@example.com", "Viewer")
    _, c = person("carol@example.com", "Analyst")

    data_access.set_mode("open")  # table grants are not what is checked here: the insights rules are
    eng = get_engine("duckdb")
    eng.execute("create table main.ins_sales (month date, revenue double, email varchar, city varchar)")
    revenue = [100, 110, 125, 140, 150, 170, 5000, 190, 200, 210, 230, 250]  # rising, with one month far out of line
    eng.execute("insert into main.ins_sales values " + ", ".join(f"(date '2026-{i + 1:02d}-01', {r}, 'secret-{i}@pii.example', 'Bergenhus')" for i, r in enumerate(revenue)))
    catalog_store.set_tags("lakehouse.main.ins_sales#email", [{"key": "pii.email", "value": ""}])
    data_policy.forget_tags()

    did = client.post("/api/dashboards", headers=a, json={"name": "Sales insights", "draft": make_definition()}).json()["id"]
    insights = lambda h, body=None, dash=did: client.post(f"/api/dashboards/{dash}/insights", headers=h, json={"version": "published", "page_id": "p1", **(body or {})})  # noqa: E731
    share = lambda entries: client.put(f"/api/ml-permissions/dashboard/{did}", headers=a, json={"entries": [  # noqa: E731
        {"principal_kind": "user", "principal_id": who["id"], "level": level} for who, level in entries]})
    model = Model()

    def asking(h, body=None, reply: object = GOOD_CARDS, dash=did):
        model.reply = reply
        with mock.patch.object(dashboard_insights, "resolve_model"), mock.patch.object(ai_gateway, "chat", model):
            return insights(h, body, dash)

    # access ------------------------------------------------------------------------------------------------------------------------
    check("access: an unpublished dashboard has no insights (404)", asking(a).status_code == 404)
    check("access: publish", client.post(f"/api/dashboards/{did}/publish", headers=a, json={"credentials": "publisher"}).status_code == 200)
    check("access: a person with no access gets a 403 and the model is not called", asking(c).status_code == 403 and model.calls == [])
    check("access: share CAN_VIEW with the analyst and the viewer role", share([(bob, "CAN_VIEW"), (vera, "CAN_VIEW")]).status_code == 200)
    check("access: an anonymous caller is refused", client.post(f"/api/dashboards/{did}/insights", json={}).status_code == 401)

    # no model ----------------------------------------------------------------------------------------------------------------------
    ran: list[str] = []
    with mock.patch.object(dashboard_insights, "collect", side_effect=lambda *x: ran.append("ran")):
        none = insights(b)
    check("no model: a clear 400 that says what to set up, no dataset was run for it", none.status_code == 400 and "No chat model is available" in none.text and ran == [], none.text[:300])
    check("no model: a person with no access still gets 403, not the setup message", insights(c).status_code == 403)

    # access, with a model ----------------------------------------------------------------------------------------------------------
    ok = asking(b)
    body = ok.json() if ok.status_code == 200 else {}
    check("access: CAN_VIEW gets cards", ok.status_code == 200 and [x["title"] for x in body["cards"]] == ["Revenue is climbing", "July spike"], ok.text[:300])
    check("access: the model is asked on the summarization route, with the system prompt and one user message", model.calls[-1]["purpose"] == "summarization"
          and [m["role"] for m in model.calls[-1]["messages"]] == ["system", "user"] and model.calls[-1]["source"] == "dashboard.insights")
    check("access: a card carries title, kind, text, widget and evidence (a text evidence becomes a list)", body["cards"][1] == {
        "title": "July spike", "kind": "outlier", "text": "July is far above the other months.", "widget_id": "w1", "evidence": ["5000 in July"]}, str(body["cards"][1:]))
    check("access: the response names the model and how many charts were read", body["model"] == "stub-model" and body["charts"] == 2, str(body)[:300])
    check("access: a read-only role gets cards too", asking(v).status_code == 200)

    # prompt ------------------------------------------------------------------------------------------------------------------------
    asking(b)
    payload = model.payload()
    charts = {w["widget_id"]: w for w in payload["charts"]}
    stats = charts["w1"]["series"][0]["stats"]
    check("prompt: the line chart arrives as figures computed on the server: trend and the IQR outlier", stats["trend"]["direction"] == "up" and stats["outliers"] == [
        {"label": "Jul 1, 2026", "value": 5000.0, "side": "high"}] and stats["max"]["value"] == 5000.0, str(stats)[:400])
    check("prompt: the point sample is capped", len(charts["w1"]["series"][0]["points"]) <= dashboard_insights.MAX_POINTS)
    check("prompt: the text widget and the filter widget are not charts", set(charts) == {"w1", "w2"} and payload["page"] == "Sales")
    check("prompt: the system prompt tells the model to use only the figures given", "Use only figures that appear in the input" in model.calls[-1]["messages"][0]["content"])
    inject = asking(b, {"rows": [["INJECTED", 1]], "data": "INJECTED", "charts": [{"widget_id": "INJECTED"}]})
    check("prompt: data posted by the client never reaches the model", inject.status_code == 200 and "INJECTED" not in model.prompt())
    prompt = asking(b).status_code == 200 and model.prompt()
    check("prompt: a column tagged pii.* is not sent, values or the column in the table sample", "secret-" not in prompt and "pii.example" not in prompt and "email" not in charts["w2"]["columns"],
          str(charts["w2"])[:300])
    check("prompt: the chart that encodes the pii column is left out, and the answer says so", "w3" not in charts and any("Emails by city" in n and "kept out of AI prompts" in n for n in ok.json()["notes"]),
          str(ok.json()["notes"]))
    check("prompt: the notes say what the policy kept out", any("Policy kept 1 column" in n for n in ok.json()["notes"]), str(ok.json()["notes"]))
    filtered = asking(b, {"filters": {"f1": ["2026-01-01", "2026-02-01", "2026-03-01"]}})
    pick = {w["widget_id"]: w for w in model.payload()["charts"]}
    check("prompt: the viewer's field filter is applied on the server", filtered.status_code == 200 and pick["w1"]["categories"] == 3 and pick["w1"]["rows_in_dataset"] == 3
          and model.payload()["filters"] == ["Month: 2026-01-01, 2026-02-01, 2026-03-01"], str(pick["w1"])[:300] + str(model.payload()["filters"]))
    check("prompt: a malformed filter selection is a 400", asking(b, {"filters": {"f1": [1, 2]}}).status_code == 400)
    one = asking(b, {"widget_id": "w1"})
    check("prompt: one chart can be asked about on its own", one.status_code == 200 and [w["widget_id"] for w in model.payload()["charts"]] == ["w1"] and one.json()["charts"] == 1)
    check("prompt: a widget that is not on the page is a 404, a text widget is a 400, a page that is not there is a 404, a page without charts is a 400",
          asking(b, {"widget_id": "nope"}).status_code == 404 and asking(b, {"widget_id": "t1"}).status_code == 400 and asking(b, {"page_id": "nope"}).status_code == 404
          and asking(b, {"page_id": "p2"}).status_code == 400)
    check("prompt: with no page named the first page is used", asking(b, {"page_id": ""}).status_code == 200 and model.payload()["page"] == "Sales")

    draft = make_definition([chart("w9", "DRAFTONLYCHART", "bar", "d1", x={"field": "month"}, y=[{"field": "revenue", "agg": "sum"}])])
    client.put(f"/api/dashboards/{did}/draft", headers=a, json={"draft": draft})
    check("prompt: the published version is used, not the draft", asking(b).status_code == 200 and "DRAFTONLYCHART" not in model.prompt())

    # a column masked for the caller, on a dashboard that runs as the viewer ---------------------------------------------------------
    viewer_dash = client.post("/api/dashboards", headers=a, json={"name": "Viewer credentials", "draft": make_definition()}).json()["id"]
    client.post(f"/api/dashboards/{viewer_dash}/publish", headers=a, json={"credentials": "viewer"})
    client.put(f"/api/ml-permissions/dashboard/{viewer_dash}", headers=a, json={"entries": [{"principal_kind": "user", "principal_id": bob["id"], "level": "CAN_VIEW"}]})
    asking(a, dash=viewer_dash)
    unmasked = model.prompt()
    policy_store.save_column_mask(None, {"name": "insights city mask", "target": "column", "fqn": "lakehouse.main.ins_sales", "column": "city", "mask": {"kind": "redact", "text": MASK_TEXT},
                                         "condition": data_policy.normalize_condition({"mode": "apply_to", "users": ["bob@example.com"]})}, "insights-check")
    masked = asking(b, dash=viewer_dash)
    seen = model.prompt()
    check("masked: for the person it is masked for, neither the real value nor the mask text reaches the model", masked.status_code == 200 and "Bergenhus" not in seen and MASK_TEXT not in seen
          and "city" not in {x.lower() for w in model.payload()["charts"] if w["widget_id"] == "w2" for x in w["columns"]}, seen[:500])
    check("masked: the chart that encodes the masked column is left out, and the answer says so", all(w["widget_id"] != "w3" for w in model.payload()["charts"])
          and any("Emails by city" in n for n in masked.json()["notes"]), str(masked.json()["notes"]))
    check("masked: a person it is not masked for is unaffected", "Bergenhus" in unmasked, unmasked[:200])

    # the policy's row cap ------------------------------------------------------------------------------------------------------------
    capped = templates.create_template(name="insights capped", description=None, body={"data": {"max_rows": 4}}, base_id=None, actor="insights-check")[0]["id"]
    templates.set_assignment(scope_kind="workspace", scope_id=templates.WORKSPACE_SCOPE_ID, template_id=capped, pinned_version=None, actor="insights-check")
    effective.invalidate()
    limited = asking(b)
    cut = {w["widget_id"]: w for w in model.payload()["charts"]}
    check("policy: the row cap of the AI policy applies to what the model sees, and the answer says so", limited.status_code == 200 and cut["w1"]["rows_in_dataset"] == 4
          and any("rows out of the prompt" in n for n in limited.json()["notes"]), str(cut["w1"])[:200] + str(limited.json()["notes"]))
    templates.delete_assignment("workspace", templates.WORKSPACE_SCOPE_ID)
    effective.invalidate()

    # errors ------------------------------------------------------------------------------------------------------------------------
    blocked = asking(b, reply=ai_gateway.GovernanceBlocked("The Regulated policy does not allow this model"))
    check("errors: a governance refusal is a 403 with the policy's words", blocked.status_code == 403 and "Regulated policy" in blocked.text, blocked.text[:200])
    failed = asking(b, reply=ai_gateway.GatewayError("All 2 models in the route failed"))
    check("errors: a gateway failure is a 502", failed.status_code == 502 and "All 2 models" in failed.text, failed.text[:200])
    rows = list(settings_store.iter_audit(actor="bob@example.com", action="dashboard.insights"))
    outcomes = {r["outcome"] for r in rows}
    check("errors: every kind of call is audited with its outcome", {"success", "denied", "failure"} <= outcomes, str(outcomes))
    details = next(json.loads(r["details"]) for r in rows if r["outcome"] == "success")
    check("errors: the audit row says what was read, not the data", {"charts", "dropped_columns", "model"} <= set(details) and not any("Bergenhus" in (r["details"] or "") or "secret-" in (r["details"] or "") for r in rows))

    # parsing, through the route ----------------------------------------------------------------------------------------------------
    garbled = asking(b, reply="Sorry, I could not do that {{{")
    check("parsing: a reply that is not JSON gives no cards and a note, never a 500", garbled.status_code == 200 and garbled.json()["cards"] == []
          and any("could not be read" in n for n in garbled.json()["notes"]), garbled.text[:300])
    mixed = asking(b, reply={"cards": [{"title": "Bad kind", "kind": "forecast", "text": "x", "widget_id": "w1", "evidence": []}, GOOD_CARDS["cards"][0]]})
    check("parsing: a card that does not validate is dropped and the rest are kept", mixed.status_code == 200 and [x["title"] for x in mixed.json()["cards"]] == ["Revenue is climbing"])
    check("parsing: an empty answer is fine", asking(b, reply="").status_code == 200 and asking(b, reply={"cards": []}).json()["cards"] == [])

    # the route is the only caller: nothing else leaks the dataset rows ---------------------------------------------------------------
    check("route: the request shape is the only input (a draft version is refused)", client.post(f"/api/dashboards/{did}/insights", headers=b, json={"version": "draft"}).status_code == 422)

    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)  # worker threads of the app may outlive the checks
