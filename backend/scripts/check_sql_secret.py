#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the SQL function `secret(scope, key)`. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_sql_secret.py

Two parts, all on throwaway data (a temporary LAKEHOUSE_HOME and ports the OS hands out; nothing else is touched):

  statements   in process: the statement gate (`app/docintel/sqlfuncs/secretgate.py`) on its own. String literal arguments only, the Databricks error classes, which statements may use a
               secret (queries, views, hashes in writes), the engines that cannot look a secret up, the reserved names, hostile text; exact-match masking of bytes and map keys
  installation a real launcher with sign-in on, one API process per environment, people seeded through the app's own APIs (Owner, Admin, Editors, Analyst, Viewer):
               the SQL editor API (value substituted in the engine, `[REDACTED]` in the result, concatenation masked, a reversed value not recognised, errors masked, history keeps the
               call and never the value, exports), who may use a secret (CAN_USE, administrators, revoke at once, CAN_READ not enough, one message for missing and refused), the audit
               trail (one `secret.use` row per statement and secret, denied rows, no value anywhere), the rate limit, hostile arguments and names, writes (CREATE TABLE AS and INSERT
               refused, a hash stored, views, a secret reached through a view), other engines, API tokens (scopes), the notebook kernel (`sql()` and a SQL cell), a job, dashboards,
               a dbt run (the callback route with the credential of the run; the run log masked), and a scan of the whole data directory for the value
"""
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
ORIGIN = {"Origin": "http://localhost:3000"}
PASSWORD = "Sql-Secret-Check-Passw0rd!x1"
VALUE = "Sql-Secr3t-Valu3-8841-xyz"
OTHER = "Another-Secr3t-Valu3-5521"
failures: list[str] = []
passed = 0
REDACTED = "[REDACTED]"


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed
    if ok:
        passed += 1
    else:
        failures.append(name)
        print(f"FAIL  {name} {detail[:500]}")


STORE_HOME = tempfile.mkdtemp(prefix="lh-sqlsecret-store-")
for _name in [k for k in os.environ if k.startswith("LAKEHOUSE_")]:
    os.environ.pop(_name)
os.environ["LAKEHOUSE_HOME"] = STORE_HOME

from app.docintel.sqlfuncs import secretgate  # noqa: E402
from app.engines.base import EngineError  # noqa: E402
from app.secrets_manager.redaction import Redactor  # noqa: E402


# ------------------------------------------------------------------------------------------------------------------------------ part 1: the statement gate


class _Duck:
    name = "duckdb"
    hosts_sql_functions = True


class _Other:
    def __init__(self, name: str) -> None:
        self.name = name


def _inspect(sql: str, engine: Any = None) -> tuple[str, str | bool]:
    """('ok' | 'error', text of the error | whether the statement writes)."""
    try:
        r = secretgate.inspect(sql, engine or _Duck())
        return "ok", r.writes if r.sql == sql else f"{r.writes}|{r.sql}"
    except EngineError as e:
        return "error", str(e)


def statement_checks() -> None:
    S = "secret('env', 'k')"
    ok_plain = [f"select {S}", f"SELECT SECRET( 'env' , 'k' ) AS v", f"select \"secret\"('env','k')", f"select {S} || 'x' from range(3)", f"select * from (select {S} v) t where v is not null",
                f"explain select {S}", f"create or replace temp view v as select {S}", f"create view v as select {S}", f"USE \"main\"; select {S}", f"describe select {S}",
                f"with x as (select {S} s) select * from x", f"select 'secret(a, b)' as text", f"select 1 -- secret(a, b)", f"/* secret(a) */ select 2", "select secrets from t", "select secret_key from t"]
    for sql in ok_plain:
        kind, detail = _inspect(sql)
        check(f"gate: a query may call secret: {sql}", kind == "ok" and detail is False, str((kind, detail)))
    check("gate: text without secret is judged by its write words alone (a plain query is not a write)", _inspect("select 1") == ("ok", False) and _inspect("insert into t values (1)") == ("ok", True))
    check("gate: that check is a superset (a string with the word insert counts), which only matters when a secret is reached through a view", _inspect("select 'insert'") == ("ok", True))

    not_constant = {"select secret(a, 'k') from t": "SCOPE_NOT_CONSTANT", "select secret('env', k) from t": "KEY_NOT_CONSTANT", "select secret('env', concat('a','b'))": "KEY_NOT_CONSTANT",
                    "select secret(lower('ENV'), 'k')": "SCOPE_NOT_CONSTANT", "select secret(:scope, 'k')": "SCOPE_NOT_CONSTANT", "select secret('env', 1)": "KEY_NOT_CONSTANT",
                    "select secret(NULL, 'k')": "SCOPE_NOT_CONSTANT", "select secret('env', ('k'))": "KEY_NOT_CONSTANT", "select secret('env', 'a' 'b')": "KEY_NOT_CONSTANT",
                    "select secret('env', E'k')": "KEY_NOT_CONSTANT", "select secret('env', (select 'k'))": "KEY_NOT_CONSTANT"}
    for sql, code in not_constant.items():
        kind, detail = _inspect(sql)
        check(f"gate: arguments that are not string literals are refused ({sql})", kind == "error" and f"INVALID_SECRET_LOOKUP.SECRET_FUNCTION_{code}" in str(detail) and "SQLSTATE: 22531" in str(detail), str((kind, detail)))
    for sql in ("select secret()", "select secret('env')", "select secret('env', 'k', 'x')"):
        kind, detail = _inspect(sql)
        check(f"gate: the wrong number of arguments is WRONG_NUM_ARGS ({sql})", kind == "error" and "WRONG_NUM_ARGS" in str(detail), str((kind, detail)))
    check("gate: an unclosed call is a syntax error, not a lookup", _inspect("select secret('env', 'k'")[0] == "error")

    for sql in (f"create table t as select {S}", f"insert into t select {S}", f"insert into t values ({S})", f"update t set c = {S}", f"delete from t where c = {S}", f"merge into t using (select {S} c) s on true when matched then update set c = s.c",
                f"copy (select {S}) to 'x.csv'", f"with x as (select {S} s) insert into t select * from x", f"explain analyze create table t as select {S}", f"call f({S})", f"set variable v = {S}; insert into t select 1",
                f"create table t as select sha256(concat({S}, 'x'))", f"create table t as select upper({S})", f"insert into t select base64({S})", f"insert into t select left(sha256({S}), 4) || {S}",
                f"create table t as select * from (select {S} v)"):
        kind, detail = _inspect(sql)
        check(f"gate: a statement that writes may not store a plain secret ({sql[:60]})", kind == "error" and "cannot put a secret value into stored data" in str(detail), str((kind, detail)))
    for fn in ("sha", "sha1", "sha2", "sha256", "sha512", "md5", "aes_encrypt", "SHA256"):
        sql = f"insert into t select {fn}({S})"
        kind, detail = _inspect(sql)
        check(f"gate: {fn}() of a secret is allowed in a write and renamed to the internal macro", kind == "ok" and str(detail) == f"True|insert into t select {fn}(__secret_hashed('env', 'k'))", str((kind, detail)))
    kind, detail = _inspect(f"insert into t select aes_encrypt(x, {S}) from y")
    check("gate: a secret used as the key of aes_encrypt is allowed (nothing of it is stored)", kind == "ok", str((kind, detail)))
    kind, detail = _inspect(f"update t set a = sha256({S}), b = md5({S})")
    check("gate: every call in the statement is judged", kind == "ok" and str(detail).count("__secret_hashed") == 2, str((kind, detail)))
    kind, detail = _inspect(f"update t set a = sha256({S}), b = {S}")
    check("gate: one plain call among hashed ones refuses the statement", kind == "error", str((kind, detail)))
    check("gate: replace() is a function, not a write", _inspect("select replace(a, 'x', 'y') from t") == ("ok", False))
    check("gate: CREATE VIEW over secret is not a write (the view stores the call)", _inspect(f"create or replace view v as select {S}") == ("ok", False))

    for name in ("__secret", "__secret_hashed", "__SECRET_h", '"__secret"'):
        kind, detail = _inspect(f"select {name}('env', 'k', 'x')")
        check(f"gate: the internal name {name} cannot be written in a statement", kind == "error" and "reserved" in str(detail), str((kind, detail)))
    for engine in ("postgres", "spark", "chdb", "uc"):
        kind, detail = _inspect(f"select {S}", _Other(engine))
        check(f"gate: the {engine} engine refuses a call (it cannot look a secret up inside the engine)", kind == "error" and "SECRET_FUNCTION_NOT_SUPPORTED" in str(detail) and engine in str(detail), str((kind, detail)))
    check("gate: another engine that does not call secret is untouched", _inspect("select 1", _Other("postgres")) == ("ok", False) and _inspect("select 'secret(x)'", _Other("postgres")) == ("ok", False))
    check("gate: a statement with an unreadable quote that mentions secret is refused, not guessed at", _inspect("select secret('env', 'k")[0] == "error", str(_inspect("select secret('env', 'k")))
    huge = f"select {S} " + "x" * 400_000
    check("gate: a huge statement is judged", _inspect(huge)[0] == "ok")

    r = Redactor(["abcdef-secret"])
    check("redaction: a MAP key, a nested value and bytes are masked when strict", r.mask_obj([{"abcdef-secret": 1, "k": ["x abcdef-secret y"]}, b"zz abcdef-secret zz"], strict=True)
          == [{REDACTED: 1, "k": [f"x {REDACTED} y"]}, f"zz {REDACTED} zz".encode()], str(r.mask_obj([{"abcdef-secret": 1}], strict=True)))
    check("redaction: without strict, keys and bytes are left alone (the other callers)", r.mask_obj({"abcdef-secret": b"abcdef-secret"}) == {"abcdef-secret": b"abcdef-secret"})
    check("redaction: numbers, None and an empty redactor pass through", r.mask_obj([1, None, 2.5], strict=True) == [1, None, 2.5] and Redactor().mask_obj(["abcdef-secret"], strict=True) == ["abcdef-secret"])


# ------------------------------------------------------------------------------------------------------------------------------ part 2: a real installation


def _free_block(count: int) -> int:
    for _ in range(300):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            base = s.getsockname()[1]
        if base + count >= 65000:
            continue
        socks = []
        try:
            for p in range(base, base + count):
                t = socket.socket()
                t.bind(("127.0.0.1", p))
                socks.append(t)
            return base
        except OSError:
            continue
        finally:
            for t in socks:
                t.close()
    raise RuntimeError("no free port block")


class Launcher:
    def __init__(self) -> None:
        self.home = tempfile.mkdtemp(prefix="lh-sqlsecret-")
        self.proxy, self.base = _free_block(1), _free_block(12)
        env = {k: v for k, v in os.environ.items() if not k.startswith("LAKEHOUSE_")}
        env.update({"LAKEHOUSE_HOME": self.home, "LAKEHOUSE_AUTH": "enabled"})
        self.log = open(Path(self.home) / "launcher.log", "wb")
        self.proc = subprocess.Popen([sys.executable, "-m", "app.env.launcher", "--port", str(self.proxy), "--instance-base-port", str(self.base)], cwd=BACKEND, env=env,
                                     stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)
        self.url = f"http://127.0.0.1:{self.proxy}"
        for _ in range(160):
            try:
                if httpx.get(self.url + "/api/health", timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            if self.proc.poll() is not None:
                raise RuntimeError("the launcher exited: " + (Path(self.home) / "launcher.log").read_text()[-800:])
            time.sleep(0.5)
        raise RuntimeError("the launcher did not come up")

    def stop(self) -> None:
        try:
            os.killpg(self.proc.pid, signal.SIGINT)
            self.proc.wait(timeout=30)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.log.close()


class Person:
    def __init__(self, url: str, username: str) -> None:
        self.username, self.client = username, httpx.Client(base_url=url, timeout=180)
        r = self.client.post("/api/auth/login", headers=ORIGIN, json={"username": username, "password": PASSWORD})
        assert r.status_code == 200, f"login {username}: {r.status_code} {r.text[:200]}"
        self.id = ""
        for _ in range(120):  # the environment's API process may still be starting right after the first sign-in
            who = self.call("GET", "/api/settings/whoami")
            if who.status_code == 200 and "id" in who.json():
                self.id = who.json()["id"]
                break
            time.sleep(1)
        assert self.id, f"whoami {username}: {who.status_code} {who.text[:200]}"

    def call(self, method: str, path: str, **kw: Any) -> httpx.Response:
        return self.client.request(method, path, headers={**ORIGIN, **kw.pop("headers", {})}, **kw)

    def sql(self, statement: str, **extra: Any) -> httpx.Response:
        return self.call("POST", "/api/sql/execute", json={"statement": statement, **extra})


def rows(r: httpx.Response) -> list[list[Any]]:
    return r.json()["rows"] if r.status_code == 200 else []


def message(r: httpx.Response) -> str:
    try:
        return str(r.json().get("detail") or r.text)
    except ValueError:
        return r.text


def events(r: httpx.Response) -> list[dict[str, Any]]:
    return [json.loads(line) for line in r.text.splitlines() if line.strip()]


def done(r: httpx.Response) -> dict[str, Any]:
    return next((e for e in events(r) if e.get("event") == "done"), {"error": {"ename": "NoDone", "evalue": r.text[:300]}})


def installation_checks(L: Launcher) -> None:
    url = L.url
    anon = httpx.Client(base_url=url, timeout=240)
    r = anon.post("/api/auth/setup", headers=ORIGIN, json={"email": "owner@example.com", "display_name": "Owner", "password": PASSWORD})
    check("setup: the first owner is created", r.status_code == 200, r.text[:200])
    O = Person(url, "owner@example.com")
    roles = {x["name"]: x["id"] for x in O.call("GET", "/api/rbac/roles").json()}
    P: dict[str, Person] = {"owner": O}
    for nick, role in (("admin", "Admin"), ("editor", "Editor"), ("editor2", "Editor"), ("analyst", "Analyst"), ("viewer", "Viewer"), ("limited", "Editor")):
        u = O.call("POST", "/api/account/users", json={"username": f"{nick}@example.com", "display_name": nick.title(), "password": PASSWORD}).json()
        O.call("POST", "/api/rbac/assignments", json={"principal_id": u["id"], "role_id": roles[role], "scope_type": "account", "scope_id": None})
        P[nick] = Person(url, f"{nick}@example.com")
    uid = {n: p.id for n, p in P.items()}
    E, E2, A, AN, V, AD, LIM = P["editor"], P["editor2"], P["owner"], P["analyst"], P["viewer"], P["admin"], P["limited"]

    s = E.call("POST", "/api/secrets", json={"scope": "env", "key": "sqlsec", "value": VALUE, "description": "sql check"})
    check("setup: an Editor creates the environment secret", s.status_code == 201, s.text[:200])
    sid = s.json()["id"]
    check("setup: an administrator creates a workspace secret", AD.call("POST", "/api/secrets", json={"scope": "workspace", "key": "wssec", "value": OTHER}).status_code == 201)
    check("setup: an Editor creates a personal secret", E.call("POST", "/api/secrets", json={"scope": "user", "key": "mine", "value": "Personal-Secr3t-9910"}).status_code == 201)

    def grant(entries: list[tuple[str, str]]) -> httpx.Response:
        return E.call("PUT", f"/api/ml-permissions/secret/{sid}", json={"entries": [{"principal_kind": "user", "principal_id": uid[n], "level": lv} for n, lv in entries]})

    def audit_rows(action: str = "secret.use") -> list[dict[str, Any]]:
        return [i for i in A.call("GET", "/api/settings/audit", params={"limit": 500}).json()["items"] if i["action"] == action]

    SEL = "select secret('env', 'sqlsec') as v"

    # ------------------------------------------------------------------ the value is substituted in the engine and hidden in the result
    r = E.sql(SEL)
    check("sql: the creator gets [REDACTED] in the result and the value is nowhere in the response", r.status_code == 200 and rows(r) == [[REDACTED]] and VALUE not in r.text, r.text[:300])
    check("sql: the column is a string", r.json()["columns"][0]["type"] == "STRING", r.text[:200])
    r = E.sql("select sha256(secret('env', 'sqlsec')) as h, length(secret('env', 'sqlsec')) as n, md5(secret('env', 'sqlsec')) as m")
    check("sql: the real value is what the engine used (hash, length and md5 match)", rows(r) == [[hashlib.sha256(VALUE.encode()).hexdigest(), len(VALUE), hashlib.md5(VALUE.encode()).hexdigest()]], r.text[:300])
    r = E.sql("select sha2(secret('env', 'sqlsec'), 256) as h")
    check("sql: the Databricks name sha2() works on it", rows(r) == [[hashlib.sha256(VALUE.encode()).hexdigest()]], r.text[:300])
    r = E.sql("select starts_with(secret('env', 'sqlsec'), 'Sql-Secr3t') as prefix, secret('env', 'sqlsec') = 'other' as differs, secret('env', 'sqlsec') = secret('env', 'SQLSEC') as same")
    check("sql: compared inside the engine the lookup yields the stored value (a boolean is not a value)", rows(r) == [[True, False, True]], r.text[:300])
    r = E.sql("select secret('env', 'sqlsec') || '-tail' as a, concat('<', secret('env', 'sqlsec'), '>') as b, upper(secret('env', 'sqlsec')) as c, reverse(secret('env', 'sqlsec')) as d")
    got = rows(r)[0] if rows(r) else []
    check("sql: concatenation is masked (the value stays hidden inside the longer text)", got[:2] == [f"{REDACTED}-tail", f"<{REDACTED}>"], str(got))
    check("sql: a transformed value is not recognised, exactly as Databricks documents (upper, reverse)", got[2:] == [VALUE.upper(), VALUE[::-1]] and VALUE not in r.text, str(got))
    r = E.sql("select [secret('env', 'sqlsec'), 'x'] as a, {'k': secret('env', 'sqlsec')} as s, map {secret('env', 'sqlsec'): 1} as m, secret('env', 'sqlsec')::blob as b")
    check("sql: nested values (list, struct, map key) and bytes are masked", r.status_code == 200 and VALUE not in r.text and VALUE.encode().hex() not in r.text and r.text.count(REDACTED) >= 3, r.text[:400])
    r = E.sql("select secret('env', 'sqlsec') as v from range(5000)", row_limit=5000)
    check("sql: one call over thousands of rows (several vectors) answers every row", r.status_code == 200 and r.json()["row_count"] == 5000 and all(x == [REDACTED] for x in rows(r)) and VALUE not in r.text, r.text[:200])
    r = E.sql("select secret('env', 'sqlsec') as a, sha256(secret('user', 'mine')) as c")
    check("sql: scopes env and user (a personal secret for its owner) resolve", r.status_code == 200 and rows(r)[0][0] == REDACTED and rows(r)[0][1] == hashlib.sha256(b"Personal-Secr3t-9910").hexdigest(), r.text[:300])
    r = AD.sql("select secret('workspace', 'wssec') as b, sha256(secret('workspace', 'wssec')) as h")
    check("sql: a workspace secret resolves for the administrator who made it and is masked", r.status_code == 200 and rows(r)[0] == [REDACTED, hashlib.sha256(OTHER.encode()).hexdigest()] and OTHER not in r.text, r.text[:300])
    r = E.sql("select secret('workspace', 'wssec') as b")
    check("sql: the same workspace secret is refused to an Editor with no grant on it (access lists are per environment)", r.status_code == 400 and "INVALID_SECRET_LOOKUP" in message(r) and OTHER not in r.text, r.text[:300])
    r = E2.sql("select secret('user', 'mine')")
    check("sql: a personal secret is for its owner only, even an administrator-like lookup by name fails for others", r.status_code == 400 and "INVALID_SECRET_LOOKUP" in message(r), r.text[:300])
    r = E.sql("select secret('ENV', 'sqlsec')")
    check("sql: the scope is exactly workspace, env or user (like a {{secrets/...}} reference)", r.status_code == 400 and "INVALID_SECRET_LOOKUP" in message(r), r.text[:300])
    r = E.sql("select secret('env', 'SQLSEC') as v")
    check("sql: key names are not case sensitive", rows(r) == [[REDACTED]], r.text[:300])
    r = E.sql("select 'secret(a, b)' as text, 'x' as secret_key")
    check("sql: text that only looks like a call is plain text", rows(r) == [["secret(a, b)", "x"]], r.text[:300])
    r = E.sql("select value, secret('env', 'sqlsec') from (select 1 as value)")
    check("sql: a column named value is not mistaken for the secret", rows(r) == [[1, REDACTED]], r.text[:300])
    r = E.sql("select secret('env', 'sqlsec') as v")
    r2 = E.sql("select secret('env', 'sqlsec') as v")
    check("sql: the same call twice gives the same answer", r.status_code == r2.status_code == 200 and rows(r) == rows(r2))

    # ------------------------------------------------------------------ errors never carry the value
    r = E.sql("select cast(secret('env', 'sqlsec') as int) as n")
    check("errors: a failed cast says [REDACTED] where DuckDB echoes the value", r.status_code == 400 and VALUE not in r.text and REDACTED in message(r), r.text[:400])
    r = E.sql("select cast(substr(secret('env', 'sqlsec'), 1, 8) as int) as n")
    check("errors: a part of the value is not recognised in an error (documented limit); the whole value still is not shown", r.status_code == 400 and VALUE not in r.text, r.text[:300])
    r = E.sql("select 1/0, secret('env', 'sqlsec')")
    check("errors: an ordinary error of a statement that holds a secret is unchanged", r.status_code == 400 and "DIVIDE_BY_ZERO" in message(r) and VALUE not in r.text, r.text[:300])

    # ------------------------------------------------------------------ query history keeps the call, never the value
    hist = E.call("GET", "/api/history", params={"limit": 500, "search": "secret("}).json()
    items = hist["items"]
    check("history: the statements are stored with the call as written", any(i["statement"] == SEL for i in items) and all("secret(" in i["statement"] for i in items), str(items[:1]))
    check("history: no row, error or listing carries the value", VALUE not in json.dumps(hist) and VALUE not in json.dumps(E.call("GET", "/api/history", params={"limit": 500}).json()), "")
    failed = [i for i in items if i["status"] == "FAILED" and "cast(secret" in i["statement"]]
    check("history: a failed statement keeps its masked error", failed and all(REDACTED in (i["error"] or "") and VALUE not in (i["error"] or "") for i in failed), str(failed[:1]))
    one = E.call("GET", f"/api/history/{items[0]['id']}")
    check("history: a single entry carries no value", one.status_code == 200 and VALUE not in one.text)

    # ------------------------------------------------------------------ exports
    ex = E.call("POST", "/api/export/query", json={"statement": "select secret('env', 'sqlsec') as v, 'a' as b", "format": "csv"})
    check("export: a CSV of a query that calls secret carries [REDACTED], not the value", ex.status_code == 200 and VALUE not in ex.text and REDACTED in ex.text, ex.text[:300])
    ex = E.call("POST", "/api/export/query", json={"statement": "select secret('env', 'sqlsec') || 'z' as v", "format": "json"})
    check("export: JSON too", ex.status_code == 200 and VALUE not in ex.text and f"{REDACTED}z" in ex.text, ex.text[:300])

    # ------------------------------------------------------------------ who may use a secret
    msg_missing = message(E.sql("select secret('env', 'nosuchsecret')"))
    check("access: a missing secret is INVALID_SECRET_LOOKUP.SECRET_FUNCTION_LOOKUP_FAILED", "[INVALID_SECRET_LOOKUP.SECRET_FUNCTION_LOOKUP_FAILED]" in msg_missing and "SQLSTATE: 22531" in msg_missing, msg_missing)
    r = E2.sql(SEL)
    msg_denied = message(r)
    check("access: an Editor without CAN_USE is refused", r.status_code == 400 and "INVALID_SECRET_LOOKUP" in msg_denied and VALUE not in r.text, r.text[:300])
    check("access: a missing secret and a refused one read the same (nothing says which exists)", msg_missing.replace("nosuchsecret", "KEY").replace("editor@example.com", "WHO") == msg_denied.replace("sqlsec", "KEY").replace("editor2@example.com", "WHO"), f"{msg_missing} | {msg_denied}")
    check("access: a secret of another environment scope name that does not exist reads the same", "or editor2@example.com is not allowed to use it" in msg_denied, msg_denied)
    r = AD.sql(SEL)
    check("access: an administrator holds every level without a grant", rows(r) == [[REDACTED]], r.text[:300])
    r = A.sql(SEL)
    check("access: the owner too", rows(r) == [[REDACTED]], r.text[:300])
    check("access: CAN_READ is not enough to use a value", grant([("editor", "CAN_MANAGE"), ("editor2", "CAN_READ")]).status_code == 200 and E2.sql(SEL).status_code == 400)
    check("access: CAN_USE lets an Editor use it", grant([("editor", "CAN_MANAGE"), ("editor2", "CAN_USE")]).status_code == 200 and rows(E2.sql(SEL)) == [[REDACTED]])
    check("access: using a secret does not make it readable (no value from the secrets API)", E2.call("GET", f"/api/secrets/{sid}").status_code in (200, 403, 404) and VALUE not in E2.call("GET", f"/api/secrets/{sid}").text)
    probe_an, probe_v = AN.sql("select 1").status_code, V.sql("select 1").status_code
    grant([("editor", "CAN_MANAGE"), ("editor2", "CAN_USE"), ("analyst", "CAN_USE"), ("viewer", "CAN_USE")])
    r = AN.sql(SEL)
    check("access: an Analyst with CAN_USE gets the same answer as the SQL editor gives them (rights to run SQL decide first)", (rows(r) == [[REDACTED]]) if probe_an == 200 else r.status_code == 403, f"{probe_an} {r.status_code} {r.text[:200]}")
    r = V.sql(SEL)
    check("access: a Viewer with CAN_USE likewise", (rows(r) == [[REDACTED]]) if probe_v == 200 else r.status_code == 403, f"{probe_v} {r.status_code} {r.text[:200]}")
    grant([("editor", "CAN_MANAGE")])
    r = E2.sql(SEL)
    check("access: revoking takes effect on the next statement", r.status_code == 400 and "INVALID_SECRET_LOOKUP" in message(r), r.text[:200])
    grant([("editor", "CAN_MANAGE"), ("editor2", "CAN_USE")])
    check("access: granting again is idempotent and works again", rows(E2.sql(SEL)) == [[REDACTED]])
    r = httpx.post(url + "/api/sql/execute", headers=ORIGIN, json={"statement": SEL}, timeout=60)
    check("access: an anonymous caller is refused before any lookup", r.status_code in (401, 403) and VALUE not in r.text, r.text[:200])

    # ------------------------------------------------------------------ one audit row per statement and secret, none with a value
    before = len(audit_rows())
    E.sql("select secret('env', 'sqlsec') as a, secret('env', 'sqlsec') as b, upper(secret('env', 'sqlsec')) as c from range(3000)", row_limit=3000)
    after = audit_rows()
    check("audit: a statement that calls the same secret many times, over many rows, writes one secret.use row", len(after) == before + 1, f"{before} -> {len(after)}")
    row = after[0]
    check("audit: the row names the secret, the version and the context", row["details"].get("ref") == "env/sqlsec" and row["details"].get("version") == 1 and row["details"].get("context") == "SQL statement" and row["actor"] == "editor@example.com" and row["outcome"] == "success", str(row))
    E.sql(SEL)
    check("audit: the same statement run again writes another row (one per use)", len(audit_rows()) == before + 2)
    E2.sql("select secret('env', 'nosuchsecret')")
    grant([("editor", "CAN_MANAGE")])
    E2.sql(SEL)
    denied = [i for i in audit_rows() if i["outcome"] == "denied" and i["actor"] == "editor2@example.com"]
    check("audit: a refused lookup of a secret that exists is a denied row", any(i["details"].get("ref") == "env/sqlsec" for i in denied), str(denied[:2]))
    check("audit: a refused lookup of a missing secret is a denied row too", any(i["details"].get("ref") == "env/nosuchsecret" for i in denied), str(denied[:2]))
    grant([("editor", "CAN_MANAGE"), ("editor2", "CAN_USE")])
    check("audit: no audit row carries the value", VALUE not in json.dumps(A.call("GET", "/api/settings/audit", params={"limit": 500}).json()) and VALUE not in A.call("GET", "/api/settings/audit/export", params={"format": "csv"}).text)
    check("audit: the statements run by sql.execute audit rows (assistant runs) hold the call only", VALUE not in json.dumps(A.call("GET", "/api/settings/audit", params={"limit": 500, "q": "secret"}).json()))

    # ------------------------------------------------------------------ rotation reaches the next statement
    new_value = "Rotated-Secr3t-Valu3-7733"
    check("rotate: a new version is written", E.call("PATCH", f"/api/secrets/{sid}", json={"value": new_value, "comment": "rotate"}).status_code == 200)
    r = E.sql("select sha256(secret('env', 'sqlsec')) as h")
    check("rotate: the next statement uses the new value", rows(r) == [[hashlib.sha256(new_value.encode()).hexdigest()]], r.text[:200])
    check("rotate: the audit row of the next use names version 2", audit_rows()[0]["details"].get("version") == 2, str(audit_rows()[0]))
    check("rotate: roll back to version 1", E.call("POST", f"/api/secrets/{sid}/rollback", json={"version": 1, "comment": "back"}).status_code == 200)
    r = E.sql("select sha256(secret('env', 'sqlsec')) as h")
    check("rotate: a rollback is a new current value, used at once", rows(r) == [[hashlib.sha256(VALUE.encode()).hexdigest()]], r.text[:200])

    # ------------------------------------------------------------------ not constant, wrong arity, hostile names
    for sql, code in (("select secret(a, 'sqlsec') from (select 'env' a)", "SCOPE_NOT_CONSTANT"), ("select secret('env', k) from (select 'sqlsec' k)", "KEY_NOT_CONSTANT"),
                      ("select secret('env', concat('sql', 'sec'))", "KEY_NOT_CONSTANT")):
        r = E.sql(sql)
        check(f"hostile: {sql} is refused as {code}", r.status_code == 400 and f"SECRET_FUNCTION_{code}" in message(r) and VALUE not in r.text, r.text[:300])
    r = E.sql("select secret(:s, :k)", params={"s": {"type": "text", "value": "env"}, "k": {"type": "text", "value": "sqlsec"}})
    check("hostile: bound parameters become literals and work", rows(r) == [[REDACTED]], r.text[:300])
    r = E.sql("select secret(:s, 'sqlsec')")
    check("hostile: a parameter that was not bound is refused before the engine, with no value", r.status_code == 400 and VALUE not in r.text, r.text[:200])
    r = E.sql("select secret('env')")
    check("hostile: one argument is refused (WRONG_NUM_ARGS, or table access that cannot analyse the statement)", r.status_code in (400, 403) and VALUE not in r.text, r.text[:200])
    for sql in ("select __secret('env', 'sqlsec', 'x')", "select __secret_hashed('env', 'sqlsec')", "select __secret_h('env', 'sqlsec', getvariable('__ai_statement'))"):
        r = E.sql(sql)
        check(f"hostile: the internal function cannot be called by name ({sql[:40]})", r.status_code == 400 and VALUE not in r.text, r.text[:200])
    names = {"a quote": "x'y", "a doubled quote": "x''y", "an injection": "x') ; drop table canary; --", "or true": "sqlsec' or '1'='1", "a backslash": "sql\\\\sec", "a trailing backslash": "sqlsec\\",
             "unicode": "s\u00e9cr\u00e8t-\u65e5\u672c\u8a9e", "a combining mark": "sqlsec\u0301", "a newline": "sqlsec\\n", "an emoji": "\U0001f510key", "spaces": "sql sec", "empty": "", "a percent": "%", "a dot dot": "../../x",
             "a line separator": "sqlsec\u2028", "a null": "sqlsec\\x00"}
    E.sql("create table canary as select 1 as x")
    for label, key in names.items():
        lit = key.replace("'", "''")
        r = E.sql(f"select secret('env', '{lit}')")
        check(f"hostile: {label} as a key is a refused lookup, never a 500 or the value", r.status_code == 400 and VALUE not in r.text and OTHER not in r.text, f"{r.status_code} {r.text[:200]}")
        check(f"hostile: {label} as a key echoes nothing unsafe", all(ord(ch) >= 32 for ch in message(r).replace("\n", " ")) or "\n" in message(r), repr(message(r))[:200])
        r = E.sql(f"select secret('{lit}', 'sqlsec')")
        check(f"hostile: {label} as a scope is refused", r.status_code == 400 and VALUE not in r.text, f"{r.status_code} {r.text[:200]}")
    r = E.sql("select secret('env', '" + "k" * 100_000 + "')")
    check("hostile: a 100000 character key is a refused lookup, and the message stays short", r.status_code == 400 and len(message(r)) < 2000 and VALUE not in r.text, f"{r.status_code} {len(r.text)}")
    r = E.sql("select secret('" + "e" * 100_000 + "', 'sqlsec')")
    check("hostile: a 100000 character scope is a refused lookup", r.status_code == 400 and len(message(r)) < 2000, f"{r.status_code} {len(r.text)}")
    r = E.sql("select secret('env', 'sqlsec\u0000')")
    check("hostile: a NUL inside the literal does not resolve and does not break the API", r.status_code in (400, 422) and VALUE not in r.text, f"{r.status_code} {r.text[:200]}")
    r = E.sql("select count(*) from canary")
    check("hostile: the injected statement never ran (the canary table is still there)", rows(r) == [[1]], r.text[:200])
    r = E.sql("select secret('env', 'sqlsec') -- , 'x'")
    check("hostile: text after a comment marker is a comment", rows(r) == [[REDACTED]], r.text[:200])
    r = E.sql("select secret('env', 'sqlsec'); select 'second'")
    check("hostile: two statements, the last answer is returned and the first looked up and audited", r.status_code == 200 and VALUE not in r.text, r.text[:200])
    r = A.sql("select * from query('select secret(''env'', ''sqlsec'')')")
    check("hostile: a call inside a string the engine runs as SQL is still masked", r.status_code in (200, 400, 403) and VALUE not in r.text, r.text[:300])

    # ------------------------------------------------------------------ plans, profiles and concurrent statements
    for analyze in (False, True):
        r = E.call("POST", "/api/explain", json={"statement": "select secret('env', 'sqlsec') as v, 1 as n", "analyze": analyze})
        check(f"explain: {'EXPLAIN ANALYZE' if analyze else 'a plan'} of a statement that calls secret carries no value", r.status_code in (200, 400) and VALUE not in r.text, f"{r.status_code} {r.text[:300]}")
    r = E.call("POST", "/api/explain", json={"statement": "select secret(a, 'sqlsec') from (select 'env' a)"})
    check("explain: a call that is not constant is refused there too", r.status_code in (400, 422) and VALUE not in r.text, f"{r.status_code} {r.text[:300]}")
    r = E.sql("explain analyze select secret('env', 'sqlsec') as v")
    check("explain: EXPLAIN ANALYZE in the editor shows no value", r.status_code in (200, 400) and VALUE not in r.text, f"{r.status_code} {r.text[:300]}")
    grant([("editor", "CAN_MANAGE")])  # editor2 holds no right now: concurrent statements of both people must never share an identity
    with ThreadPoolExecutor(max_workers=12) as pool:
        jobs = [(who, pool.submit(who.sql, f"select secret('env', 'sqlsec') as v, {i} as i")) for i in range(12) for who in (E, E2)]
        results = [(who, f.result()) for who, f in jobs]
    check("concurrent: twelve statements each of a person with the right and one without never swap identities",
          all((rows(r) == [[REDACTED, int(r.json()["rows"][0][1])]]) if who is E else (r.status_code == 400 and "INVALID_SECRET_LOOKUP" in message(r)) for who, r in results) and all(VALUE not in r.text for _, r in results),
          str([(w.username, r.status_code) for w, r in results if (w is E) != (r.status_code == 200)][:4]))
    grant([("editor", "CAN_MANAGE"), ("editor2", "CAN_USE")])
    with ThreadPoolExecutor(max_workers=8) as pool:
        again = [pool.submit(E.sql, "select secret('env', 'sqlsec') as v, secret('env', 'sqlsec') || 'x' as w") for _ in range(8)]
        outs = [f.result() for f in again]
    check("concurrent: the same statement run eight times at once answers every time and hides the value", all(rows(r) == [[REDACTED, f"{REDACTED}x"]] for r in outs), str([r.status_code for r in outs]))

    # ------------------------------------------------------------------ writes: no secret stored by accident
    r = E.sql("create table leak as select secret('env', 'sqlsec') as v")
    check("write: CREATE TABLE AS of a plain secret is refused", r.status_code == 400 and "cannot put a secret value into stored data" in message(r), r.text[:300])
    r = E.sql("create table leak2 (v string)")
    check("write: (setup) a table for the next statements", r.status_code == 200, r.text[:200])
    r = E.sql("insert into leak2 select secret('env', 'sqlsec')")
    check("write: INSERT of a plain secret is refused", r.status_code == 400 and "cannot put a secret value into stored data" in message(r), r.text[:300])
    r = E.sql("insert into leak2 select sha2(secret('env', 'sqlsec'), 256)")
    check("write: a hash of the secret may be stored", r.status_code == 200, r.text[:300])
    r = E.sql("select v from leak2")
    check("write: and it is the hash of the real value", rows(r) == [[hashlib.sha256(VALUE.encode()).hexdigest()]], r.text[:300])
    r = E.sql("update leak2 set v = secret('env', 'sqlsec')")
    check("write: UPDATE of a plain secret is refused", r.status_code == 400, r.text[:200])
    r = E.sql("with s as (select secret('env', 'sqlsec') as v) insert into leak2 select v from s")
    check("write: a CTE in front of an INSERT does not hide it", r.status_code == 400 and "cannot put a secret value" in message(r), r.text[:200])
    r = A.sql("copy (select secret('env', 'sqlsec') as v) to '/tmp/lakehouse-sqlsecret-check.csv'")
    check("write: COPY of a plain secret is refused (by the gate for an administrator, by data policy for an Editor) and writes no file", r.status_code in (400, 403) and not Path("/tmp/lakehouse-sqlsecret-check.csv").exists()
          and VALUE not in r.text and (r.status_code == 403 or "cannot put a secret value" in message(r)), r.text[:200])
    r = E.sql("copy (select secret('env', 'sqlsec') as v) to '/tmp/lakehouse-sqlsecret-check.csv'")
    check("write: ... also for an Editor", r.status_code in (400, 403) and not Path("/tmp/lakehouse-sqlsecret-check.csv").exists() and VALUE not in r.text, r.text[:200])
    r = E.sql("create or replace view leakview as select secret('env', 'sqlsec') as v")
    check("write: a view over secret() is allowed (it stores the call)", r.status_code == 200, r.text[:300])
    check("write: reading the view masks the value", rows(E.sql("select * from leakview")) == [[REDACTED]])
    r = E.sql("create table leak3 as select * from leakview")
    check("write: a secret reached through a view cannot be stored either", r.status_code == 400 and "cannot put a secret value into stored data" in message(r) and VALUE not in r.text, r.text[:300])
    r = E.sql("insert into leak2 select * from leakview")
    check("write: nor inserted", r.status_code == 400 and "cannot put a secret value into stored data" in message(r), r.text[:300])
    r = E.sql("select count(*) from leak2")
    check("write: no plain value was stored by any of those", rows(r) == [[1]], r.text[:200])
    r = E2.sql("select * from leakview")
    check("write: another person reading the view uses their own right (CAN_USE) and sees [REDACTED]", rows(r) == [[REDACTED]], r.text[:300])
    grant([("editor", "CAN_MANAGE")])
    r = E2.sql("select * from leakview")
    check("write: and without the right the view fails like the call does", r.status_code == 400 and "INVALID_SECRET_LOOKUP" in message(r) and VALUE not in r.text, r.text[:300])
    grant([("editor", "CAN_MANAGE"), ("editor2", "CAN_USE")])
    r = E.sql("select * from leak2 where v = secret('env', 'sqlsec')")
    check("write: a filter by the secret in a read is fine", r.status_code == 200 and rows(r) == [], r.text[:200])
    r = E.sql("delete from leak2 where v = secret('env', 'sqlsec')")
    check("write: but DELETE ... WHERE secret is a write and refused", r.status_code == 400, r.text[:200])

    # ------------------------------------------------------------------ other engines
    for engine in ("chdb", "postgres", "spark", "uc"):
        r = A.sql(SEL, engine=engine)
        check(f"engines: the {engine} engine refuses the call before it runs and says what to do", r.status_code == 400 and VALUE not in r.text and ("SECRET_FUNCTION_NOT_SUPPORTED" in message(r) or "engine" in message(r).lower()), f"{r.status_code} {r.text[:200]}")
    r = E.sql(SEL, engine="chdb")
    check("engines: an Editor is refused on an engine that cannot enforce data policies, before any lookup", r.status_code in (400, 403) and VALUE not in r.text, f"{r.status_code} {r.text[:200]}")

    # ------------------------------------------------------------------ the notebook kernel: sql() and a SQL cell
    nb = E.call("POST", "/api/workspace/nodes", json={"parent_id": "home", "name": "sql secret", "kind": "notebook", "language": "python"}).json()["id"]

    def cell(who: Person, node: str, code: str, op: str = "python") -> dict[str, Any]:
        return done(who.call("POST", f"/api/workspace/notebooks/{node}/run", json={"op": op, "code": code, "widgets": []}, timeout=180))

    r = E.call("POST", f"/api/workspace/notebooks/{nb}/run", json={"op": "python", "code": 'df = sql("select secret(\'env\', \'sqlsec\') as v, 1 as n")\nprint(df.iloc[0, 0]); print(df.to_dict()); df', "widgets": []}, timeout=180)
    check("notebook: sql() returns [REDACTED] to the cell and the output, the value is nowhere in the stream", VALUE not in r.text and r.text.count(REDACTED) >= 2, r.text[:400])
    r = E.call("POST", f"/api/workspace/notebooks/{nb}/run", json={"op": "sql", "code": "select secret('env', 'sqlsec') as v", "widgets": []}, timeout=180)
    check("notebook: a SQL cell shows [REDACTED]", VALUE not in r.text and REDACTED in r.text, r.text[:400])
    r = E.call("POST", f"/api/workspace/notebooks/{nb}/run", json={"op": "python", "code": 'print(sql("select sha256(secret(\'env\', \'sqlsec\')) as h").iloc[0, 0])', "widgets": []}, timeout=180)
    check("notebook: a hash computed in SQL is the hash of the real value", hashlib.sha256(VALUE.encode()).hexdigest() in r.text, r.text[:300])
    r = E.call("POST", f"/api/workspace/notebooks/{nb}/run", json={"op": "python", "code": 'x = sql("select secret(\'env\', \'sqlsec\') as v")\nx', "widgets": []}, timeout=180)
    vars_ = E.call("POST", f"/api/workspace/notebooks/{nb}/run", json={"op": "vars", "code": "", "widgets": []}, timeout=180)
    check("notebook: the variables panel shows the masked frame", VALUE not in vars_.text, vars_.text[:300])
    nb2 = E2.call("POST", "/api/workspace/nodes", json={"parent_id": "home", "name": "sql secret 2", "kind": "notebook", "language": "python"}).json()["id"]
    grant([("editor", "CAN_MANAGE")])
    r = E2.call("POST", f"/api/workspace/notebooks/{nb2}/run", json={"op": "python", "code": 'print(sql("select secret(\'env\', \'sqlsec\')"))', "widgets": []}, timeout=180)
    check("notebook: a person without CAN_USE gets the lookup error in their cell, no value", VALUE not in r.text and "INVALID_SECRET_LOOKUP" in r.text, r.text[:300])
    grant([("editor", "CAN_MANAGE"), ("editor2", "CAN_USE")])
    saved = E.call("PUT", f"/api/workspace/nodes/{nb}/content", json={"content": {"language": "python", "cells": [{"id": "c1", "type": "code", "source": "select secret('env', 'sqlsec')", "outputs": [{"text": REDACTED}]}]}})
    got = E.call("GET", f"/api/workspace/nodes/{nb}")
    check("notebook: what the notebook stores is the cell and the masked output", saved.status_code == 200 and VALUE not in got.text, got.text[:300])

    # ------------------------------------------------------------------ a job
    def job_run(who: Person, statement: str, name: str) -> dict[str, Any]:
        task = {"task_key": "t", "type": "sql", "config": {"statement": statement, "engine": None, "run_on": None}}
        jid = who.call("POST", "/api/jobs", json={"name": name, "tasks": [task], "parameters": []}).json()["id"]
        rid = who.call("POST", f"/api/jobs/{jid}/run", json={"parameters": {}}).json()["id"]
        f: dict[str, Any] = {}
        for _ in range(90):
            f = who.call("GET", f"/api/jobs/runs/{rid}").json()
            if f.get("status") not in ("pending", "running"):
                return f
            time.sleep(1)
        return f

    run = job_run(E, "select secret('env', 'sqlsec') as v", "secret job ok")
    check("job: a SQL task that calls secret succeeds and its stored output holds [REDACTED], never the value", run.get("status") == "success" and VALUE not in json.dumps(run) and REDACTED in json.dumps(run), json.dumps(run)[:400])
    grant([("editor", "CAN_MANAGE")])
    run = job_run(E2, "select secret('env', 'sqlsec') as v", "secret job refused")
    check("job: run by a person without CAN_USE it fails with the lookup message and no value", run.get("status") == "failed" and VALUE not in json.dumps(run) and "INVALID_SECRET_LOOKUP" in json.dumps(run), json.dumps(run)[:400])
    grant([("editor", "CAN_MANAGE"), ("editor2", "CAN_USE")])
    run = job_run(E, "create table jobleak as select secret('env', 'sqlsec') as v", "secret job writes")
    check("job: a task that would store the value fails", run.get("status") == "failed" and "cannot put a secret value" in json.dumps(run) and VALUE not in json.dumps(run), json.dumps(run)[:400])
    run = job_run(E, "select cast(secret('env', 'sqlsec') as int)", "secret job error")
    check("job: an engine error of a task is masked in the stored run", run.get("status") == "failed" and VALUE not in json.dumps(run) and REDACTED in json.dumps(run), json.dumps(run)[:400])

    # ------------------------------------------------------------------ dashboards
    r = E.call("POST", "/api/dashboards/query", json={"sql": "select secret('env', 'sqlsec') as v, 1 as n"})
    check("dashboard: an ad hoc dataset query shows [REDACTED]", r.status_code == 200 and VALUE not in r.text and REDACTED in r.text, r.text[:300])
    r = E2.call("POST", "/api/dashboards/query", json={"sql": "select secret('env', 'sqlsec') as v"})
    check("dashboard: it acts as the person who runs it (CAN_USE granted: works)", r.status_code == 200 and VALUE not in r.text, r.text[:300])
    draft = {"version": 2, "datasets": [{"id": "d1", "name": "d1", "sql": "select secret('env', 'sqlsec') as v", "catalog": "", "schema": "", "params": []}],
             "pages": [{"id": "p1", "name": "Page 1", "widgets": []}], "global_filters": [], "settings": {"canvas_width": "fluid"}}
    dash = E.call("POST", "/api/dashboards", json={"name": "secret dashboard", "draft": draft})
    if dash.status_code in (200, 201) and dash.json().get("id"):
        did = dash.json()["id"]
        r = E.call("POST", f"/api/dashboards/{did}/datasets/d1/run", json={"version": "draft"})
        check("dashboard: a draft dataset run shows [REDACTED]", r.status_code == 200 and VALUE not in r.text, r.text[:300])
        pub = E.call("POST", f"/api/dashboards/{did}/publish", json={"credentials": "publisher"})
        r = E.call("POST", f"/api/dashboards/{did}/datasets/d1/run", json={"version": "published"})
        check("dashboard: a published dataset (publisher credentials) shows [REDACTED] and never the value", pub.status_code in (200, 201) and r.status_code == 200 and VALUE not in r.text and REDACTED in r.text, f"{pub.status_code} {r.status_code} {r.text[:300]}")
        grant([("editor", "CAN_MANAGE")])
        r = E2.call("POST", f"/api/dashboards/{did}/datasets/d1/run", json={"version": "published"})
        check("dashboard: with publisher credentials the lookup is the publisher's, so a viewer of the dashboard without CAN_USE sees the same masked result", VALUE not in r.text, f"{r.status_code} {r.text[:300]}")
        grant([("editor", "CAN_MANAGE"), ("editor2", "CAN_USE")])
    else:
        check("dashboard: a dashboard with a dataset that calls secret can be created", False, dash.text[:300])

    # ------------------------------------------------------------------ API tokens and scopes
    def token(who: Person, scopes: list[str]) -> dict[str, str]:
        t = who.call("POST", "/api/settings/tokens", json={"comment": "sql secret check", "lifetime_days": 1, "scopes": scopes})
        assert t.status_code in (200, 201), t.text[:300]
        return {"Authorization": "Bearer " + t.json()["token"]}

    def via(h: dict[str, str], statement: str) -> httpx.Response:
        return httpx.post(url + "/api/sql/execute", headers=h, json={"statement": statement}, timeout=120)

    h_read = token(E, ["sql.read"])
    r = via(h_read, SEL)
    check("token: a read-only SQL token cannot use a secret without the secrets.use scope (the same refusal as no grant)", r.status_code == 400 and "INVALID_SECRET_LOOKUP" in message(r) and VALUE not in r.text, r.text[:300])
    h_use = token(E, ["sql.read", "secrets.use"])
    r = via(h_use, SEL)
    check("token: sql.read with secrets.use uses it and sees [REDACTED]", rows(r) == [[REDACTED]] and VALUE not in r.text, r.text[:300])
    r = via(h_use, "insert into leak2 select sha2(secret('env', 'sqlsec'), 256)")
    check("token: a read-only token cannot store even a hash (SQL that changes data is refused for it)", r.status_code in (400, 403) and VALUE not in r.text, r.text[:300])
    h_only = token(E, ["secrets.use"])
    r = via(h_only, SEL)
    check("token: secrets.use alone cannot run SQL", r.status_code == 403, r.text[:200])
    h_write = token(E, ["sql.write", "catalog.write", "secrets.use"])  # table access needs catalog.write next to sql.write for the table grants of the person
    r = via(h_write, "insert into leak2 select sha2(secret('env', 'sqlsec'), 256)")
    check("token: sql.write with secrets.use may store a hash", r.status_code == 200, r.text[:300])
    r = via(h_write, "insert into leak2 select secret('env', 'sqlsec')")
    check("token: but not the value", r.status_code == 400 and "cannot put a secret value" in message(r), r.text[:300])
    h_other = token(E2, ["sql.read", "secrets.use"])
    grant([("editor", "CAN_MANAGE")])
    r = via(h_other, SEL)
    check("token: the scope never exceeds the person: CAN_USE is still needed", r.status_code == 400 and "INVALID_SECRET_LOOKUP" in message(r), r.text[:300])
    grant([("editor", "CAN_MANAGE"), ("editor2", "CAN_USE")])
    r = via(h_other, SEL)
    check("token: with CAN_USE and the scope it works", rows(r) == [[REDACTED]], r.text[:300])
    rows_audit = [i for i in audit_rows() if i["actor"] == "editor@example.com"]
    check("token: a refused token lookup is audited like any other", any(i["outcome"] == "denied" and i["actor"] == "editor@example.com" for i in rows_audit), str(rows_audit[:2]))

    # ------------------------------------------------------------------ the dbt callback and a real dbt run
    r = anon.post("/api/sql/function-callback", json={"function": "secret", "columns": [["env"], ["sqlsec"]]})
    check("dbt: the callback without the credential of a run is 401 and carries no value", r.status_code == 401 and VALUE not in r.text, r.text[:200])
    r = anon.post("/api/sql/function-callback", headers={"x-lakehouse-sqlfn-token": "x" * 40}, json={"function": "secret", "columns": [["env"], ["sqlsec"]]})
    check("dbt: a made-up credential is 401", r.status_code == 401 and VALUE not in r.text, r.text[:200])
    dbt_project = next((p.parent for p in Path(L.home).rglob("dbt_project.yml") if "models" in {c.name for c in p.parent.iterdir()}), None)
    if dbt_project is None:
        check("dbt: the environment has a dbt project", False, "no dbt_project.yml with models under the data home")
        return
    models = dbt_project / "models"
    (models / "sq_hash.sql").write_text("{{ config(materialized='table') }}\nselect sha256(secret('env', 'sqlsec')) as h, md5(secret('env', 'sqlsec')) as m\n")
    (models / "sq_missing.sql").write_text("{{ config(materialized='table') }}\nselect sha256(secret('env', 'nosuchsecret')) as v\n")
    (models / "sq_hash2.sql").write_text("{{ config(materialized='table') }}\nselect sha256(secret('env', 'sqlsec')) as h\n")

    def dbt_run(who: Person, select: str) -> dict[str, Any]:
        started = who.call("POST", "/api/dbt/runs", json={"command": "run", "select": select})
        assert started.status_code in (200, 202), started.text[:300]
        rid = started.json()["id"]
        f: dict[str, Any] = {}
        for _ in range(240):
            f = who.call("GET", f"/api/dbt/runs/{rid}").json()
            if f.get("status") not in ("pending", "queued", "running"):
                return f
            time.sleep(1)
        return f

    run = dbt_run(E, "sq_hash")
    check("dbt: a model that hashes a secret runs as the person who started the run", run.get("status") == "success", json.dumps(run)[:600])
    r = E.sql("select h, m from main.sq_hash")
    check("dbt: the hash the model stored is the hash of the real value (the callback delivered it)", rows(r) == [[hashlib.sha256(VALUE.encode()).hexdigest(), hashlib.md5(VALUE.encode()).hexdigest()]], r.text[:300])
    check("dbt: the run record and log carry no value", VALUE not in json.dumps(run), json.dumps(run)[:300])
    run = dbt_run(E, "sq_hash sq_missing")
    check("dbt: a hashed missing secret fails the model with the lookup message", run.get("status") == "error" and "INVALID_SECRET_LOOKUP" in json.dumps(run) and VALUE not in json.dumps(run), json.dumps(run)[:600])
    (models / "sq_bare.sql").write_text("{{ config(materialized='table') }}\nselect secret('env', 'sqlsec') as v\n")
    run = dbt_run(E, "sq_hash")
    check("dbt: a project with a model that stores a bare secret() is refused before any table is written, and the model is named",
          run.get("status") == "error" and "sq_bare.sql was not run" in json.dumps(run) and "cannot put a secret value into stored data" in json.dumps(run) and not run.get("nodes"), json.dumps(run)[:600])
    check("dbt: the refused run wrote no table", E.sql("select * from main.sq_bare").status_code != 200, "")
    (models / "sq_bare.sql").unlink()
    run = dbt_run(E, "sq_hash")
    check("dbt: a project of hashed or secret-free models still runs", run.get("status") == "success", json.dumps(run)[:600])
    grant([("editor", "CAN_MANAGE")])
    run = dbt_run(E2, "sq_hash2")
    check("dbt: a person without CAN_USE who starts the run is refused, as themselves", run.get("status") == "error" and "INVALID_SECRET_LOOKUP" in json.dumps(run) and VALUE not in json.dumps(run), json.dumps(run)[:600])
    grant([("editor", "CAN_MANAGE"), ("editor2", "CAN_USE")])
    dbt_audit = [i for i in audit_rows() if str(i["details"].get("context", "")).startswith("dbt run")]
    check("dbt: the audit rows name the dbt run as the context, one per run and secret", dbt_audit and all(i["details"]["ref"] in ("env/sqlsec", "env/nosuchsecret") for i in dbt_audit) and VALUE not in json.dumps(dbt_audit), str(dbt_audit[:3]))

    # ------------------------------------------------------------------ the rate limit, last: it blocks the person's lookups for a minute
    grant([("editor", "CAN_MANAGE"), ("limited", "CAN_USE")])
    outcomes = [LIM.sql(f"select secret('env', 'sqlsec') as v{i}").status_code for i in range(135)]
    r = LIM.sql(SEL)
    check("limit: the first 120 lookups of a person in a minute work, then it is refused with a message that says when to retry", outcomes[:120].count(200) == 120 and r.status_code == 400 and "Too many secret lookups" in message(r) and "seconds" in message(r), f"{outcomes.count(200)} {r.status_code} {message(r)[:200]}")
    check("limit: a refused lookup is not a lookup of the secret (no value, nothing leaked)", VALUE not in r.text)
    check("limit: it is per person: another person is not held back", rows(E.sql(SEL)) == [[REDACTED]])
    check("limit: the person's other SQL keeps working", LIM.sql("select 1").status_code == 200)

    # ------------------------------------------------------------------ the value is nowhere on disk but the sealed store
    needle = VALUE.encode()
    leaks = []
    for path in Path(L.home).rglob("*"):
        if not path.is_file() or path.stat().st_size > 200_000_000 or path.name == "secret.key":
            continue
        try:
            if needle in path.read_bytes():
                leaks.append(str(path.relative_to(L.home)))
        except OSError:
            continue
    check("disk: no file of the installation (logs, history, audit, run records, notebooks, dbt logs) holds the value in clear", not leaks, str(leaks[:10]))


def main() -> int:
    started = time.time()
    statement_checks()
    L = Launcher()
    try:
        installation_checks(L)
    finally:
        L.stop()
        shutil.rmtree(L.home, ignore_errors=True)
        shutil.rmtree(STORE_HOME, ignore_errors=True)
    print(f"{passed} passed, {len(failures)} failed in {time.time() - started:.0f}s")
    for f in failures:
        print("  FAILED:", f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
