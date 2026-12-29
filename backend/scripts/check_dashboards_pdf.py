#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the PDF snapshot of a published dashboard, with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_dashboards_pdf.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME and a local SMTP sink:

  download    GET /api/dashboards/{id}/pdf for every chart type: a real PDF, page count, header text, the table shown for chart types without a native drawing,
              the partial data and "showing first N of M" notes, a failing dataset printed in its widget, page and filter selection
  access      CAN_VIEW (also a read-only role) downloads, nobody else does (403), unknown and unpublished dashboards are 404, bad input 400, asking twice is safe
  run as      shared data permission shows the publisher's data to a viewer who cannot read the table, individual data permission shows that viewer the denial
  limits      a render over its time answers 504 and frees its slot, every slot taken answers 503 with Retry-After
  email       a schedule run mails the PDF (named dashboard-name-YYYY-MM-DD.pdf) through a mail server, attach_pdf false sends none, a render that fails still mails
              the link and records the run as failed, a PDF over the size limit is left out with a note in the message
"""
import email
import email.policy
import os
import re
import socketserver
import sys
import tempfile
import threading
import time
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-dashpdf-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["LAKEHOUSE_FETCH_ALLOW_HOSTS"] = "127.0.0.1"  # the mail server below listens on loopback
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pypdfium2 as pdfium  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.auth import data_access_admin  # noqa: E402
from app.dashboard_pdf import service  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import dashboards as dashboards_store  # noqa: E402
from app.stores import destinations as destinations_store  # noqa: E402
from app.stores import jobs as jobs_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


# ---------------------------------------------------------------------------------------------------------------- a mail server that keeps what it is sent
MAILS: list[email.message.EmailMessage] = []


class Smtp(socketserver.StreamRequestHandler):
    def reply(self, line: str) -> None:
        self.wfile.write(line.encode() + b"\r\n")
        self.wfile.flush()

    def handle(self) -> None:
        self.reply("220 sink ready")
        while True:
            line = self.rfile.readline()
            if not line:
                return
            text = line.decode("utf-8", "replace").strip()
            word = text.split(" ", 1)[0].upper()
            if word in ("EHLO", "HELO"):
                self.wfile.write(b"250-sink\r\n250-AUTH PLAIN LOGIN\r\n250 SIZE 52428800\r\n")
                self.wfile.flush()
            elif word == "AUTH":
                if text.upper().startswith("AUTH LOGIN"):
                    self.reply("334 VXNlcm5hbWU6")
                    self.rfile.readline()
                    self.reply("334 UGFzc3dvcmQ6")
                    self.rfile.readline()
                self.reply("235 ok")
            elif word == "DATA":
                self.reply("354 go")
                lines = []
                while True:
                    row = self.rfile.readline()
                    if row in (b".\r\n", b""):
                        break
                    lines.append(row[1:] if row.startswith(b"..") else row)
                MAILS.append(email.message_from_bytes(b"".join(lines), policy=email.policy.default))  # type: ignore[arg-type]
                self.reply("250 queued")
            elif word == "QUIT":
                self.reply("221 bye")
                return
            else:
                self.reply("250 ok")


class Sink(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


# ---------------------------------------------------------------------------------------------------------------- helpers
def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    token = settings_store.create_token(p["id"], creator=p, comment="pdf check", lifetime_days=1, all_permissions=True, allow_admin=False)[1]
    return p, {"Authorization": f"Bearer {token}"}


def ref(field: str, agg: str = "none", **extra: object) -> dict:
    return {"field": field, "agg": agg, "label": "", "sort": "none", "bin": "none", "format": {"type": "auto", "decimals": None, "thousands": True, "prefix": "", "suffix": ""}, **extra}


def dataset(ds_id: str, sql: str) -> dict:
    return {"id": ds_id, "name": ds_id, "sql": sql, "catalog": "", "schema": "", "params": []}


def widget(wid: str, x: int, y: int, w: int, h: int, **kw: object) -> dict:
    return {"id": wid, "type": "visualization", "title": f"Widget {wid}", "show_title": True, "description": "", "show_description": False, "x": x, "y": y, "w": w, "h": h, **kw}


def viz(chart: str, **kw: object) -> dict:
    base = {"chart": chart, "x": ref("region"), "y": [ref("sales", "sum")], "color": ref("channel"), "series_kind": {}, "size": None, "tooltip": [], "facet": None, "labels": False,
            "stacking": "grouped", "swap_axes": False, "color_scheme": "blues", "series_colors": {}, "legend": "auto", "bins": 8, "page_size": 25, "columns": [],
            "pivot_rows": [ref("region")], "pivot_cols": [ref("channel")], "pivot_values": [ref("sales", "sum")], "pivot_totals": True,
            "levels": [ref("region"), ref("channel")], "region": ref("region"), "lat": ref("lat"), "lon": ref("lon"), "map_mode": "points", "map_geometry": "world"}
    if chart == "histogram":
        base["x"] = ref("sales")
    elif chart == "scatter":
        base.update(x=ref("units"), y=[ref("sales")], color=ref("region"))
    elif chart == "heatmap":
        base.update(x=ref("channel"), y=[ref("region")], color=ref("sales", "sum"))
    elif chart == "box":
        base["y"] = [ref("sales")]
    elif chart == "counter":
        base["y"] = [ref("sales", "sum")]
    elif chart == "combo":
        base["y"] = [ref("sales", "sum"), ref("units", "avg")]
        base["series_kind"] = {"sales": "bar", "units": "line"}
    base.update(kw)
    return base


def definition(datasets: list, pages: list, global_filters: list | None = None) -> dict:
    return {"version": 2, "datasets": datasets, "pages": pages, "global_filters": global_filters or [], "settings": {"canvas_width": "fluid"}}


def read_pdf(data: bytes) -> tuple[int, str]:
    doc = pdfium.PdfDocument(data)
    text = "\n".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
    return len(doc), text


SALES = ("select case when i % 2 = 0 then 'EU' when i % 3 = 0 then 'US' else 'APAC' end as region, case when i % 4 < 2 then 'web' else 'store' end as channel, "
         "cast(date '2025-01-01' + cast(i * 9 as integer) as date) as day, (i * 7) % 101 as sales, i % 13 as units, 40.0 + (i % 7) as lat, -100.0 + (i % 11) as lon from range(120) t(i)")


def main() -> int:
    client = TestClient(app)
    alice, a = person("alice@example.com", "Editor")
    bob, b = person("bob@example.com", "Analyst")
    vera, v = person("vera@example.com", "Viewer")
    eve, e = person("eve@example.com", "Analyst")
    data_access_admin.seed_at_startup("warehouse")  # Databricks' defaults: everyone may create tables in main, nobody may read another person's
    dan, o = person("dan@example.com", "Data Engineer")  # makes the table and publishes the dashboards over it

    def make(name: str, defn: dict, headers: dict = a, credentials: str = "publisher") -> str:
        did = client.post("/api/dashboards", headers=headers, json={"name": name, "draft": defn}).json()["id"]
        assert client.post(f"/api/dashboards/{did}/publish", headers=headers, json={"credentials": credentials}).status_code == 200
        return did

    def share(did: str, *people: dict, by: dict = a) -> None:
        """CAN_VIEW for exactly these people (the call replaces the whole access list)."""
        r = client.put(f"/api/ml-permissions/dashboard/{did}", headers=by, json={"entries": [{"principal_kind": "user", "principal_id": who["id"], "level": "CAN_VIEW"} for who in people]})
        assert r.status_code == 200, r.text

    # ------------------------------------------------------------------------------------------------------------ download: every chart type
    chart_types = list(dashboards_store.CHART_TYPES)
    page_one = [widget(f"c{i}", (i % 2) * 3, (i // 2) * 4, 3, 4, dataset_id="sales", viz=viz(t), title=f"Chart {t}") for i, t in enumerate(chart_types)]
    filter_w = {"id": "f1", "type": "filter", "title": "Region", "show_title": True, "description": "", "show_description": False, "x": 0, "y": 0, "w": 3, "h": 1,
                "dataset_id": "sales", "filter": {"kind": "single", "bindings": [{"kind": "field", "dataset_id": "sales", "field": "region"}], "allow_all": True, "cascade": True, "default": ""}}
    count_w = widget("n1", 3, 0, 3, 1, dataset_id="sales", viz=viz("counter", y=[ref("region", "count")]), title="Rows")
    page_two = [
        {"id": "t1", "type": "text", "title": "", "show_title": False, "description": "", "show_description": False, "x": 0, "y": 0, "w": 2, "h": 2, "text": "# Notes heading\nSome **bold** words."},
        {"id": "i1", "type": "image", "title": "", "show_title": False, "description": "", "show_description": False, "x": 2, "y": 0, "w": 2, "h": 2, "image": {"url": "https://example.com/x.png", "alt": "Logo picture", "fit": "contain"}},
        widget("bad", 4, 0, 2, 2, dataset_id="broken", viz=viz("table"), title="Broken data"),
        widget("short", 0, 2, 3, 3, dataset_id="rows300", viz=viz("table"), title="Three hundred rows"),
        widget("big", 3, 2, 3, 3, dataset_id="big", viz=viz("table"), title="Cut dataset"),
    ]
    defn = definition([dataset("sales", SALES), dataset("broken", "select * from no_such_table_xyz"), dataset("rows300", "select i as n, 'row ' || i as label from range(300) t(i)"),
                       dataset("big", "select i as n from range(20000) t(i)")],
                      [{"id": "p1", "name": "Every chart", "widgets": [filter_w, count_w, *[{**w, "y": w["y"] + 1} for w in page_one]]}, {"id": "p2", "name": "Odds and ends", "widgets": page_two}])
    did = make("Quarterly Review", defn)
    share(did, bob, vera)
    check("every dashboard chart type is part of this check", len(chart_types) >= 15, str(chart_types))

    got = client.get(f"/api/dashboards/{did}/pdf", headers=a)
    check("download: the owner gets a PDF (200, application/pdf)", got.status_code == 200 and got.headers["content-type"] == "application/pdf", got.text[:300])
    check("download: the body is a PDF", got.content[:5] == b"%PDF-")
    disposition = got.headers.get("content-disposition", "")
    check("download: the file is named dashboard-name-YYYY-MM-DD.pdf", bool(re.fullmatch(r'attachment; filename="quarterly-review-\d{4}-\d{2}-\d{2}\.pdf"', disposition)), disposition)
    pages, text = read_pdf(got.content)
    check("download: more than one page, and the page count is in X-PDF-Pages", pages >= 3 and str(pages) == got.headers.get("x-pdf-pages"), f"{pages} {got.headers.get('x-pdf-pages')}")
    check("download: the header carries the name, the publish time and the snapshot time", all(s in text for s in ("Quarterly Review", "Published ", "Snapshot ")))
    check("download: every page shows its section name", "Every chart" in text and "Odds and ends" in text)
    check("download: page x of y is printed", f"Page 1 of {pages}" in text and f"Page {pages} of {pages}" in text)
    check("download: widget titles are printed", all(f"Chart {t}" in text for t in chart_types), str([t for t in chart_types if f"Chart {t}" not in text]))
    check("download: no chart type fails to draw", "could not be drawn" not in text, text[text.find("could not be drawn") - 200:text.find("could not be drawn") + 100])
    native = ("bar", "line", "area", "combo", "scatter", "pie", "heatmap", "histogram", "funnel", "box", "counter", "table", "pivot")
    others = [t for t in chart_types if t not in native]
    check("download: a chart type without a native drawing is shown as a titled table", all(f"{t.replace('wordcloud', 'word cloud').capitalize()} chart, shown as a table" in text for t in others), str(others))
    check("download: a counter shows its value (120 rows)", "120" in text.split())
    check("download: the text widget is printed without its markdown marks", "Notes heading" in text and "bold words" in text and "**" not in text)
    check("download: an image is not fetched, its alt text is printed", "Logo picture" in text and "not loaded" in text)
    check("download: a failing dataset prints its error in its widget, the rest still render", "no_such_table_xyz" in text.lower() or "does not exist" in text.lower() or "catalog error" in text.lower(), text[-400:])
    check("download: a table shows the first rows and says how many there are", re.search(r"Showing first \d+ of 300 rows", text) is not None)
    check("download: a dataset cut at 10,000 rows is marked partial", "cut at 10,000 rows" in text and "partial data" in text.lower())

    again = client.get(f"/api/dashboards/{did}/pdf", headers=a)
    check("download: asking twice works and changes nothing (same pages)", again.status_code == 200 and read_pdf(again.content)[0] == pages)

    # ------------------------------------------------------------------------------------------------------------ pages and filters
    two = client.get(f"/api/dashboards/{did}/pdf", headers=a, params=[("page", "p2")])
    n2, t2 = read_pdf(two.content)
    check("pages: page=p2 prints only that page", two.status_code == 200 and n2 < pages and "Odds and ends" in t2 and "Every chart" not in t2.replace("Chart ", ""), f"{n2} {pages}")
    rev = client.get(f"/api/dashboards/{did}/pdf", headers=a, params=[("page", "p2"), ("page", "p1")])
    _, t_rev = read_pdf(rev.content)
    check("pages: the pages come in the order asked for", t_rev.index("Odds and ends") < t_rev.index("Every chart"))
    check("pages: an unknown page is a 400", client.get(f"/api/dashboards/{did}/pdf", headers=a, params=[("page", "nope")]).status_code == 400)
    check("pages: a page listed twice is a 400", client.get(f"/api/dashboards/{did}/pdf", headers=a, params=[("page", "p1"), ("page", "p1")]).status_code == 400)
    check("filters: text that is not a JSON object is a 400", client.get(f"/api/dashboards/{did}/pdf", headers=a, params={"filters": "[1]"}).status_code == 400
          and client.get(f"/api/dashboards/{did}/pdf", headers=a, params={"filters": "{"}).status_code == 400)
    us = client.get(f"/api/dashboards/{did}/pdf", headers=a, params={"filters": '{"f1": "US"}'})
    check("filters: a selection narrows the rows (US is 20 of 120) and is printed", us.status_code == 200 and "20" in read_pdf(us.content)[1].split(), us.text[:200])

    small = make("Defaults", definition([dataset("sales", SALES)], [{"id": "p1", "name": "Only page", "widgets": [
        {**filter_w, "filter": {**filter_w["filter"], "default": "EU"}}, count_w]}]))
    _, t_def = read_pdf(client.get(f"/api/dashboards/{small}/pdf", headers=a).content)
    check("filters: a filter keeps its saved default (EU is 60 of 120)", "60" in t_def.split() and "EU" in t_def)

    # ------------------------------------------------------------------------------------------------------------ access
    check("access: CAN_VIEW downloads (200)", client.get(f"/api/dashboards/{did}/pdf", headers=b).status_code == 200)
    check("access: a read-only role with CAN_VIEW downloads too", client.get(f"/api/dashboards/{did}/pdf", headers=v).status_code == 200)
    check("access: a person with no access gets 403", client.get(f"/api/dashboards/{did}/pdf", headers=e).status_code == 403)
    check("access: an unknown dashboard is refused like one the person may not see (403)", client.get("/api/dashboards/nope/pdf", headers=a).status_code == 403)
    draft_only = client.post("/api/dashboards", headers=a, json={"name": "Not published", "draft": definition([], [{"id": "p1", "name": "P", "widgets": []}])}).json()["id"]
    check("access: an unpublished dashboard is a 404", client.get(f"/api/dashboards/{draft_only}/pdf", headers=a).status_code == 404)
    check("access: without a token it is refused (401)", client.get(f"/api/dashboards/{did}/pdf").status_code == 401)
    empty = make("Empty one", definition([], [{"id": "p1", "name": "Nothing here", "widgets": []}]))
    check("access: a dashboard with an empty page still makes a PDF", read_pdf(client.get(f"/api/dashboards/{empty}/pdf", headers=a).content)[0] == 1)

    # ------------------------------------------------------------------------------------------------------------ run as: publisher or viewer data permission
    made = client.post("/api/sql/execute", headers=o, json={"statement": "create table main.owner_secret as select 42 as secret_value"})
    secret_read = client.post("/api/sql/execute", headers=b, json={"statement": "select * from main.owner_secret"})
    secret_ds = dataset("s", "select * from main.owner_secret")
    secret_page = [{"id": "p1", "name": "Secret", "widgets": [widget("sec", 0, 0, 3, 3, dataset_id="s", viz=viz("table"), title="Secret values")]}]
    if made.status_code == 200 and secret_read.status_code == 403:
        shared = make("Shared permission", definition([secret_ds], secret_page), headers=o, credentials="publisher")
        share(shared, bob, by=o)
        t_shared = read_pdf(client.get(f"/api/dashboards/{shared}/pdf", headers=b).content)[1]
        check("run as: shared data permission prints the publisher's rows for a viewer who cannot read the table", "42" in t_shared.split(), t_shared[-300:])
        individual = make("Individual permission", definition([secret_ds], secret_page), headers=o, credentials="viewer")
        share(individual, bob, by=o)
        r = client.get(f"/api/dashboards/{individual}/pdf", headers=b)
        t_ind = read_pdf(r.content)[1]
        check("run as: individual data permission shows the viewer the denial, not the rows (PDF still 200)",
              r.status_code == 200 and "42" not in t_ind.split() and ("denied" in t_ind.lower() or "privilege" in t_ind.lower() or "permission" in t_ind.lower()), t_ind[-300:])
        t_owner = read_pdf(client.get(f"/api/dashboards/{individual}/pdf", headers=o).content)[1]
        check("run as: the owner with individual data permission sees the rows", "42" in t_owner.split())
    else:
        check("run as: the workspace is set up so that bob cannot read the owner's table", False, f"create {made.status_code}, bob read {secret_read.status_code}")

    # ------------------------------------------------------------------------------------------------------------ limits: time and slots
    slow = service.RENDER_TIMEOUT_SECONDS
    service.RENDER_TIMEOUT_SECONDS = 0.05
    try:
        timed = client.get(f"/api/dashboards/{did}/pdf", headers=a)
    finally:
        service.RENDER_TIMEOUT_SECONDS = slow
    check("limits: a render over its time answers 504 with a clear message", timed.status_code == 504 and "seconds" in timed.text, f"{timed.status_code} {timed.text[:200]}")
    freed = False
    for _ in range(300):  # the abandoned render stops at its next widget; its slot comes back
        if service._slots._value == service.MAX_CONCURRENT:
            freed = True
            break
        time.sleep(0.1)
    check("limits: the abandoned render gives its slot back", freed)
    check("limits: and the next download works", client.get(f"/api/dashboards/{small}/pdf", headers=a).status_code == 200)
    taken = [service._slots.acquire() for _ in range(service.MAX_CONCURRENT)]
    try:
        busy = client.get(f"/api/dashboards/{small}/pdf", headers=a)
    finally:
        for _ in taken:
            service._slots.release()
    check("limits: with every slot taken the answer is 503 with Retry-After", busy.status_code == 503 and busy.headers.get("retry-after") == str(service.RETRY_AFTER_SECONDS), f"{busy.status_code} {busy.headers}")
    check("limits: and it works again once a slot is free", client.get(f"/api/dashboards/{small}/pdf", headers=a).status_code == 200)

    # ------------------------------------------------------------------------------------------------------------ email
    server = Sink(("127.0.0.1", 0), Smtp)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    destinations_store.create("pdf check mail", f"mailto://sender:secret@example.com:{port}/?smtp=127.0.0.1&mode=insecure&from=lakehouse@example.com", "check")
    mail_dash = make("Mail Report", definition([dataset("sales", SALES)], [{"id": "p1", "name": "Summary", "widgets": [count_w, widget("b1", 0, 1, 6, 4, dataset_id="sales", viz=viz("bar"))]}]))
    share(mail_dash, bob)

    def schedule(**extra: object) -> int:
        r = client.post(f"/api/dashboards/{mail_dash}/schedules", headers=a, json={"name": "Daily", "cron": "0 6 * * *", "timezone": "UTC", "subscribers": ["bob@example.com"], "paused": True, **extra})
        assert r.status_code == 200, r.text
        return r.json()["id"]

    def run(sid: int) -> dict:
        r = client.post(f"/api/dashboards/{mail_dash}/schedules/{sid}/run", headers=a)
        assert r.status_code == 200, r.text
        run_id = r.json()["id"]
        for _ in range(600):
            current = jobs_store.get_run(run_id)
            if current and current["status"] not in jobs_store.ACTIVE_RUN:
                return current
            time.sleep(0.1)
        raise AssertionError("the schedule run did not finish")

    def pdfs(msg: email.message.EmailMessage) -> list:
        return [part for part in msg.iter_attachments() if part.get_content_type() == "application/pdf"]

    sid = schedule()
    sched = client.get(f"/api/dashboards/{mail_dash}/schedules", headers=a).json()["schedules"][0]
    check("email: a new schedule attaches the PDF by default and prints every page", sched["attach_pdf"] is True and sched["pdf_pages"] == [], str(sched))
    before = len(MAILS)
    finished = run(sid)
    check("email: the run succeeds", finished["status"] == "success", str(finished.get("error")))
    check("email: one message reaches the subscriber", len(MAILS) == before + 1, str(len(MAILS)))
    msg = MAILS[-1]
    attached = pdfs(msg)
    name = attached[0].get_filename() if attached else ""
    check("email: the PDF is attached as dashboard-name-YYYY-MM-DD.pdf", len(attached) == 1 and re.fullmatch(r"mail-report-\d{4}-\d{2}-\d{2}\.pdf", name or "") is not None, str(name))
    body = msg.get_body(preferencelist=("plain",))
    body_text = body.get_content() if body else ""
    check("email: the message keeps the link and the row counts and mentions the attachment", f"/dashboards/{mail_dash}/published" in body_text and "sales: 120 rows" in body_text
          and "attached" in body_text, body_text[:300])
    if attached:
        data = attached[0].get_content()
        n, t = read_pdf(data)
        check("email: the attachment is a PDF with the dashboard in it", data[:5] == b"%PDF-" and n >= 1 and "Mail Report" in t and "Summary" in t, f"{n}")
    else:
        check("email: the attachment is a PDF with the dashboard in it", False)

    before = len(MAILS)
    run(sid)
    check("email: running it again sends again (one message, one PDF)", len(MAILS) == before + 1 and len(pdfs(MAILS[-1])) == 1)

    patched = client.patch(f"/api/dashboards/{mail_dash}/schedules/{sid}", headers=a, json={"attach_pdf": False})
    check("email: attach_pdf can be switched off (200, saved)", patched.status_code == 200 and patched.json()["attach_pdf"] is False, patched.text[:200])
    before = len(MAILS)
    run(sid)
    check("email: without attach_pdf the message has no attachment", len(MAILS) == before + 1 and not pdfs(MAILS[-1]))
    bad_pages = client.patch(f"/api/dashboards/{mail_dash}/schedules/{sid}", headers=a, json={"attach_pdf": True, "pdf_pages": ["nope"]})
    check("email: a page the dashboard does not have is refused (400)", bad_pages.status_code == 400, bad_pages.text[:200])
    ok_pages = client.patch(f"/api/dashboards/{mail_dash}/schedules/{sid}", headers=a, json={"attach_pdf": True, "pdf_pages": ["p1"]})
    check("email: a real page id is accepted (200)", ok_pages.status_code == 200 and ok_pages.json()["pdf_pages"] == ["p1"], ok_pages.text[:200])
    check("email: a person who subscribes keeps the PDF option untouched", client.put(f"/api/dashboards/{mail_dash}/schedules/{sid}/subscription", headers=b).json().get("attach_pdf") is True)

    original_start = service.start

    def explode(*args: object, **kwargs: object):
        raise RuntimeError("the drawing library fell over")

    service.start = explode  # type: ignore[assignment]
    try:
        before = len(MAILS)
        failed = run(sid)
    finally:
        service.start = original_start
    check("email: when the PDF cannot be made the message still goes, with a note", len(MAILS) == before + 1 and not pdfs(MAILS[-1])
          and "could not be created" in (MAILS[-1].get_body(preferencelist=("plain",)).get_content() if MAILS[-1].get_body(preferencelist=("plain",)) else ""))
    check("email: ... and the run is recorded as failed with the reason", failed["status"] != "success" and "PDF snapshot" in str(failed.get("error")), str(failed.get("error")))

    limit = service.MAX_BYTES
    service.MAX_BYTES = 10
    try:
        before = len(MAILS)
        big = run(sid)
    finally:
        service.MAX_BYTES = limit
    big_text = MAILS[-1].get_body(preferencelist=("plain",)).get_content() if len(MAILS) == before + 1 and MAILS[-1].get_body(preferencelist=("plain",)) else ""
    check("email: a PDF over the size limit is left out, the message says so and the run still succeeds", len(MAILS) == before + 1 and not pdfs(MAILS[-1])
          and "e-mail limit" in big_text and big["status"] == "success", big_text[:300])

    server.shutdown()

    print("\nall passed" if not failures else f"\n{len(failures)} failed: " + "; ".join(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)
