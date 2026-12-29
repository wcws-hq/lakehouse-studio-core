# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Alert notifications through Apprise: URL validation and masking, message templates, delivery.

Destinations are any Apprise URL (mailto://, slack://, discord://, ntfy://, json:// webhooks, ...). The URL holds the
credentials, so it is stored sealed (alerts.sqlite, destinations.sqlite) and the API returns a masked form.
Message templates use the variables Databricks documents for SQL alerts (`{{ALERT_NAME}}`, `{{ALERT_STATUS}}`, `{{QUERY_RESULT_VALUE}}`, ...).
"""
from concurrent.futures import ThreadPoolExecutor
import base64
import html
import json
import logging
import math
import os
import re
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urlencode, urlsplit, urlunsplit

import apprise
from apprise.plugins.custom_json import NotifyJSON

from app import netsafe
from app.auth import config as auth_config
from app.stores import alerts as store
from app.stores import destinations as workspace_destinations

log = logging.getLogger("alerts")

RESULT_ROWS = 100  # the rows a message shows (Databricks: "Results are limited to the first 100 rows")
VARIABLES = {
    "ALERT_STATUS": "The evaluated alert status: TRIGGERED, OK or ERROR (TEST for a test message)",
    "ALERT_CONDITION": "The alert condition operator",
    "ALERT_THRESHOLD": "The alert threshold: the static value, or the value the reference column held",
    "ALERT_COLUMN": "The alert column name",
    "ALERT_NAME": "The alert name",
    "ALERT_URL": "The alert page URL",
    "QUERY_NAME": "The name of the saved query",
    "QUERY_URL": "The saved query page URL",
    "QUERY_RESULT_TABLE": f"The query result as a plain text table, the first {RESULT_ROWS} rows",
    "QUERY_RESULT_VALUE": "The value that was checked (first row, or the aggregate of the column)",
    "QUERY_RESULT_ROWS": f"The query result rows as a JSON array, the first {RESULT_ROWS} (the aggregated value when the alert aggregates)",
    "QUERY_RESULT_COLS": "The query result columns as a JSON array",
    "ALERT_PREVIOUS_STATUS": "Status at the previous scheduled evaluation",
    "ALERT_CONDITION_TEXT": "The trigger condition in words",
    "ALERT_ERROR": "Error message when the status is ERROR",
    "ALERT_EVALUATED_AT": "Time of the evaluation (UTC)",
}
DEFAULT_SUBJECT = 'Alert "{{ALERT_NAME}}" changed status to {{ALERT_STATUS}}'
DEFAULT_BODY = (
    "Alert: {{ALERT_NAME}}\nStatus: {{ALERT_STATUS}} (was {{ALERT_PREVIOUS_STATUS}})\nCondition: {{ALERT_CONDITION_TEXT}}\n"
    "Value: {{QUERY_RESULT_VALUE}}\nError: {{ALERT_ERROR}}\nEvaluated: {{ALERT_EVALUATED_AT}}\n{{ALERT_URL}}")

_VAR = re.compile(r"\{\{\s*(\w+)\s*\}\}")
_OPERATOR_WORDS = {">": ">", ">=": ">=", "<": "<", "<=": "<=", "==": "=", "!=": "!=", "is_null": "is null", "is_not_null": "is not null"}


def validate_template(text: str | None, what: str) -> None:
    for name in _VAR.findall(text or ""):
        if name not in VARIABLES:
            raise ValueError(f"{what} uses unknown variable {{{{{name}}}}}. Available: {', '.join(VARIABLES)}")


def render(template: str, ctx: dict[str, str]) -> str:
    return _VAR.sub(lambda m: ctx.get(m.group(1), ""), template)


def _alert_url(alert_id: str) -> str:
    return f"{auth_config.frontend_url()}/alerts/detail?id={alert_id}"


def _condition(alert: dict[str, Any], threshold: str | None = None) -> str:
    col = alert["column_name"] or "first column"
    agg = alert.get("aggregation") or "first"
    if agg != "first":
        col = f"{agg}({col})"
    op = _OPERATOR_WORDS.get(alert["operator"], alert["operator"])
    if alert["operator"] in ("is_null", "is_not_null"):
        return f"{col} {op}"
    ref = alert.get("threshold_column")
    if ref:
        label = ref if (alert.get("threshold_aggregation") or "first") == "first" else f"{alert['threshold_aggregation']}({ref})"
        return f"{col} {op} {threshold} (column {label})" if threshold is not None else f"{col} {op} column {label}"
    return f"{col} {op} {alert['threshold']}"


def _cell(v: Any) -> str:
    s = "" if v is None else str(v).replace("\n", " ")
    return s if len(s) <= 40 else s[:37] + "..."


def _text_table(columns: list[str], rows: list[list[Any]]) -> str:
    if not columns:
        return "(no result)"
    body = [[_cell(v) for v in r] for r in rows]
    widths = [max([len(c)] + [len(r[i]) for r in body]) for i, c in enumerate(columns)]
    line = lambda cells: " | ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()  # noqa: E731
    return "\n".join([line(columns), "-+-".join("-" * w for w in widths), *(line(r) for r in body)])


def _html_table(columns: list[str], rows: list[list[Any]]) -> str:
    """The result as an HTML table, every cell escaped (Databricks' QUERY_RESULT_TABLE; only e-mail renders it)."""
    if not columns:
        return "<p>(no result)</p>"
    head = "".join(f"<th>{html.escape(c)}</th>" for c in columns)
    body = "".join("<tr>" + "".join(f"<td>{html.escape(_cell(v))}</td>" for v in r) + "</tr>" for r in rows)
    return f'<table border="1" cellpadding="4" cellspacing="0" style="border-collapse:collapse"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'


def render_html(template: str, ctx: dict[str, str]) -> str:
    """The template as an HTML message for e-mail: text and variable values are escaped and line breaks kept; `{{QUERY_RESULT_TABLE}}` becomes a real table. HTML typed into
    a template is shown as text, not run (Databricks lets templates use a short list of tags; here nothing a template says is trusted as markup)."""
    escape = lambda s: html.escape(s).replace("\n", "<br>\n")  # noqa: E731
    out: list[str] = []
    at = 0
    for m in _VAR.finditer(template):
        out.append(escape(template[at:m.start()]))
        out.append(_html_table(json.loads(ctx["QUERY_RESULT_COLS"] or "[]"), json.loads(ctx["QUERY_RESULT_ROWS"] or "[]")) if m.group(1) == "QUERY_RESULT_TABLE"
                   else escape(ctx.get(m.group(1), "")))
        at = m.end()
    out.append(escape(template[at:]))
    return "".join(out)


def context(alert: dict[str, Any], *, state: str, previous: str, value: str | None, error: str | None, evaluated_at: str, query_name: str | None,
            result: dict[str, Any] | None = None, threshold: str | None = None) -> dict[str, str]:
    """The values of the message variables. `result` is {"columns": [names], "rows": [[...]]} as the query returned it (the aggregated row when the alert aggregates).
    `threshold` is what the value was compared with in this evaluation (what the reference column held); without it the alert's static value is shown."""
    columns = list((result or {}).get("columns") or [])
    rows = list((result or {}).get("rows") or [])[:RESULT_ROWS]
    return {
        "ALERT_NAME": alert["name"], "ALERT_STATUS": state, "ALERT_PREVIOUS_STATUS": previous, "ALERT_CONDITION_TEXT": _condition(alert, threshold),
        "ALERT_CONDITION": alert["operator"], "ALERT_THRESHOLD": threshold if threshold is not None else alert["threshold"] or "", "ALERT_COLUMN": alert["column_name"] or "first column",
        "ALERT_ERROR": error or "none", "ALERT_EVALUATED_AT": evaluated_at, "ALERT_URL": _alert_url(alert["id"]),
        "QUERY_NAME": query_name or "", "QUERY_URL": f"{auth_config.frontend_url()}/sql?saved={alert['query_id']}" if query_name else "",
        "QUERY_RESULT_VALUE": value if value is not None else "none", "QUERY_RESULT_TABLE": _text_table(columns, rows),
        "QUERY_RESULT_ROWS": json.dumps(rows, default=str), "QUERY_RESULT_COLS": json.dumps(columns),
    }


def _connect_hosts(url: str) -> list[str]:
    """Every name the server will open a connection to for this URL: its host, and the mail server an e-mail URL names with `?smtp=` or picks from a provider template."""
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return []  # Apprise reports malformed URLs itself
    hosts = [host] if host else []
    obj = apprise.Apprise.instantiate(url)
    smtp = getattr(obj, "smtp_host", "") if obj is not None else ""
    if smtp and smtp not in hosts:
        hosts.append(smtp)
    return hosts


def _refuse_unsafe_host(url: str) -> None:
    """Destinations make the server open connections, so hosts that resolve to link-local and cloud metadata addresses, loopback or private
    ranges are refused (see app.netsafe; LAKEHOUSE_FETCH_ALLOW_HOSTS lists deliberate exceptions such as a self-hosted webhook receiver or SMTP relay).
    Every host the plugin will connect to is judged, not only the one in the URL (`mailto://u:p@example.com?smtp=127.0.0.1` connects to 127.0.0.1).
    Apprise opens its own sockets, so this judges the name just before the send; it cannot pin the address Apprise then connects to."""
    for host in _connect_hosts(url):
        try:
            netsafe.check_host(host)
        except netsafe.Unresolvable:
            continue  # a name that does not resolve (service tokens such as slack://TokenA/...) is reported by Apprise when a message is sent
        except netsafe.UnsafeTarget as e:
            raise ValueError(f"Destinations cannot point there: {e}") from e


def validate(url: str) -> dict[str, str]:
    """`describe` for a URL someone is saving: the host must also be one the server may connect to."""
    url = url.strip()
    if url:
        _refuse_unsafe_host(url)
    return describe(url)


_VISIBLE_SEGMENT = 8  # path segments up to this long stay readable ("hooks", "services"); longer ones usually are tokens or topics


def _hide(segment: str) -> str:
    return segment if len(segment) <= _VISIBLE_SEGMENT else f"{segment[0]}...{segment[-1]}"


def _mask(obj: Any) -> str:
    """The URL with its secrets hidden, and no query string. Apprise masks passwords and the tokens of services it knows (Slack, Discord,
    Telegram); webhook-style URLs (json://, form://, xml://, ntfy://) keep their secret in a path segment or topic, so long ones are
    shortened the way Apprise does (first and last character)."""
    masked = obj.url(privacy=True).split("?", 1)[0]
    if "..." in masked:
        return masked
    parts = urlsplit(masked)
    netloc = _hide(parts.netloc) if parts.scheme.startswith("ntfy") and "." not in parts.netloc and "@" not in parts.netloc else parts.netloc
    return urlunsplit((parts.scheme, netloc, "/".join(_hide(s) for s in parts.path.split("/")), "", ""))


def describe(url: str) -> dict[str, str]:
    """Parse an Apprise URL without touching the network (safe for listings). Returns {"service", "masked"}; raises ValueError for URLs Apprise does not understand."""
    url = url.strip()
    if not url:
        raise ValueError("A destination URL is required")
    obj = apprise.Apprise.instantiate(url)
    if obj is None:
        raise ValueError("Apprise does not recognise this URL. Examples: mailtos://user:app-password@gmail.com, "
                         "slack://TokenA/TokenB/TokenC/#channel, discord://webhook_id/webhook_token, ntfy://topic, json://host:port/path")
    return {"service": str(obj.service_name), "masked": _mask(obj)}


def send(url: str, title: str, body: str, notify_type: str, *, html: bool = False, attachments: list[tuple[str, bytes]] | None = None) -> tuple[bool, str | None]:
    """Deliver one message (`html`: the body is HTML, which e-mail renders; `attachments`: (file name, content) pairs, which services that carry files send along). Returns (ok, error detail with the URL masked)."""
    try:
        _refuse_unsafe_host(url)
    except ValueError as e:
        return False, str(e)
    ap = apprise.Apprise()
    if not ap.add(url):
        return False, "Apprise rejected the stored URL"
    kind = {"TRIGGERED": apprise.NotifyType.WARNING, "ERROR": apprise.NotifyType.FAILURE, "OK": apprise.NotifyType.SUCCESS}.get(notify_type, apprise.NotifyType.INFO)
    with apprise.LogCapture(level=logging.INFO) as logs, tempfile.TemporaryDirectory(prefix="lh-attach-") as folder:
        paths = []
        for name, content in attachments or []:  # Apprise names an attachment after its file
            path = os.path.join(folder, os.path.basename(name))
            with open(path, "wb") as fh:
                fh.write(content)
            paths.append(path)
        try:
            result = ap.notify(title=title, body=body, notify_type=kind, body_format=apprise.NotifyFormat.HTML if html else None, attach=paths or None)
        except Exception as e:  # noqa: BLE001 - plugins raise assorted network and SMTP errors
            return False, _scrub(str(e), url)
    if result:
        return True, None
    lines = [ln.split(" - ", 2)[-1] for ln in logs.getvalue().splitlines() if "WARNING" in ln or "ERROR" in ln]
    return False, _scrub(" ".join(lines) or "Apprise reported a delivery failure", url)


def _scrub(text: str, url: str, *secrets: str) -> str:
    """`text` with the destination URL replaced by its masked form and every other secret the request carried (the address it was rewritten to, a password, header values) hidden."""
    text = text.replace(url, describe(url)["masked"])
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        text = text.replace(secret, "***")
    return text[:500]


# ---------------------------------------------------------------- the Databricks webhook payload

WEBHOOK_EVENT = "alert_state_change"
WEBHOOK_TIMEOUT_SECONDS = 10.0
WEBHOOK_RESPONSE_BYTES = 64 * 1024
_COMPARISONS = {">": "GREATER_THAN", ">=": "GREATER_THAN_OR_EQUAL", "<": "LESS_THAN", "<=": "LESS_THAN_OR_EQUAL", "==": "EQUAL", "!=": "NOT_EQUAL",
                "is_null": "IS_NULL", "is_not_null": "IS_NOT_NULL"}
_AGGREGATION_NAMES = {"first": "AGGREGATION_UNSPECIFIED", "sum": "SUM", "avg": "AVG", "count": "COUNT", "count_distinct": "COUNT_DISTINCT", "min": "MIN", "max": "MAX",
                      "median": "MEDIAN", "stddev": "STDDEV"}
_PAYLOAD_STATES = ("TRIGGERED", "OK", "ERROR")


def is_webhook(url: str) -> bool:
    """A json:// or jsons:// destination is a webhook: it receives the Databricks `alert_state_change` JSON instead of Apprise's generic message."""
    return isinstance(apprise.Apprise.instantiate(url), NotifyJSON)


def _ms(iso: str) -> int:
    return int(datetime.fromisoformat(iso).timestamp() * 1000)


def _source(column: str, aggregation: str | None) -> dict[str, str]:
    return {"name": column, "display": column, "aggregation": _AGGREGATION_NAMES.get(aggregation or "first", "AGGREGATION_UNSPECIFIED")}


def _threshold_block(alert: dict[str, Any]) -> dict[str, Any] | None:
    """`threshold` of an evaluation: a reference column, or a static value typed like Databricks does (double, bool or string). None for the null checks."""
    if alert["operator"] in ("is_null", "is_not_null"):
        return None
    if alert.get("threshold_column"):
        return {"column": _source(alert["threshold_column"], alert.get("threshold_aggregation"))}
    raw = alert["threshold"] or ""
    if raw.strip().lower() in ("true", "false"):
        return {"value": {"bool_value": raw.strip().lower() == "true"}}
    try:
        number = float(raw)
    except ValueError:
        return {"value": {"string_value": raw}}
    return {"value": {"double_value": number}} if math.isfinite(number) else {"value": {"string_value": raw}}


def _owner_facts(alert: dict[str, Any]) -> tuple[dict[str, str] | None, str | None, str | None]:
    """(owner block, query text, parent folder) for the payload. The query text goes out only when the alert's owner may view the query, like the query name in a message."""
    from app.auth import rbac  # local: the identity layer reads these stores
    from app.stores import notify as notify_store
    from app.stores import queries, workspace
    from app.stores import settings as settings_store
    owner = settings_store.principal_by_username(alert["owner"])
    block = query_text = None
    if owner:
        address = (notify_store.get_user_settings(owner["id"])["email"] or "").strip() or (owner["username"] if "@" in owner["username"] else "")
        block = {"id": owner["id"], "name": owner["display_name"] or owner["username"], **({"email": address} if address else {})}
        q = queries.get(alert["query_id"])
        if q and rbac.can_object(owner["id"], "query", alert["query_id"], "CAN_VIEW"):
            query_text = q["statement"]
    parent = workspace.placements().get(("alert", alert["id"]))
    return block, query_text, f"folders/{parent}" if parent else None


def webhook_payload(alert: dict[str, Any], ctx: dict[str, str], title: str, body: str) -> dict[str, Any]:
    """The JSON a Databricks webhook destination receives when an alert changes state (docs.databricks.com/gcp/en/sql/user/alerts/webhook-payload): `event`, `url_base`, and
    `alert` with the rendered custom subject and body (`title`, `description`, left out when the alert has no custom text) and a snapshot of the alert in `alert.alert`.
    Fields without a value are left out. The evaluation's `state` is the one that caused the notification (a test message says UNKNOWN)."""
    owner, query_text, parent = _owner_facts(alert)
    state = ctx["ALERT_STATUS"] if ctx["ALERT_STATUS"] in _PAYLOAD_STATES else "UNKNOWN"
    cols = json.loads(ctx["QUERY_RESULT_COLS"] or "[]")
    column = alert["column_name"] or (cols[0] if cols and (alert.get("aggregation") or "first") == "first" else "")
    last_triggered = store.last_triggered_at(alert["id"])
    condition: dict[str, Any] = {
        "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"alert:{alert['id']}:condition")),
        "source": _source(column, alert.get("aggregation")),
        "comparison_operator": _COMPARISONS[alert["operator"]],
        "threshold": _threshold_block(alert),
        "empty_result_state": alert["empty_state"],
        "notification": {
            "seconds_to_retrigger": alert["retrigger_seconds"] if alert["notify_frequency"] == "interval" else 1 if alert["notify_frequency"] == "always" else 0,
            "notify_on_ok": bool(alert["notify_on_ok"]),
            "subscriptions": [*({"destination_id": d} for d in store.linked_destination_ids(alert["id"])), *({"user_email": a} for a in alert["subscribers"])],
        },
        "state": state,
        "last_evaluated_at": _ms(ctx["ALERT_EVALUATED_AT"]),
        "last_triggered_at": _ms(last_triggered) if last_triggered else None,
    }
    snapshot: dict[str, Any] = {
        "id": alert["id"], "name": alert["name"], "owner": owner, "created_at": _ms(alert["created_at"]), "parent": parent, "query_text": query_text,
        "warehouse_id": alert["warehouse_id"], "custom_summary": alert["notify_subject"], "custom_description": alert["notify_body"],
        "evaluations": [{k: v for k, v in condition.items() if v is not None}],
        "schedule": {"quartz_cron_schedule": alert["schedule_cron"], "timezone_id": alert["schedule_timezone"], "paused": bool(alert["paused"])} if alert["schedule_cron"] else None,
    }
    return {
        "event": WEBHOOK_EVENT,
        "url_base": f"{auth_config.frontend_url()}/sql",
        "alert": {k: v for k, v in {"title": title if alert["notify_subject"] or ctx["ALERT_STATUS"] == "TEST" else None, "description": body if alert["notify_body"] else None,
                                    "alert": {k: v for k, v in snapshot.items() if v is not None}}.items() if v is not None},
    }


def send_webhook(url: str, payload: dict[str, Any]) -> tuple[bool, str | None]:
    """POST `payload` as JSON to a json:// or jsons:// destination. The address is judged like every destination (loopback and private hosts need LAKEHOUSE_FETCH_ALLOW_HOSTS) and
    the request goes to the address that passed, never to the name again; no redirects, 10 seconds. A user name and password in the URL become HTTP Basic authentication and
    `?+Name=value` becomes a header, as Apprise does for json://; its `:key=value` payload overrides and `verify=no` are ignored (the shape is Databricks', and TLS is always checked).
    Success is any 2xx answer; the error text never holds the URL, its password or header values."""
    try:
        _refuse_unsafe_host(url)
    except ValueError as e:
        return False, str(e)
    obj = apprise.Apprise.instantiate(url)
    if not isinstance(obj, NotifyJSON):
        return False, "Apprise rejected the stored URL"
    host = f"[{obj.host}]" if ":" in obj.host else obj.host
    target = f"{'https' if obj.secure else 'http'}://{host}{f':{obj.port}' if obj.port else ''}{obj.fullpath or '/'}"
    if obj.params:
        target += "?" + urlencode(obj.params)
    headers = {"Content-Type": "application/json", "User-Agent": "LakehouseStudio-Alerts/1", **obj.headers}
    if obj.user:
        headers["Authorization"] = "Basic " + base64.b64encode(f"{obj.user}:{obj.password or ''}".encode()).decode()
    secrets = (target, obj.password or "", *obj.headers.values(), headers.get("Authorization", ""))
    try:
        res = netsafe.fetch(target, method="POST", headers=headers, body=json.dumps(payload).encode(), timeout=WEBHOOK_TIMEOUT_SECONDS, total_seconds=2 * WEBHOOK_TIMEOUT_SECONDS,
                            max_bytes=WEBHOOK_RESPONSE_BYTES, max_redirects=0)
    except Exception as e:  # noqa: BLE001 - httpx raises assorted connect, TLS and timeout errors
        return False, _scrub(f"{type(e).__name__}: {e}" if str(e) else type(e).__name__, url, *secrets)
    if 200 <= res.status < 300:
        return True, None
    answer = res.body[:200].decode("utf-8", "replace").strip()
    return False, _scrub(f"The receiver answered HTTP {res.status}" + (f": {answer}" if answer else ""), url, *secrets)


def send_alert(url: str, alert: dict[str, Any], ctx: dict[str, str], title: str, body: str, payload: Callable[[], dict[str, Any]] | None = None) -> tuple[bool, str | None]:
    """Tell one destination about an alert: the Databricks payload for a webhook (`payload` gives it ready-made when several destinations share it), the message through
    Apprise for every other kind."""
    state = ctx["ALERT_STATUS"]
    if is_webhook(url):
        return send_webhook(url, payload() if payload else webhook_payload(alert, ctx, title, body))
    return send(url, title, body, state)


def message(alert: dict[str, Any], ctx: dict[str, str]) -> tuple[str, str]:
    return (render(alert.get("notify_subject") or DEFAULT_SUBJECT, ctx), render(alert.get("notify_body") or DEFAULT_BODY, ctx))


def should_notify(alert: dict[str, Any], state: str) -> bool:
    """Whether the subscribers are told about a scheduled evaluation that ended in `state`, given the alert as it was (`scheduled_state` is the state of the last scheduled
    evaluation). Like Databricks: a change to TRIGGERED (or ERROR) always notifies; while it stays there, "Just once" is silent, "Each time alert is evaluated" notifies every
    time and "At most every" notifies again once `retrigger_seconds` have passed since the last notification; a return to OK notifies when `notify_on_ok` is set. UNKNOWN never notifies."""
    previous = alert["scheduled_state"]
    if state == "OK":
        return bool(alert["notify_on_ok"]) and previous in ("TRIGGERED", "ERROR")
    if state not in ("TRIGGERED", "ERROR"):
        return False
    if previous != state:
        return True
    if alert["notify_frequency"] == "always":
        return True
    if alert["notify_frequency"] == "interval" and alert["retrigger_seconds"]:
        last = alert["last_notified_at"]
        return last is None or (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() >= alert["retrigger_seconds"]
    return False


RETRY_WAITS = (2, 5)  # seconds before the second and the third attempt of a message that could not be delivered
_REFUSED = "Destinations cannot point there"


def _attempt(send_once: Callable[[], tuple[bool, str | None]], retry: bool = True) -> tuple[bool, str | None]:
    """A delivery with up to two more attempts after a failure (a webhook receiver restarting must not lose the one notification of a change). A destination the server
    refuses to connect to, or one that cannot be reached at all for a reason waiting does not change (`retry` false), is not retried."""
    ok, err = send_once()
    for wait in RETRY_WAITS:
        if ok or not retry or (err or "").startswith(_REFUSED):
            break
        time.sleep(wait)
        ok, err = send_once()
    return ok, err


_MAIL_KIND = {"TRIGGERED": "warning", "ERROR": "failure", "OK": "success", "TEST": "test"}
DELIVERY_WORKERS = 8  # destinations told at the same time: a slow or failing one never holds back the others


def deliver(alert: dict[str, Any], ctx: dict[str, str], evaluation_id: int | None = None) -> None:
    """Send to the alert's own destinations, the workspace destinations linked to it and the e-mail subscribers, all at once, each with its own retries; record the outcome
    on the destination and, as two lists of names, on the evaluation. A json:// or jsons:// destination receives the Databricks `alert_state_change` payload (built once for
    all of them), every other destination the rendered message through Apprise, and e-mail subscribers the message as HTML with the result as a table."""
    from app.notify import service  # local: the notification service imports this module
    title, body = message(alert, ctx)
    state = ctx["ALERT_STATUS"]
    built: list[dict[str, Any]] = []
    built_lock = threading.Lock()

    def payload() -> dict[str, Any]:
        with built_lock:
            if not built:
                built.append(webhook_payload(alert, ctx, title, body))
            return built[0]

    targets: list[tuple[str, Callable[[], tuple[bool, str | None]], Callable[[bool, str | None], None], bool]] = []  # label, send, record, retry
    for d in store.destinations(alert["id"], with_url=True):
        targets.append((d["label"], lambda d=d: send_alert(d["url"], alert, ctx, title, body, payload), lambda ok, err, d=d: store.record_delivery(d["id"], ok, err), True))
    for did in store.linked_destination_ids(alert["id"]):
        try:
            ws = workspace_destinations.get(did, with_url=True)
        except workspace_destinations.NotFound:
            continue  # deleted in workspace settings
        targets.append((ws["name"], lambda ws=ws: send_alert(ws["url"], alert, ctx, title, body, payload), lambda ok, err, did=did: workspace_destinations.record_delivery(did, ok, err), True))
    mail_ready = service.mail_server_status()["configured"]
    mail_body = render_html(alert.get("notify_body") or DEFAULT_BODY, ctx) if alert["subscribers"] else ""
    for address in alert["subscribers"]:
        targets.append((address, lambda address=address: service.send_email(address, title, mail_body, _MAIL_KIND.get(state, "info"), html=True), lambda ok, err: None, mail_ready))

    def one(target: tuple[str, Callable[[], tuple[bool, str | None]], Callable[[bool, str | None], None], bool]) -> bool:
        label, send_once, record, retry = target
        ok, err = _attempt(send_once, retry)
        record(ok, err)
        if not ok:
            log.warning("alert %s: notification to %s failed: %s", alert["id"], label, err)
        return ok

    notified: list[str] = []
    failed: list[str] = []
    if targets:
        with ThreadPoolExecutor(max_workers=min(DELIVERY_WORKERS, len(targets)), thread_name_prefix="alert-notify") as pool:
            outcomes = list(pool.map(one, targets))
        for (label, *_), ok in zip(targets, outcomes):
            (notified if ok else failed).append(label)
    if evaluation_id is not None:
        store.record_evaluation_delivery(evaluation_id, notified, failed)


def deliver_async(alert: dict[str, Any], ctx: dict[str, str], evaluation_id: int | None = None) -> None:
    """Fire and forget so slow SMTP or webhook endpoints never delay an evaluation."""
    threading.Thread(target=deliver, args=(alert, ctx, evaluation_id), name="alert-notify", daemon=True).start()
