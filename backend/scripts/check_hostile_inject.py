#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for injection and outbound-address hardening found by the hostile-input review. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_hostile_inject.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled. It checks that

  literals     `engines.base.quote_string` and `quote_ident` give back exactly the text that was put in, on a live chDB session (a backslash is an escape there) and on
               DuckDB (it is not), for a backslash, quotes, a `' or 1=1 --` tail, a newline and non-ASCII text
  parameters   a dashboard dataset parameter holding a backslash and a quote is a value: it matches nothing, and a value that is a backslash matches itself
  chDB catalog the catalog explorer and the chDB engine's own metadata queries look a hostile table name up as a name: 404 or an empty list, never the columns of
               information_schema, never a SQL syntax error in the answer (called twice: the same answer)
  names        quality suites refuse a table name with a backslash
  push         a Web Push subscription must be https and may not point at a loopback, private, link-local or metadata host (the server posts to it); sending to such an
               address connects to nothing (a canary server on this machine sees no request)
  telemetry    the OTLP endpoint refuses link-local and metadata addresses and still accepts a collector on localhost
  isolation    a private notebook, saved query, dashboard, secret, model, MCP server and Vyx chat made by one Editor answer another Editor, an Analyst and a Viewer 403 or
               404 for read, change and delete, and the owner's copy is unchanged afterwards
  sort         a hostile sort or order value on the list routes is a 400, never a 5xx
"""
import atexit
import base64
import json
import os
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-hostileinject-")
atexit.register(shutil.rmtree, HOME, True)
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR", "LAKEHOUSE_FETCH_ALLOW_HOSTS"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["LAKEHOUSE_PORT_OFFSET"] = "7400"  # managed services of this check never share a port with a workspace running on the default ports
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.engines import get_engine  # noqa: E402
from app.engines.base import quote_ident, quote_string  # noqa: E402
from app.main import app  # noqa: E402
from app.notify import push  # noqa: E402
from app.ops import limits, tracing  # noqa: E402
from app.quality import common as quality_common  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []
HOSTILE = ["x\\", "x\\' or 1=1 --", "x'", 'x"', 'x\\"; select 1; --', "a\nb", "ünï\u202e💥", "x\\\\", "'", "\\"]


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def token(p: dict, **kw) -> dict[str, str]:
    kw = kw or {"all_permissions": True, "allow_admin": False}
    return {"Authorization": f"Bearer {settings_store.create_token(p['id'], creator=p, comment='hostile inject check', lifetime_days=1, **kw)[1]}"}


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    return p, token(p)


def denied(r) -> bool:
    return r.status_code in (401, 403, 404)


def push_keys() -> dict[str, str]:
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    point = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    b64 = lambda raw: base64.urlsafe_b64encode(raw).rstrip(b"=").decode()  # noqa: E731
    return {"p256dh": b64(point), "auth": b64(os.urandom(16))}


class Canary(BaseHTTPRequestHandler):
    seen: list[str] = []

    def _any(self) -> None:
        Canary.seen.append(f"{self.command} {self.path}")
        self.send_response(201)
        self.end_headers()

    do_GET = do_POST = do_PUT = do_HEAD = _any

    def log_message(self, *args) -> None:
        pass


def literals() -> None:
    """Round trip through live engines: what goes in as a name or a string comes back as the same text."""
    from chdb import session as chdb_session

    folder = tempfile.mkdtemp(prefix="lh-chdb-check-", dir=HOME)
    s = chdb_session.Session(folder)
    duck = get_engine("duckdb")
    bad: list[str] = []
    for text in HOSTILE:
        try:
            got = str(s.query(f"select {quote_string(text, 'chdb')}", "JSONCompact"))
            if json.loads(got)["data"][0][0] != text:
                bad.append(f"chdb string {text!r}")
        except Exception as e:  # noqa: BLE001
            bad.append(f"chdb string {text!r}: {str(e)[:60]}")
        try:
            got = str(s.query(f"select 1 as {quote_ident(text, 'chdb')}", "JSONCompact"))
            if json.loads(got)["meta"][0]["name"] != text:
                bad.append(f"chdb ident {text!r}")
        except Exception as e:  # noqa: BLE001
            bad.append(f"chdb ident {text!r}: {str(e)[:60]}")
        try:
            if duck.execute(f"select {quote_string(text, 'duckdb')}").rows[0][0] != text:
                bad.append(f"duckdb string {text!r}")
        except Exception as e:  # noqa: BLE001
            bad.append(f"duckdb string {text!r}: {str(e)[:60]}")
        try:
            if duck.execute(f"select 1 as {quote_ident(text, 'duckdb')}").columns[0] != text:
                bad.append(f"duckdb ident {text!r}")
        except Exception as e:  # noqa: BLE001
            bad.append(f"duckdb ident {text!r}: {str(e)[:60]}")
    check("literals: strings and identifiers survive a round trip on chDB and DuckDB", not bad, "; ".join(bad[:4]))
    check("literals: Spark names are backticked, a backtick is doubled", quote_ident("a`b\\", "spark") == "`a``b\\`" and quote_string("a\\'b", "spark") == "'a\\\\''b'")


def parameters() -> None:
    """A dashboard or SQL parameter is a value, never SQL: a value with a backslash and a quote matches nothing, and a value that is a backslash matches itself."""
    from app import dashboard_refresh

    declared = [{"name": "p", "type": "string", "default": "a"}]
    sql = "select v from (values ('x\\\\'), ('y')) t(v) where v = :p"
    bad = []
    for value, expected in (("x\\", [["x\\"]]), ("y", [["y"]]), ("x\\' or 1=1 --", []), ("' or '1'='1", []), ("\\", []), ("x\\\\", [])):
        for _ in range(2):
            try:
                rows = dashboard_refresh.execute_dataset(sql, {"p": value}, declared=declared)["rows"]
            except Exception as e:  # noqa: BLE001
                rows = [[f"error: {str(e)[:60]}"]]
            if rows != expected:
                bad.append(f"{value!r} -> {rows}")
    check("parameters: a dataset parameter with a backslash or a quote is only ever a value (twice)", not bad, "; ".join(bad[:3]))


def chdb_catalog(client: TestClient, owner: dict[str, str]) -> None:
    bad: list[str] = []
    for name in ("x%5C", "x%5C%27%20or%201%3D1%20--", "x%27", "x%22"):
        first = [client.get(f"/api/catalog/table/default/default/{name}?engine=chdb", headers=owner) for _ in range(2)]
        cols = [client.get(f"/api/catalog/columns?schema=default&table={name}&engine=chdb", headers=owner) for _ in range(2)]
        for r in first:
            if r.status_code != 404 or "yntax" in r.text:
                bad.append(f"table {name}: {r.status_code} {r.text[:60]}")
        for r in cols:
            if r.status_code != 200 or r.json() != []:
                bad.append(f"columns {name}: {r.status_code} {r.text[:60]}")
        if first[0].status_code != first[1].status_code or cols[0].text != cols[1].text:
            bad.append(f"{name}: not the same twice")
    check("chDB catalog: a hostile table name is looked up as a name (404, no columns, no syntax error), twice the same", not bad, "; ".join(bad[:4]))
    engine = get_engine("chdb")
    inner = getattr(engine, "inner", engine)
    check("chDB engine: tables() and columns() take a hostile schema or table as a name",
          all(inner.tables(t) == [] and inner.columns(t, t) == [] for t in ("x\\", "x\\' or 1=1 --", "x'")))
    try:
        quality_common.split_fqn("c.s.t\\")
        refused = False
    except quality_common.QualityError:
        refused = True
    check("names: quality suites refuse a table name with a backslash", refused and quality_common.split_fqn("c.s.t") == ("c", "s", "t"))


def outbound(client: TestClient, editor: dict[str, str], owner: dict[str, str]) -> None:
    server = HTTPServer(("127.0.0.1", 0), Canary)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    keys = push_keys()
    refused = {
        "plain http": "http://example.com/x", "http loopback": f"http://127.0.0.1:{port}/x", "https loopback": f"https://127.0.0.1:{port}/x", "https localhost": f"https://localhost:{port}/x",
        "https ::1": f"https://[::1]:{port}/x", "https mapped": f"https://[::ffff:127.0.0.1]:{port}/x", "https decimal": f"https://2130706433:{port}/x", "https octal": f"https://0177.0.0.1:{port}/x",
        "https hex": f"https://0x7f.0.0.1:{port}/x", "https metadata": "https://169.254.169.254/latest/meta-data/", "https metadata v6": "https://[fd00:ec2::254]/", "https private": "https://10.0.0.5/x",
        "https userinfo": "https://user:pw@example.com/x", "https no host": "https:///x",
    }
    bad = []
    for label, url in refused.items():
        for _ in range(2):
            r = client.post("/api/notifications/push/subscriptions", headers=editor, json={"endpoint": url, "keys": keys})
            if r.status_code != 422:
                bad.append(f"{label}: {r.status_code}")
    check("push: a subscription to a non-https, loopback, private, link-local or metadata address, or with credentials, is a 422 (twice)", not bad, "; ".join(bad[:4]))
    before = len(Canary.seen)
    outcomes = [push.send(url, keys, {"title": "x"}) for url in (f"https://127.0.0.1:{port}/x", f"http://127.0.0.1:{port}/x", f"https://localhost:{port}/x", f"https://[::1]:{port}/x")]
    check("push: sending to a loopback address connects to nothing and reports a failure", len(Canary.seen) == before and all(not ok and not gone for ok, _error, gone in outcomes),
          f"{Canary.seen[before:]} {outcomes}")
    server.shutdown()
    for url in ("http://169.254.169.254/x", "https://169.254.169.254/x", "http://[fd00:ec2::254]:4318", "http://2852039166/x"):
        try:
            tracing.validate_endpoint(url)
            ok = False
        except ValueError:
            ok = True
        check(f"telemetry: {url} is refused", ok)
    check("telemetry: a collector on localhost and the empty value (export off) still pass", tracing.validate_endpoint("http://localhost:4318") == "http://localhost:4318" and tracing.validate_endpoint("") == "")
    r = client.put("/api/ops/telemetry", headers=owner, json={"endpoint": "http://169.254.169.254/x"})
    check("telemetry: the route answers 400 for a metadata address and keeps the setting", r.status_code == 400 and tracing.configured()["endpoint"] != "http://169.254.169.254/x", r.text[:80])


def isolation(client: TestClient, a: dict[str, str], others: dict[str, dict[str, str]]) -> None:
    home = client.get("/api/workspace/nodes", headers=a).json()["folder"]["id"]
    mk = lambda path, body: client.post(path, headers=a, json=body).json()  # noqa: E731
    nb = mk("/api/workspace/nodes", {"parent_id": home, "name": "inject notebook", "kind": "notebook", "language": "python"})
    query = mk("/api/queries", {"name": "inject query", "statement": "select 1"})
    dash = mk("/api/dashboards", {"name": "inject dashboard"})
    secret = mk("/api/secrets", {"scope": "user", "key": "inject-key", "value": "inject-value-1"})
    model = client.post("/api/models", headers=a, json={"name": "inject_model"}).json()
    mcp = mk("/api/mcp/servers", {"name": "inject-mcp", "transport": "http", "url": "https://example.com/mcp"})
    chat = mk("/api/vyx/editor/chats", {"title": "inject chat"})
    probes = [
        ("notebook", [("GET", f"/api/workspace/nodes/{nb['id']}", None), ("PUT", f"/api/workspace/nodes/{nb['id']}/content", {"content": {"cells": []}}),
                      ("POST", f"/api/workspace/notebooks/{nb['id']}/run", {"code": "1"}), ("DELETE", f"/api/workspace/nodes/{nb['id']}", None)]),
        ("query", [("GET", f"/api/queries/{query['id']}", None), ("PATCH", f"/api/queries/{query['id']}", {"name": "hijack"}), ("DELETE", f"/api/queries/{query['id']}", None)]),
        ("dashboard", [("GET", f"/api/dashboards/{dash['id']}", None), ("PATCH", f"/api/dashboards/{dash['id']}", {"name": "hijack"}), ("DELETE", f"/api/dashboards/{dash['id']}", None)]),
        ("secret", [("GET", f"/api/secrets/{secret['id']}", None), ("POST", f"/api/secrets/{secret['id']}/reveal", {"note": "check"}),
                    ("PATCH", f"/api/secrets/{secret['id']}", {"value": "hijack-value-1"}), ("DELETE", f"/api/secrets/{secret['id']}", None)]),
        ("model", [("GET", "/api/models/inject_model", None), ("PATCH", "/api/models/inject_model", {"description": "hijack"}), ("DELETE", "/api/models/inject_model", None)]),
        ("mcp", [("GET", f"/api/mcp/servers/{mcp['id']}", None), ("PATCH", f"/api/mcp/servers/{mcp['id']}", {"description": "hijack"}), ("DELETE", f"/api/mcp/servers/{mcp['id']}", None)]),
        ("vyx chat", [("GET", f"/api/vyx/editor/chats/{chat['id']}", None), ("PUT", f"/api/vyx/editor/chats/{chat['id']}", {"messages": []}), ("DELETE", f"/api/vyx/editor/chats/{chat['id']}", None)]),
    ]
    for kind, calls in probes:
        bad = []
        for who, h in others.items():
            for method, path, body in calls:
                for _ in range(2):
                    r = client.request(method, path, headers=h, **({"json": body} if body is not None else {}))
                    if not denied(r):
                        bad.append(f"{who} {method} {path.rsplit('/', 1)[-1]} -> {r.status_code}")
        check(f"isolation: {kind} of one Editor is closed to another Editor, an Analyst and a Viewer (read, change, delete, twice)", not bad, "; ".join(bad[:3]))
    still = [client.get(p, headers=a).status_code for p in (f"/api/workspace/nodes/{nb['id']}", f"/api/queries/{query['id']}", f"/api/dashboards/{dash['id']}", f"/api/secrets/{secret['id']}",
                                                            "/api/models/inject_model", f"/api/mcp/servers/{mcp['id']}", f"/api/vyx/editor/chats/{chat['id']}")]
    check("isolation: the owner's objects are all still there after the attempts", still == [200] * 7, str(still))
    names = (client.get(f"/api/queries/{query['id']}", headers=a).json().get("name"), client.get(f"/api/dashboards/{dash['id']}", headers=a).json().get("name"))
    check("isolation: nothing was renamed", names == ("inject query", "inject dashboard"), str(names))


def sorting(client: TestClient, h: dict[str, str]) -> None:
    hostile = ["name;select pg_sleep(5)", "name desc, (select 1)", "'", "\\", "x' OR '1'='1", "name\x00", "A" * 5000, "__proto__", "id) UNION SELECT 1--"]
    routes = [("/api/queries", "sort"), ("/api/queries", "direction"), ("/api/dashboards", "sort"), ("/api/dashboards", "order"), ("/api/workspace/nodes", "sort"), ("/api/workspace/nodes", "order"),
              ("/api/discover/search", "sort"), ("/api/jobs", "sort"), ("/api/experiments/1/runs", "order_by"), ("/api/diagnostics/issues", "sort"), ("/api/diagnostics/users", "sort")]
    bad = []
    for path, param in routes:
        for value in hostile:
            r = client.get(path, headers=h, params={param: value})
            if r.status_code >= 500 or "Traceback" in r.text or "sqlite" in r.text.lower():
                bad.append(f"{path}?{param}={value[:15]!r} -> {r.status_code}")
    check("sort: a hostile sort, order or order_by value is never a 5xx and never shows a SQL error", not bad, "; ".join(bad[:4]))


def main() -> int:
    limits.save({"enabled": False})
    client = TestClient(app, raise_server_exceptions=False)
    owner = settings_store.owner()
    settings_store.update_token_policy({"allow_admin_scopes": True})
    owner_h = token(owner, all_permissions=True, allow_admin=True)
    _, editor = person("editor@example.com", "Editor")
    _, editor2 = person("editor2@example.com", "Editor")
    _, analyst = person("analyst@example.com", "Analyst")
    _, viewer = person("viewer@example.com", "Viewer")
    literals()
    parameters()
    chdb_catalog(client, owner_h)
    outbound(client, editor, owner_h)
    isolation(client, editor, {"editor2": editor2, "analyst": analyst, "viewer": viewer})
    sorting(client, editor)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
