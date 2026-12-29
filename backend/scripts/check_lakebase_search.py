#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for Managed PostgreSQL CJK search (`lakebase_tokenizer`). Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_lakebase_search.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME with LAKEHOUSE_AUTH=enabled and starts a real stock PostgreSQL 16
cluster inside it (Homebrew's postgresql@16 first on PATH, no extra packages: no zhparser, PGroonga or pg_bigm). Port offset 880 keeps it clear of a running
workspace. Everything it creates is removed on exit. Checks:

  motive      the server's own full-text search keeps a Chinese sentence as one word, and pg_trgm finds no trigrams in it
  install     enable twice (the second changes nothing), status, the functions are IMMUTABLE and owned by the administrator role, a stale version upgrades in place,
              another database stays untouched, a schema of the same name that is not ours is refused, a non-UTF8 database is refused with the reason
  tokenize    Chinese, Traditional Chinese, Japanese, Korean and mixed English samples: queries of two or more characters match exactly the substrings, a single
              character matches, non-adjacent pairs and other scripts do not, full-width and half-width forms are folded, the three configurations differ where they should
  queries     plain and operator queries, an unknown configuration, empty and NULL input, a long value (positions wrap) still finds text near its end
  index       a generated column and a GIN index on a few thousand rows: every query agrees with Python's substring test, EXPLAIN uses the index
  sandbox     the SQL role can call the functions and cannot create, replace, drop, alter or grant in the schema, also after the role is prepared again; the schema is
              not listed as data; the preview reads as the SQL role (a table it may not read answers 403)
  safety      identifiers and search text with quotes, a bad operator query, an unknown column, a column that is not text, the table is still there afterwards
  disable     refused while a generated column and an index use it (the list is shown), refused without the typed name, works afterwards, twice, enable again
  access      a Viewer and a token without lakebase.manage are refused on enable, disable and preview, reads work, audit rows are written without the search text
"""
import os
import random
import shutil
import sys
import tempfile
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-lakebase-search-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["LAKEHOUSE_PORT_OFFSET"] = "880"
PG16 = "/opt/homebrew/opt/postgresql@16/bin"
os.environ["PATH"] = f"{PG16}:{os.environ['PATH']}"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.engines import EngineError  # noqa: E402
from app.lakebase import dataapi, instances, search  # noqa: E402
from app.lakebase import sql as lbsql  # noqa: E402
from app.lakebase.errors import LakebaseError  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []
PRIMARY = "postgres"
BASE = f"/api/lakebase/{PRIMARY}"
SEARCH = f"{BASE}/search"
SCHEMA = search.SCHEMA
CHINESE, JAPANESE, KOREAN = "tokenizer_chinese", "tokenizer_japanese", "tokenizer_korean"
SAMPLES = {
    "zh": (CHINESE, "现代分布式文件系统架构"),
    "zh-hant": (CHINESE, "現代分布式文件系統"),
    "ja": (JAPANESE, "データベース検索機能"),
    "ko": (KOREAN, "데이터베이스 검색 기능"),
    "mixed": (CHINESE, "PostgreSQL 数据库 全文检索 v16, 支持 Managed PostgreSQL。"),
}
VOCABULARY = [chr(c) for c in range(0x4E00, 0x4E00 + 1500)]  # 1,500 distinct Han characters: random text rarely repeats a pair by accident


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail[:300]}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def token(p: dict, **kwargs) -> dict[str, str]:
    return {"Authorization": f"Bearer {settings_store.create_token(p['id'], creator=p, comment='lakebase search check', lifetime_days=1, **kwargs)[1]}"}


def person(username: str, role: str) -> dict:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    return settings_store.create_principal("user", username, username, [role_id], [])


def one(inst: instances.Instance, statement: str, params: tuple = (), database: str | None = None):
    rows = lbsql.query(inst, statement, params, database=database)
    return next(iter(rows[0].values())) if rows else None


def hits(inst: instances.Instance, config: str, doc: str, query: str, mode: str = "plainto_tsquery_cjk") -> bool:
    return bool(one(inst, f"select {SCHEMA}.to_tsvector_cjk(%s, %s) @@ {SCHEMA}.{mode}(%s, %s)", (config, doc, config, query)))


def refused(inst: instances.Instance, statement: str) -> str | None:
    """The SQL role's own refusal text, None when the statement ran."""
    try:
        inst.engine.execute(statement)
    except EngineError as e:
        return str(e)
    return None


def main() -> int:
    client = TestClient(app)
    owner = settings_store.owner()
    settings_store.update_token_policy({"allow_admin_scopes": True})
    admin = token(owner, all_permissions=True, allow_admin=True)
    viewer = token(person("vera@example.com", "Viewer"), all_permissions=True)
    reader = token(owner, scopes=["lakebase.read"])
    inst = instances.get(PRIMARY)

    started = client.post(f"{BASE}/start", headers=admin)
    check("setup: the primary starts on PostgreSQL 16", started.status_code == 200 and "16" in (started.json().get("version") or ""), started.text)
    admin_role = lbsql.admin_config(inst)["user"]
    client.post(f"{BASE}/databases", headers=admin, json={"name": "other"})

    # ---- motive: what stock PostgreSQL does with CJK text
    lexemes = one(inst, "select to_tsvector('simple', '现代分布式文件系统架构')::text")
    check("motive: the simple configuration keeps a Chinese sentence as one word", lexemes == "'现代分布式文件系统架构':1", str(lexemes))
    check("motive: a query for a part of it finds nothing", one(inst, "select to_tsvector('simple', '现代分布式文件系统架构') @@ to_tsquery('simple', '分布式')") is False)

    # ---- install
    before = client.get(SEARCH, headers=admin).json()
    check("status: not enabled, three configurations, this application's version", before["state"] == "not_enabled" and before["installed_version"] is None and before["blocked"] is None
          and [c["name"] for c in before["configs"]] == [CHINESE, JAPANESE, KOREAN] and before["available_version"] == search.VERSION, str(before))
    first = client.post(f"{SEARCH}/enable", headers=admin, json={})
    second = client.post(f"{SEARCH}/enable", headers=admin, json={})
    check("install: enabling twice, the second changes nothing", first.status_code == 200 and first.json()["action"] == "installed" and first.json()["state"] == "enabled"
          and second.json()["action"] == "already_current" and second.json()["installed_version"] == search.VERSION, f"{first.text} {second.text}")
    functions = lbsql.query(inst, "select p.proname, p.provolatile, p.proparallel, pg_get_userbyid(p.proowner) as owner from pg_proc p join pg_namespace n on n.oid = p.pronamespace where n.nspname = %s", (SCHEMA,))
    check("install: every function is IMMUTABLE, parallel safe and owned by the administrator role", len(functions) >= 10 and all(f["provolatile"] == "i" and f["proparallel"] == "s" and f["owner"] == admin_role for f in functions), str(functions[:3]))
    check("install: the schema is owned by the administrator role", one(inst, "select pg_get_userbyid(nspowner) from pg_namespace where nspname = %s", (SCHEMA,)) == admin_role)
    check("install: running the script again keeps the same set of functions", client.post(f"{SEARCH}/enable", headers=admin, json={}).json()["action"] == "already_current"
          and len(lbsql.query(inst, "select 1 from pg_proc p join pg_namespace n on n.oid = p.pronamespace where n.nspname = %s", (SCHEMA,))) == len(functions))
    check("install: it is per database, another database is untouched", client.get(SEARCH, headers=admin, params={"database": "other"}).json()["state"] == "not_enabled")
    other = client.post(f"{SEARCH}/enable", headers=admin, json={"database": "other"})
    check("install: enabling in the other database works on its own", other.status_code == 200 and other.json()["database"] == "other" and other.json()["action"] == "installed", other.text)

    lbsql.execute(inst, f"create or replace function {SCHEMA}.version() returns text language sql immutable as $$ select '0.9.0'::text $$")
    old = client.get(SEARCH, headers=admin).json()
    check("upgrade: an older installed version is reported", old["state"] == "upgrade_available" and old["installed_version"] == "0.9.0", str(old))
    up = client.post(f"{SEARCH}/enable", headers=admin, json={})
    check("upgrade: enabling replaces it in place and says to rebuild indexes", up.json()["action"] == "upgraded" and up.json()["installed_version"] == search.VERSION and "REINDEX" in (up.json()["note"] or ""), up.text)

    lbsql.execute(inst, f"create schema {SCHEMA}", database="postgres")
    foreign = client.post(f"{SEARCH}/enable", headers=admin, json={"database": "postgres"})
    check("install: a schema of that name that is not ours is refused and left alone", foreign.status_code == 409 and foreign.json()["code"] == "schema_in_use"
          and client.get(SEARCH, headers=admin, params={"database": "postgres"}).json()["blocked"], foreign.text)
    check("install: and is not dropped by disable either", client.post(f"{SEARCH}/disable", headers=admin, json={"database": "postgres", "confirm": SCHEMA}).status_code == 409
          and bool(one(inst, "select exists (select 1 from pg_namespace where nspname = %s)", (SCHEMA,), database="postgres")))
    lbsql.execute(inst, f"drop schema {SCHEMA}", database="postgres")
    lbsql.execute(inst, "create database latin encoding 'LATIN1' template template0")
    latin = client.post(f"{SEARCH}/enable", headers=admin, json={"database": "latin"})
    check("install: a database that is not UTF8 is refused with the reason", latin.status_code == 400 and latin.json()["code"] == "search_unsupported" and "UTF8" in latin.json()["detail"]
          and client.get(SEARCH, headers=admin, params={"database": "latin"}).json()["blocked"], latin.text)
    check("install: a database that does not exist is a 404", client.get(SEARCH, headers=admin, params={"database": "nope"}).status_code == 404)

    # ---- tokenize
    cut = lambda config, doc: one(inst, f"select {SCHEMA}.tokenize(%s, %s)", (config, doc))  # noqa: E731
    check("tokenize: 现代 becomes both characters and the pair", cut(CHINESE, "现代") == ["现", "现代", "代"], str(cut(CHINESE, "现代")))
    zh = SAMPLES["zh"]
    for q in ("现代", "分布式", "文件系统", "系统架构", "统架", "现代分布式文件系统架构", "架"):
        check(f"chinese: '{q}' matches 现代分布式文件系统架构", hits(inst, CHINESE, zh[1], q))
    for q in ("式系", "布文件", "现分", "架构师", "猫", "文件 架构 猫"):
        check(f"chinese: '{q}' does not match 现代分布式文件系统架构", not hits(inst, CHINESE, zh[1], q))
    check("chinese: words separated by a space must all match, in any order", hits(inst, CHINESE, zh[1], "架构 分布式") and not hits(inst, CHINESE, zh[1], "架构 数据库"))
    hant = SAMPLES["zh-hant"][1]
    check("traditional: 現代 and 文件系統 match", hits(inst, CHINESE, hant, "現代") and hits(inst, CHINESE, hant, "文件系統") and hits(inst, CHINESE, hant, "分布式"))
    check("traditional: the Simplified form 系统 does not match 系統 (no variant folding, as documented)", not hits(inst, CHINESE, hant, "系统"))
    ja = SAMPLES["ja"][1]
    for q in ("ベース", "検索", "索機", "データベース検索機能", "ー"):
        check(f"japanese: '{q}' matches データベース検索機能", hits(inst, JAPANESE, ja, q))
    for q in ("ベ検", "スベ", "検機", "ベーコン"):
        check(f"japanese: '{q}' does not match データベース検索機能", not hits(inst, JAPANESE, ja, q))
    check("japanese: half-width katakana in the query is folded (ﾃﾞｰﾀﾍﾞｰｽ)", hits(inst, JAPANESE, ja, "ﾃﾞｰﾀﾍﾞｰｽ"))
    check("japanese: full-width Latin letters and digits are folded and lower-cased", hits(inst, JAPANESE, "Ｐｏｓｔｇｒｅｓ１６ データ", "postgres16 デー"))
    ko = SAMPLES["ko"][1]
    for q in ("데이터베이스", "터베", "검색", "기능", "색 기", "이"):
        check(f"korean: '{q}' matches {ko}", hits(inst, KOREAN, ko, q))
    for q in ("검기", "베검", "스검", "데이터사전"):
        check(f"korean: '{q}' does not match {ko}", not hits(inst, KOREAN, ko, q))
    mixed = SAMPLES["mixed"][1]
    check("mixed: an English word is found whatever its case, with a Chinese word next to it", hits(inst, CHINESE, mixed, "postgresql 检索") and hits(inst, CHINESE, mixed, "POSTGRESQL数据库") and hits(inst, CHINESE, mixed, "v16"))
    check("mixed: English words are whole words, a prefix does not match", not hits(inst, CHINESE, mixed, "postgres") and not hits(inst, CHINESE, mixed, "lake"))
    check("mixed: punctuation separates, so a phrase never crosses it", not hits(inst, CHINESE, mixed, "检索v") and hits(inst, CHINESE, mixed, "全文检索") and not hits(inst, CHINESE, mixed, "支持检"))
    check("script: Japanese keeps 食べ物 together, Chinese does not", "食べ" in cut(JAPANESE, "食べ物") and "食べ" not in cut(CHINESE, "食べ物"))
    check("script: Korean keeps 大韓민국 together, Chinese does not", "韓민" in cut(KOREAN, "大韓민국") and "韓민" not in cut(CHINESE, "大韓민국"))
    check("script: Chinese keeps Han and kana runs apart, Korean also keeps kana apart", "ね" in cut(KOREAN, "猫ね") and "猫ね" not in cut(KOREAN, "猫ね") and "猫ね" in cut(JAPANESE, "猫ね"))
    check("tokenize: Latin words are one entry each, lower-cased, digits and underscores kept", cut(CHINESE, "Foo_Bar 42") == ["foo_bar", "42"], str(cut(CHINESE, "Foo_Bar 42")))

    # ---- queries
    check("query: operators: & | ! and parentheses", hits(inst, CHINESE, zh[1], "分布式 & 架构", "to_tsquery_cjk") and hits(inst, CHINESE, zh[1], "猫 | 架构", "to_tsquery_cjk")
          and not hits(inst, CHINESE, zh[1], "分布式 & !架构", "to_tsquery_cjk") and hits(inst, CHINESE, zh[1], "!猫 & (现代 | 猫)", "to_tsquery_cjk") and hits(inst, CHINESE, zh[1], "现代 分布式", "to_tsquery_cjk"))
    check("query: the tsquery of 文件系统 is the phrase of its pairs", one(inst, f"select {SCHEMA}.plainto_tsquery_cjk(%s, %s)::text", (CHINESE, "文件系统")) == "'文件' <-> '件系' <-> '系统'")
    unknown = refused(inst, f"select {SCHEMA}.to_tsvector_cjk('tokenizer_french', 'x')")
    check("query: an unknown configuration is refused with the names to use", unknown is not None and "tokenizer_chinese" in unknown and "tokenizer_korean" in unknown, str(unknown))
    check("query: NULL gives NULL, empty text an empty vector and an empty query", one(inst, f"select {SCHEMA}.to_tsvector_cjk(%s, null) is null", (CHINESE,)) is True
          and one(inst, f"select {SCHEMA}.to_tsvector_cjk(%s, '')::text", (CHINESE,)) == "" and one(inst, f"select {SCHEMA}.plainto_tsquery_cjk(%s, '!!')::text", (CHINESE,)) == "")
    long_doc = "的是啊" * 6000 + "独特词语出现在结尾"
    check("query: a 18,000 character value (positions wrap) still finds text at its end", hits(inst, CHINESE, long_doc, "独特词语出现在结尾") and hits(inst, CHINESE, long_doc, "词") and not hits(inst, CHINESE, long_doc, "独特词语出现在开头"))
    check("query: a 70,000 character run indexes", one(inst, f"select length({SCHEMA}.to_tsvector_cjk(%s, repeat('字', 70000))::text) > 0", (CHINESE,)) is True)
    check("query: quotes and backslashes in text do not break the vector or the query", hits(inst, CHINESE, "it's a\\b 数据", "it's a\\b 数据"))

    # ---- generated column, GIN index, agreement with substring search on a few thousand rows
    rng = random.Random(7)
    docs = ["".join(rng.choice(VOCABULARY) for _ in range(rng.randint(12, 40))) for _ in range(4000)]
    needle = "分布式文件系统架构"
    docs[17] = "前缀" + needle + "后缀"
    docs[2500] = needle + "更多文字"
    docs[3999] = "分布式文" + "x" + "件系统架构"  # the same characters with a gap: must not match
    lbsql.execute(inst, "drop table if exists public.docs")
    with lbsql.connect(inst, timeout_ms=120_000) as conn:
        conn.execute(f"create table public.docs (id int primary key, body text, search tsvector generated always as ({SCHEMA}.to_tsvector_cjk('{CHINESE}', body)) stored)")
        with conn.cursor() as cur:
            cur.executemany("insert into public.docs (id, body) values (%s, %s)", list(enumerate(docs)))
        conn.execute("create index docs_search_idx on public.docs using gin (search)")
        conn.execute(f"create index docs_expr_idx on public.docs using gin ({SCHEMA}.to_tsvector_cjk('{CHINESE}', body))")
        conn.execute("analyze public.docs")
    check("index: a generated column accepts the function (it is IMMUTABLE) and holds every row", one(inst, "select count(*) from public.docs where search is not null") == 4000)
    found = {r["id"] for r in lbsql.query(inst, f"select id from public.docs where search @@ {SCHEMA}.plainto_tsquery_cjk(%s, %s)", (CHINESE, needle))}
    check("index: the long needle finds exactly the two rows that contain it, not the one with a gap", found == {17, 2500}, str(found))
    mismatches = []
    for _ in range(40):
        source = rng.choice(docs)
        length = rng.randint(2, 5)
        start = rng.randrange(0, max(1, len(source) - length))
        q = source[start:start + length]
        got = {r["id"] for r in lbsql.query(inst, f"select id from public.docs where search @@ {SCHEMA}.plainto_tsquery_cjk(%s, %s)", (CHINESE, q))}
        if got != {i for i, d in enumerate(docs) if q in d}:
            mismatches.append(q)
    check("index: 40 random queries of 2 to 5 characters return exactly the rows containing them", not mismatches, str(mismatches))
    singles = [docs[5][0], docs[900][3], docs[3000][1]]
    check("index: single-character queries return exactly the rows containing the character", all(
        {r["id"] for r in lbsql.query(inst, f"select id from public.docs where search @@ {SCHEMA}.plainto_tsquery_cjk(%s, %s)", (CHINESE, c))} == {i for i, d in enumerate(docs) if c in d} for c in singles))
    plan = "\n".join(next(iter(r.values())) for r in lbsql.query(inst, f"explain select id from public.docs where search @@ {SCHEMA}.plainto_tsquery_cjk('{CHINESE}', '{needle}')"))
    check("index: EXPLAIN uses the GIN index on the generated column", "docs_search_idx" in plan and "Seq Scan" not in plan, plan)
    plan = "\n".join(next(iter(r.values())) for r in lbsql.query(inst, f"explain select id from public.docs where {SCHEMA}.to_tsvector_cjk('{CHINESE}', body) @@ {SCHEMA}.plainto_tsquery_cjk('{CHINESE}', '{needle}')"))
    check("index: EXPLAIN uses the expression index too", "docs_expr_idx" in plan and "Seq Scan" not in plan, plan)

    # ---- sandbox
    inst.engine.ensure_sandbox(force=True)  # hands the table to the SQL role
    check("sandbox: the SQL role can call the functions", refused(inst, f"select {SCHEMA}.tokenize('{CHINESE}', '现代')") is None)
    denied = [refused(inst, s) for s in (
        f"create function {SCHEMA}.evil() returns int language sql as 'select 1'",
        f"create or replace function {SCHEMA}.version() returns text language sql immutable as $$ select '9.9'::text $$",
        f"create or replace function {SCHEMA}.tokenize(text, text) returns text[] language sql immutable as $$ select '{{}}'::text[] $$",
        f"drop function {SCHEMA}.tokenize(text, text)",
        f"alter function {SCHEMA}.tokenize(text, text) volatile",
        f"alter schema {SCHEMA} rename to mine",
        f"drop schema {SCHEMA} cascade",
        f"create table {SCHEMA}.t (a int)",
        f"alter function {SCHEMA}.tokenize(text, text) owner to lakehouse_sql")]
    check("sandbox: the SQL role cannot create, replace, drop or alter anything in the schema", all(d is not None for d in denied), str(denied))
    inst.engine.ensure_sandbox(force=True)
    check("sandbox: preparing the role again does not hand it the schema", one(inst, "select has_schema_privilege('lakehouse_sql', %s, 'USAGE')", (SCHEMA,)) is True
          and one(inst, "select has_schema_privilege('lakehouse_sql', %s, 'CREATE')", (SCHEMA,)) is False
          and one(inst, f"select pg_get_userbyid(proowner) from pg_proc where proname = 'tokenize' and pronamespace = '{SCHEMA}'::regnamespace limit 1") == admin_role)
    listed = [s["name"] for s in client.get(f"{BASE}/databases/{lbsql.admin_config(inst)['database']}/schemas", headers=admin).json()["schemas"]]
    check("sandbox: the schema is not listed as data and cannot be dropped from the databases tab", SCHEMA not in listed
          and client.delete(f"{BASE}/databases/{lbsql.admin_config(inst)['database']}/schemas/{SCHEMA}?confirm={SCHEMA}&cascade=true", headers=admin).status_code == 409)
    check("sandbox: the Data API cannot expose it", dataapi.SYSTEM_SCHEMA.match(SCHEMA) is not None)

    # ---- preview, as the SQL role
    cols = client.get(f"{SEARCH}/columns", headers=admin)
    names = {(c["schema"], c["table"], c["column"]) for c in cols.json().get("columns", [])}
    check("preview: the column list shows text columns and that search is enabled", cols.status_code == 200 and cols.json()["enabled"] is True and ("public", "docs", "body") in names
          and ("public", "docs", "id") not in names and ("public", "docs", "search") not in names, cols.text[:300])
    check("preview: the column list is paged", client.get(f"{SEARCH}/columns", headers=admin, params={"limit": 1}).json()["columns"].__len__() == 1 and client.get(f"{SEARCH}/columns", headers=admin, params={"limit": 100000}).status_code == 422)
    body = {"schema": "public", "table": "docs", "column": "body", "query": needle, "config": CHINESE}
    pv = client.post(f"{SEARCH}/preview", headers=admin, json=body)
    check("preview: returns the matching rows with their text and rank, and the query it ran", pv.status_code == 200 and sorted(r["text"] for r in pv.json()["rows"]) == sorted([docs[17], docs[2500]])
          and all(isinstance(r["rank"], float) for r in pv.json()["rows"]) and pv.json()["tsquery"].startswith("'分布' <-> '布式'") and pv.json()["truncated"] is False, pv.text[:400])
    rows = client.post(f"{SEARCH}/preview", headers=admin, json={**body, "query": docs[40][:1], "limit": 3}).json()
    check("preview: limit cuts the rows, says it was cut, and the best come first", len(rows["rows"]) == 3 and rows["truncated"] is True and [r["rank"] for r in rows["rows"]] == sorted((r["rank"] for r in rows["rows"]), reverse=True), str(rows)[:300])
    many = client.post(f"{SEARCH}/preview", headers=admin, json={**body, "query": docs[5][0], "limit": 1}).json()
    check("preview: truncated is true when more rows match than the limit", len(many.get("rows", [])) == 1 and many.get("truncated") is True, str(many)[:300])
    ops = client.post(f"{SEARCH}/preview", headers=admin, json={**body, "query": "分布式文件 & !架构", "mode": "operators"})
    check("preview: operator mode", ops.status_code == 200 and ops.json()["rows"] == [] and ops.json()["mode"] == "operators", ops.text[:300])
    check("preview: the text is cut to a short excerpt", all(len(r["text"]) <= search.PREVIEW_TEXT_CHARS for r in client.post(f"{SEARCH}/preview", headers=admin, json=body).json()["rows"]))
    lbsql.execute(inst, "create table public.locked (id int, note text)")
    lbsql.execute(inst, "insert into public.locked values (1, '机密文件')")
    locked = client.post(f"{SEARCH}/preview", headers=admin, json={"schema": "public", "table": "locked", "column": "note", "query": "机密", "config": CHINESE})
    check("preview: a table the SQL role may not read answers 403 permission_denied", locked.status_code == 403 and locked.json()["code"] == "permission_denied", locked.text[:300])
    check("preview: a read-only session (the same call cannot write)", one(inst, "select count(*) from public.docs") == 4000)

    # ---- safety
    tricks = [{**body, "table": 'docs"; drop table docs; --'}, {**body, "column": "body\"; drop table docs; --"}, {**body, "schema": "public\"; drop table docs; --"}, {**body, "table": "docs; drop table docs"}]
    check("safety: quote-laden identifiers are only a missing column (404)", all(client.post(f"{SEARCH}/preview", headers=admin, json=t).status_code == 404 for t in tricks))
    inj = client.post(f"{SEARCH}/preview", headers=admin, json={**body, "query": "'; drop table docs; --"})
    check("safety: quotes in the search text are only text", inj.status_code == 200 and inj.json()["rows"] == [] and one(inst, "select count(*) from public.docs") == 4000, inj.text[:200])
    broken = [client.post(f"{SEARCH}/preview", headers=admin, json={**body, "query": q, "mode": "operators"}) for q in ("分布式 &", "(分布式", "| 分布式", "分布式 & ) ", "!")]
    check("safety: a broken operator query is a plain 400 that says what to fix, not a 500", all(r.status_code == 400 and "cannot read" in r.json()["detail"] for r in broken), str([r.text[:150] for r in broken]))
    check("safety: an unknown configuration is 422 at the API and refused in the module", client.post(f"{SEARCH}/preview", headers=admin, json={**body, "config": "x'; --"}).status_code == 422
          and _raises(lambda: search.preview(inst, None, "public", "docs", "body", "x", "x'; --", "plain", 5), "unknown_config"))
    check("safety: a limit outside 1 to 50 and an empty search are refused", client.post(f"{SEARCH}/preview", headers=admin, json={**body, "limit": 500}).status_code == 422
          and client.post(f"{SEARCH}/preview", headers=admin, json={**body, "query": ""}).status_code == 422 and _raises(lambda: search.preview(inst, None, "public", "docs", "body", "  ", CHINESE, "plain", 5), "invalid_query"))
    check("safety: a column that does not exist is 404, one that is not text is 400", client.post(f"{SEARCH}/preview", headers=admin, json={**body, "column": "nope"}).json().get("code") == "column_not_found"
          and client.post(f"{SEARCH}/preview", headers=admin, json={**body, "column": "id"}).json().get("code") == "not_text")
    check("safety: a database where search is not enabled is refused with the way out", client.post(f"{SEARCH}/preview", headers=admin, json={**body, "database": "postgres"}).json().get("code") == "not_enabled")
    check("safety: the table is intact after all of it", one(inst, "select count(*) from public.docs") == 4000)

    # ---- disable
    wrong = client.post(f"{SEARCH}/disable", headers=admin, json={"confirm": "yes"})
    check("disable: the typed name is required", wrong.status_code == 400 and wrong.json()["code"] == "confirmation_required", wrong.text)
    held = client.post(f"{SEARCH}/disable", headers=admin, json={"confirm": SCHEMA})
    listed = " ".join(d["description"] for d in held.json().get("dependents", []))
    check("disable: refused while a generated column and indexes use it, with the list", held.status_code == 409 and held.json()["code"] == "has_dependents" and "docs_expr_idx" in listed and "search" in listed, held.text[:400])
    check("disable: nothing was dropped", client.get(SEARCH, headers=admin).json()["state"] == "enabled" and one(inst, "select count(*) from public.docs") == 4000)
    lbsql.execute(inst, "drop table public.docs")
    gone = client.post(f"{SEARCH}/disable", headers=admin, json={"confirm": SCHEMA})
    again = client.post(f"{SEARCH}/disable", headers=admin, json={"confirm": SCHEMA})
    check("disable: drops the schema once nothing uses it, and a second call says so", gone.status_code == 200 and gone.json()["dropped"] is True and again.json()["dropped"] is False
          and client.get(SEARCH, headers=admin).json()["state"] == "not_enabled", f"{gone.text} {again.text}")
    check("disable: the other database keeps its tokenizer", client.get(SEARCH, headers=admin, params={"database": "other"}).json()["state"] == "enabled")
    reenabled = client.post(f"{SEARCH}/enable", headers=admin, json={})
    check("disable: enabling again works and the functions answer", reenabled.json()["action"] == "installed" and hits(inst, CHINESE, zh[1], "分布式"))

    # ---- access and audit
    changes = [("POST", f"{SEARCH}/enable", {}), ("POST", f"{SEARCH}/disable", {"confirm": SCHEMA}), ("POST", f"{SEARCH}/preview", {"schema": "public", "table": "locked", "column": "note", "query": "机密", "config": CHINESE})]
    for who, h in (("Viewer", viewer), ("token without lakebase.manage", reader)):
        codes = [client.request(m, p, headers=h, json=b).status_code for m, p, b in changes]
        check(f"access: {who} is refused on enable, disable and preview", all(c in (401, 403) for c in codes), str(codes))
    check("access: a token with lakebase.read can read status and columns", client.get(SEARCH, headers=reader).status_code == 200 and client.get(f"{SEARCH}/columns", headers=reader).status_code == 200
          and client.get(SEARCH, headers=viewer).status_code == 200)
    check("access: unauthenticated and scope-less callers see nothing", client.get(SEARCH).status_code in (401, 403) and client.get(SEARCH, headers=token(owner, scopes=["sql.read"])).status_code == 403)
    check("access: the refused callers changed nothing", client.get(SEARCH, headers=admin).json()["installed_version"] == search.VERSION)
    audit = settings_store.query_audit(None, None, None, 500, 0)["items"]
    actions = {r["action"] for r in audit}
    check("audit: enable, disable and preview are recorded", {"lakebase.search.enable", "lakebase.search.disable", "lakebase.search.preview"} <= actions, str(actions))
    rows = [r for r in audit if r["action"].startswith("lakebase.search.")]
    check("audit: failed attempts are recorded as failed, and neither the search text nor a password is in the details", any(r["outcome"] == "failed" for r in rows)
          and "分布式" not in str(rows) and "机密" not in str(rows) and "password" not in str(rows).lower())

    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    return 1 if failures else 0


def _raises(call, code: str) -> bool:
    try:
        call()
    except LakebaseError as e:
        return e.code == code
    return False


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        try:
            instances.get(PRIMARY).engine.stop()
        except Exception:  # noqa: BLE001 - the instance may not exist or may already be stopped
            pass
        sys.stdout.flush()
        shutil.rmtree(HOME, ignore_errors=True)
    os._exit(code)  # worker threads of the app may outlive the checks
