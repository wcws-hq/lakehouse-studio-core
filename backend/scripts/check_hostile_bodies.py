#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for hostile input at the API boundary. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_hostile_bodies.py

Runs the real app in-process as the workspace owner (reusing the harness of check_routes_authz.py: throwaway LAKEHOUSE_HOME, sign-in on) and sends every POST, PUT and
PATCH operation that takes a JSON body, once per string, number and flag in its body, with a hostile value in that one place: an unpaired surrogate, a NUL, a bidi
override, 5000 characters, SQL-looking and path-looking text, a script tag, integers beyond 64 bits, negatives and "NaN". No request may answer 5xx, hang or leak a
traceback: a refusal is a 4xx with a readable message. Operations that start servers, call models or need a real external service are not sent (SKIP below, with the reason).
"""
import collections
import copy
import json
import os
import re
import signal
import sys
from typing import Any

# Every managed service port is its base plus this offset (app/paths.py): the hostile writes below must never reach the MLflow, Feast or gateway of a workspace that is
# running on this machine on the default ports.
os.environ["LAKEHOUSE_PORT_OFFSET"] = "7300"

import check_routes_authz as harness  # noqa: E402  (sets up the throwaway workspace and imports the app)
from fastapi.testclient import TestClient  # noqa: E402

from app.auth import data_access, passwords, store  # noqa: E402
from app.env import control_api  # noqa: E402
from app.main import app  # noqa: E402
from app.ops import limits  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

# Paths not sent: they start processes or servers, call model providers or cloud APIs, change sign-in, or need services the throwaway workspace does not run (MLflow, Postgres).
SKIP = re.compile(r"/(lakebase|environments|environment|instances|clouds|remote|serving|apps|kernel|train|deploy|ask|chat|playground|gateway/test|export|install|restore|dbt|mcp|webhooks"
                  r"|access-requests|sso|saml|oidc|passkey|login|logout|setup|invites|notifications/stream|sharing/delta|events|stream|git/repos|backups|shutdown|reset|models)")
SKIP_RUN = re.compile(r"/(run|runs/\{[^}]+\}/(retry|cancel)|evaluate|execute-file|start|stop|restart|test|refresh|warm|build|index|ingest)$")
HOSTILE_STRINGS = ["\ud800", "\u0000", "a\u202eb", "x" * 5000, "'; DROP TABLE users;--", "../../../etc/passwd", "<script>alert(1)</script>"]
HOSTILE_NUMBERS = [-1, 0, 2**63, 10**30, "NaN"]
PER_OPERATION = 40


class Timeout(Exception):
    pass


def _alarm(*_: Any) -> None:
    raise Timeout()


def sample(schema: dict[str, Any], doc: dict[str, Any], depth: int = 0) -> Any:
    """A body that names every property once (not only the required ones), so each field can be replaced in turn."""
    while "$ref" in schema:
        node: Any = doc
        for part in schema["$ref"].split("/")[1:]:
            node = node[part]
        schema = node
    for key in ("anyOf", "oneOf", "allOf"):
        if key in schema:
            options = [o for o in schema[key] if o.get("type") != "null"]
            return sample(options[0], doc, depth) if options else None
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        return {n: sample(v, doc, depth + 1) for n, v in schema.get("properties", {}).items()} if depth < 3 else {}
    if kind == "array":
        return [sample(schema.get("items", {}), doc, depth + 1)] if depth < 3 else []
    return {"string": "x", "integer": 1, "number": 1.0, "boolean": False}.get(kind, "x")


def leaves(obj: Any, prefix: tuple = ()):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from leaves(v, prefix + (k,))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from leaves(v, prefix + (i,))
    else:
        yield prefix, obj


def replaced(obj: Any, path: tuple, value: Any) -> Any:
    out = copy.deepcopy(obj)
    cur = out
    for k in path[:-1]:
        cur = cur[k]
    cur[path[-1]] = value
    return out


def main() -> int:
    limits.save({"enabled": False})
    data_access.set_mode("open")
    owner_p = settings_store.owner()
    store.set_hash(owner_p["id"], passwords.hash_password(harness.PASSWORD))
    owner = TestClient(app, raise_server_exceptions=False)
    assert owner.post("/api/auth/login", headers=harness.ORIGIN, json={"username": owner_p["username"], "password": harness.PASSWORD}).status_code == 200
    console = TestClient(control_api.api, raise_server_exceptions=False)
    console.cookies.update(owner.cookies)
    signal.signal(signal.SIGALRM, _alarm)

    sent, bad = 0, collections.defaultdict(list)
    operations = 0
    for application, client in ((app, owner), (control_api.api, console)):
        doc = application.openapi()
        for op in harness.operations(application):
            if op["method"] not in ("POST", "PUT", "PATCH") or not op["json"] or SKIP.search(op["path"]) or SKIP_RUN.search(op["path"]):
                continue
            operations += 1
            base = sample(doc["paths"][op["path"]][op["method"].lower()]["requestBody"]["content"]["application/json"].get("schema", {}), doc)
            bodies: list[Any] = [{}, []]
            if isinstance(base, dict):
                for path, value in leaves(base):
                    if isinstance(value, bool):
                        bodies.append(replaced(base, path, "yes"))
                    elif isinstance(value, (int, float)):
                        bodies += [replaced(base, path, h) for h in HOSTILE_NUMBERS]
                    elif isinstance(value, str):
                        bodies += [replaced(base, path, h) for h in HOSTILE_STRINGS]
            for body in bodies[:PER_OPERATION]:
                sent += 1
                signal.alarm(25)
                try:
                    r = client.request(op["method"], op["url"], headers={**harness.ORIGIN, "content-type": "application/json"}, content=json.dumps(body), follow_redirects=False)
                    status, text = r.status_code, r.text[:200]
                except Timeout:
                    status, text = -1, "no answer within 25 seconds"
                finally:
                    signal.alarm(0)
                if status >= 500 or status < 0 or "Traceback" in text:
                    bad[(op["method"], op["path"])].append((status, json.dumps(body)[:120], text))
    harness.check(f"hostile bodies: {sent} requests over {operations} operations, none answered 5xx, hung or leaked a traceback", not bad,
                  "; ".join(f"{m} {p} -> {v[0][0]} {v[0][1]} {v[0][2]}" for (m, p), v in list(bad.items())[:5]))
    return 1 if harness.failures else 0


if __name__ == "__main__":
    sys.exit(main())
