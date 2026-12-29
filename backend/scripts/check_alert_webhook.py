#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for what a SQL alert sends to a webhook destination. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_alert_webhook.py

A json:// or jsons:// destination receives the Databricks `alert_state_change` JSON (docs.databricks.com/gcp/en/sql/user/alerts/webhook-payload); every other kind of destination
still goes through Apprise. Runs the notifier in-process against a throwaway LAKEHOUSE_HOME and a receiver of its own (stdlib http.server on 127.0.0.1). The receiver is
reachable because the check lists 127.0.0.1 in LAKEHOUSE_FETCH_ALLOW_HOSTS, the way an operator would; the guard itself is not touched, and one step shows it still refuses.

  shape         exact keys of the TRIGGERED and OK payloads, the evaluation, the threshold in its three forms, fields left out when there is nothing to say
  headers       JSON content type, HTTP Basic authentication from the URL, header options of the URL
  apprise       a destination that is not a webhook is delivered through Apprise (a form post), never the Databricks payload
  retries       a 500 then success is delivered after a retry and recorded as sent; a receiver that keeps failing ends as failed with the other destinations still told
  scrubbing     the error text of a failed webhook holds neither the URL path, the password, nor a header value
  guard         a private host, the cloud metadata address and a loopback host that is not listed are refused and not retried
  email         subscribers get the message as HTML with the result as an escaped table; other destinations keep the text table
  test          a test message is a payload with state UNKNOWN and the [Test] title
"""
import json
import os
import socket
import sys
import tempfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-alert-webhook-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_FETCH_ALLOW_HOSTS"] = "127.0.0.1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import notifier  # noqa: E402
from app.notify import service  # noqa: E402
from app.stores import alerts as store  # noqa: E402

failures: list[str] = []
notifier.RETRY_WAITS = (0.05, 0.05)  # the retries of production wait 2 and 5 seconds; the schedule is not what this check is about


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


class Receiver:
    """Records every request; answers by path: /ok 200, /flaky 500 once then 200, anything else under /dead 500."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                with outer.lock:
                    outer.requests.append({"path": self.path, "headers": dict(self.headers), "body": body})
                    seen = sum(1 for r in outer.requests if r["path"] == self.path)
                status = 500 if self.path.startswith("/dead") or (self.path == "/flaky" and seen == 1) else 200
                self.send_response(status)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok" if status == 200 else b"no")

            def log_message(self, *args) -> None:  # noqa: D401
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def to(self, path: str) -> list[dict]:
        with self.lock:
            return [r for r in self.requests if r["path"] == path]

    def json(self, path: str) -> dict:
        return json.loads(self.to(path)[-1]["body"])


def make(**kw) -> dict:
    base = dict(name="Daily revenue", query_id="q", column_name="total", operator=">", threshold="100000", empty_state="OK", schedule_cron="0 0 * * * ?", paused=False,
                owner="alex@example.com", notify_on_ok=True, notify_frequency="interval", retrigger_seconds=3600, aggregation="sum")
    return store.create(**{**base, **kw})


def context(alert: dict, state: str = "TRIGGERED", threshold: str | None = None) -> dict:
    return notifier.context(alert, state=state, previous="OK", value="123456", threshold=threshold, error=None, evaluated_at=store.now_iso(), query_name="Revenue",
                            result={"columns": ["total"], "rows": [[123456]]})


def record(alert: dict, state: str) -> int:
    got = store.record_evaluation(alert["id"], evaluated_at=store.now_iso(), state=state, value="1", error=None, duration_ms=1, trigger="schedule")
    assert got is not None
    return got["id"]


def shape(rx: Receiver) -> None:
    alert = make(notify_subject='Alert "{{ALERT_NAME}}" is {{ALERT_STATUS}}', notify_body="Revenue is {{QUERY_RESULT_VALUE}}", subscribers=["ops@example.com"])
    store.add_destination(alert["id"], "hook", f"json://127.0.0.1:{rx.port}/shape")
    alert = store.get(alert["id"])
    evaluation = record(alert, "TRIGGERED")
    notifier.deliver(alert, context(alert), evaluation)
    sent = rx.json("/shape")
    check("shape: the envelope is exactly event, url_base and alert", sorted(sent) == ["alert", "event", "url_base"] and sent["event"] == "alert_state_change"
          and sent["url_base"].endswith("/sql"))
    check("shape: alert holds the rendered custom subject and body and the snapshot", sorted(sent["alert"]) == ["alert", "description", "title"]
          and sent["alert"]["title"] == 'Alert "Daily revenue" is TRIGGERED' and sent["alert"]["description"] == "Revenue is 123456")
    snap = sent["alert"]["alert"]
    check("shape: the snapshot keys are the documented ones (no owner or parent for an alert nobody owns here, no warehouse)",
          sorted(snap) == ["created_at", "custom_description", "custom_summary", "evaluations", "id", "name", "schedule"],
          detail=str(sorted(snap)))
    check("shape: the snapshot values", snap["id"] == alert["id"] and snap["name"] == "Daily revenue" and isinstance(snap["created_at"], int)
          and snap["custom_summary"] == alert["notify_subject"] and snap["custom_description"] == "Revenue is {{QUERY_RESULT_VALUE}}"
          and snap["schedule"] == {"quartz_cron_schedule": "0 0 * * * ?", "timezone_id": "UTC", "paused": False})
    (cond,) = snap["evaluations"]
    check("shape: the evaluation keys are the documented ones", sorted(cond) == ["comparison_operator", "empty_result_state", "id", "last_evaluated_at", "last_triggered_at",
                                                                                 "notification", "source", "state", "threshold"], detail=str(sorted(cond)))
    check("shape: the evaluation values", cond["state"] == "TRIGGERED" and cond["comparison_operator"] == "GREATER_THAN" and cond["empty_result_state"] == "OK"
          and cond["source"] == {"name": "total", "display": "total", "aggregation": "SUM"} and cond["threshold"] == {"value": {"double_value": 100000.0}}
          and isinstance(cond["last_evaluated_at"], int) and cond["last_triggered_at"] >= cond["last_evaluated_at"] - 5000)
    check("shape: the notification block", cond["notification"] == {"seconds_to_retrigger": 3600, "notify_on_ok": True, "subscriptions": [{"user_email": "ops@example.com"}]})

    store.record_evaluation(alert["id"], evaluated_at=store.now_iso(), state="OK", value="1", error=None, duration_ms=1, trigger="schedule")
    notifier.deliver(alert, context(alert, "OK"), None)
    back = rx.json("/shape")["alert"]["alert"]["evaluations"][0]
    check("shape: the next message, the return to OK, says OK and still knows when it last triggered", back["state"] == "OK" and back["last_triggered_at"] == cond["last_triggered_at"])
    check("shape: two messages reached the receiver, one per change", len(rx.to("/shape")) == 2)

    quiet = make(name="plain", aggregation="first", notify_frequency="once", notify_on_ok=False, schedule_cron=None, column_name=None)
    store.add_destination(quiet["id"], "hook", f"json://127.0.0.1:{rx.port}/quiet")
    quiet = store.get(quiet["id"])
    notifier.deliver(quiet, notifier.context(quiet, state="ERROR", previous="OK", value=None, error="boom", evaluated_at=store.now_iso(), query_name=None,
                                             result={"columns": ["first"], "rows": []}), None)
    sent = rx.json("/quiet")
    only = sent["alert"]["alert"]
    ev = only["evaluations"][0]
    check("shape: no custom text means no title, description, custom_*, schedule, owner, parent or query_text", sorted(sent["alert"]) == ["alert"]
          and sorted(only) == ["created_at", "evaluations", "id", "name"], detail=str(sorted(only)))
    check("shape: never triggered leaves last_triggered_at out; ERROR is the state; aggregation unspecified; notify once is zero seconds",
          ev["state"] == "ERROR" and "last_triggered_at" not in ev and ev["source"]["aggregation"] == "AGGREGATION_UNSPECIFIED"
          and ev["notification"] == {"seconds_to_retrigger": 0, "notify_on_ok": False, "subscriptions": []})

    forms = {"==": ("EQUAL", "5", {"double_value": 5.0}), "!=": ("NOT_EQUAL", "true", {"bool_value": True}), "<": ("LESS_THAN", "abc", {"string_value": "abc"}),
             "<=": ("LESS_THAN_OR_EQUAL", "2.5", {"double_value": 2.5}), ">=": ("GREATER_THAN_OR_EQUAL", "nan", {"string_value": "nan"})}
    typed = []
    for op, (name, raw, value) in forms.items():
        a = make(name=f"t{op}", operator=op, threshold=raw)
        typed.append(notifier.webhook_payload(a, context(a), "t", "b")["alert"]["alert"]["evaluations"][0])
        typed[-1]["_expect"] = (name, {"value": value})
    check("shape: static thresholds are typed double, bool or string and every operator has its name",
          all(t["comparison_operator"] == t["_expect"][0] and t["threshold"] == t["_expect"][1] for t in typed))
    column = make(name="col", threshold=None, threshold_column="limit", threshold_aggregation="max")
    cond = notifier.webhook_payload(column, context(column, threshold="9"), "t", "b")["alert"]["alert"]["evaluations"][0]
    check("shape: a reference column goes out as threshold.column with its aggregation", cond["threshold"] == {"column": {"name": "limit", "display": "limit", "aggregation": "MAX"}})
    nulls = make(name="nulls", operator="is_null", threshold=None)
    cond = notifier.webhook_payload(nulls, context(nulls), "t", "b")["alert"]["alert"]["evaluations"][0]
    check("shape: a null check has no threshold", cond["comparison_operator"] == "IS_NULL" and "threshold" not in cond)


def headers(rx: Receiver) -> None:
    alert = make(name="headers")
    password = os.urandom(12).hex()
    store.add_destination(alert["id"], "auth", f"json://deploy:{password}@127.0.0.1:{rx.port}/headers?+X-Api-Key=KEYVALUE12345&-team=ops")
    alert = store.get(alert["id"])
    notifier.deliver(alert, context(alert), None)
    (got,) = rx.to("/headers?team=ops")
    seen = {k.lower(): v for k, v in got["headers"].items()}
    import base64
    check("headers: JSON content type", seen["content-type"] == "application/json")
    check("headers: HTTP Basic authentication from the URL's user and password", seen.get("authorization") == "Basic " + base64.b64encode(f"deploy:{password}".encode()).decode())
    check("headers: a +Name=value option of the URL is a header, a -name=value option a query argument", seen.get("x-api-key") == "KEYVALUE12345")
    check("headers: the body is the Databricks payload", json.loads(got["body"])["event"] == "alert_state_change")


def apprise_path(rx: Receiver) -> None:
    check("apprise: json and jsons are webhooks, form, xml, e-mail and chat services are not",
          notifier.is_webhook("json://h/x") and notifier.is_webhook("jsons://h/x") and not any(notifier.is_webhook(u) for u in ("form://h/x", "xml://h/x", "mailto://u:p@example.com", "ntfy://topic")))
    alert = make(name="apprise")
    store.add_destination(alert["id"], "form hook", f"form://127.0.0.1:{rx.port}/form")
    alert = store.get(alert["id"])
    notifier.deliver(alert, context(alert), None)
    (got,) = rx.to("/form")
    seen = {k.lower(): v for k, v in got["headers"].items()}
    fields = urllib.parse.parse_qs(got["body"].decode())
    check("apprise: a form:// destination gets the Apprise form post, not the Databricks payload",
          seen["content-type"].startswith("application/x-www-form-urlencoded") and "alert_state_change" not in got["body"].decode() and "message" in fields,
          detail=got["body"].decode()[:120])
    check("apprise: and its message is the rendered text", "Alert: apprise" in " ".join(fields.get("message", [])) and "Status: TRIGGERED" in " ".join(fields.get("message", [])))


def retries(rx: Receiver) -> None:
    alert = make(name="retries")
    store.add_destination(alert["id"], "flaky", f"json://127.0.0.1:{rx.port}/flaky")
    store.add_destination(alert["id"], "good", f"json://127.0.0.1:{rx.port}/ok")
    store.add_destination(alert["id"], "dead", f"json://127.0.0.1:{rx.port}/dead/SECRETPATH98765")
    alert = store.get(alert["id"])
    evaluation = record(alert, "TRIGGERED")
    notifier.deliver(alert, context(alert), evaluation)
    check("retries: a 500 then success is sent twice and recorded as sent", len(rx.to("/flaky")) == 2)
    shown = {d["label"]: d for d in store.destinations(alert["id"])}
    check("retries: the flaky destination ends SENT, the good one SENT once", shown["flaky"]["last_status"] == "SENT" and shown["flaky"]["last_error"] is None
          and shown["good"]["last_status"] == "SENT" and len(rx.to("/ok")) == 1)
    check("retries: the dead one was tried three times and ended FAILED", len(rx.to("/dead/SECRETPATH98765")) == 3 and shown["dead"]["last_status"] == "FAILED")
    outcome = store.evaluations(alert["id"], 1)[0]
    check("retries: the evaluation says who was told and who was not, the others unharmed", sorted(outcome["notified"]) == ["flaky", "good"] and outcome["failed"] == ["dead"]
          and outcome["sending"] is False)
    error = shown["dead"]["last_error"] or ""
    check("retries: the receiver's answer is in the error", "HTTP 500" in error and "no" in error, detail=error)
    check("scrubbing: the error holds neither the secret path nor the host's own address spelling of it", "SECRETPATH98765" not in error)


def scrubbing() -> None:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    closed = sock.getsockname()[1]
    sock.close()  # nothing listens here any more
    alert = make(name="scrub")
    password = "hunter2-hunter2"
    url = f"json://svc:{password}@127.0.0.1:{closed}/path/TOKEN4567890?+Authorization=Bearer%20BEARERSECRET"
    ok, error = notifier.send_alert(url, alert, context(alert), "t", "b")
    error = error or ""
    check("scrubbing: a refused connection fails with a reason", ok is False and error != "", detail=error)
    check("scrubbing: and the reason has no password, token path or header value",
          not any(secret in error for secret in (password, "TOKEN4567890", "BEARERSECRET", "svc:")), detail=error)
    slept = []
    original = notifier.time.sleep
    notifier.time.sleep = lambda s: slept.append(s)
    try:
        ok, error = notifier._attempt(lambda: notifier.send_alert(url, alert, context(alert), "t", "b"))  # noqa: SLF001
    finally:
        notifier.time.sleep = original
    check("scrubbing: a destination that is down is retried twice", ok is False and len(slept) == 2)


def guard() -> None:
    alert = make(name="guard")
    slept: list[float] = []
    original = notifier.time.sleep
    notifier.time.sleep = lambda s: slept.append(s)
    try:
        for host in ("10.0.0.5", "192.168.1.20", "169.254.169.254", "172.16.0.9"):
            ok, error = notifier._attempt(lambda host=host: notifier.send_alert(f"json://{host}/hook/TOKEN", alert, context(alert), "t", "b"))  # noqa: SLF001
            check(f"guard: json://{host} is refused with the reason and not retried", ok is False and (error or "").startswith("Destinations cannot point there") and not slept,
                  detail=str(error))
        os.environ["LAKEHOUSE_FETCH_ALLOW_HOSTS"] = ""
        ok, error = notifier._attempt(lambda: notifier.send_alert("json://127.0.0.1:9/hook", alert, context(alert), "t", "b"))  # noqa: SLF001
        check("guard: loopback is refused when the operator has not listed it", ok is False and (error or "").startswith("Destinations cannot point there") and not slept, detail=str(error))
    finally:
        os.environ["LAKEHOUSE_FETCH_ALLOW_HOSTS"] = "127.0.0.1"
        notifier.time.sleep = original
    try:
        notifier.validate("json://10.0.0.5/hook")
        saved = True
    except ValueError:
        saved = False
    check("guard: saving such a destination is refused too", saved is False)


def email() -> None:
    sent: list[dict] = []
    original = (service.send_email, service.mail_server_status)
    service.send_email = lambda address, title, body, kind, *, html=False: sent.append({"address": address, "title": title, "body": body, "html": html}) or (True, None)
    service.mail_server_status = lambda: {"configured": True, "masked": "smtp://x"}
    try:
        alert = make(name="mail <b>", subscribers=["ops@example.com"], notify_body="Result:\n{{QUERY_RESULT_TABLE}}\nOwner said {{ALERT_NAME}}")
        ctx = notifier.context(alert, state="TRIGGERED", previous="OK", value="1", error=None, evaluated_at=store.now_iso(), query_name=None,
                               result={"columns": ["a", "b<script>"], "rows": [["x<img src=1>", 2]]})
        notifier.deliver(alert, ctx, None)
    finally:
        service.send_email, service.mail_server_status = original
    (mail,) = sent
    check("email: a subscriber gets the HTML flag, the result as a table, line breaks kept",
          mail["html"] is True and "<table" in mail["body"] and "<th>a</th>" in mail["body"] and "<br>" in mail["body"])
    check("email: everything in it is escaped (cells, column names, the alert name, markup typed in a template)",
          "<script>" not in mail["body"] and "<img" not in mail["body"] and "&lt;script&gt;" in mail["body"] and "mail &lt;b&gt;" in mail["body"])
    check("email: the plain message for other destinations keeps the text table", "| b<script>" in ctx["QUERY_RESULT_TABLE"] and "<table" not in ctx["QUERY_RESULT_TABLE"])
    check("email: no result is said in words", "(no result)" in notifier.render_html("{{QUERY_RESULT_TABLE}}", notifier.context(alert, state="OK", previous="OK", value=None, error=None,
                                                                                                                        evaluated_at=store.now_iso(), query_name=None)))


def test_message(rx: Receiver) -> None:
    alert = make(name="tested", notify_subject="{{ALERT_NAME}} is {{ALERT_STATUS}}")
    ctx = notifier.context(alert, state="TEST", previous="OK", value=None, error=None, evaluated_at=store.now_iso(), query_name=None)
    title, body = notifier.message(alert, ctx)
    ok, error = notifier.send_alert(f"json://127.0.0.1:{rx.port}/test", alert, ctx, "[Test] " + title, body)
    sent = rx.json("/test")
    check("test: the test message is delivered as a payload", ok and error is None)
    check("test: its state is UNKNOWN (never TRIGGERED: nothing downstream should act on it) and its title says Test",
          sent["alert"]["alert"]["evaluations"][0]["state"] == "UNKNOWN" and sent["alert"]["title"] == "[Test] tested is TEST")


def main() -> int:
    rx = Receiver()
    for step in (lambda: shape(rx), lambda: headers(rx), lambda: apprise_path(rx), lambda: retries(rx), scrubbing, guard, email, lambda: test_message(rx)):
        step()
    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
