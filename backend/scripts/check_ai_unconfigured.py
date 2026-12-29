#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for AI Search, Document Intelligence, the document functions of SQL and Vyx on a workspace with NO AI model configured. Exits non-zero on a failure.

    cd backend && uv run python scripts/check_ai_unconfigured.py

Runs in-process against a throwaway LAKEHOUSE_HOME (sign-in off); the local Ollama probe is replaced so a developer machine with models pulled behaves like a new install. It checks that:

  ai search     no embedding model is reported as not ready, and creating an index (documents or table) is a 400 that says how to add one, twice the same, leaving no index behind
  sql           `ai_generate` fails the statement with the plain "add a chat model" 400 (never a 500, never a NULL per row), `ai_extract` with the compact Databricks field list runs on the
                rules engine, `ai_classify` gives a per-document `model_unavailable` error, and a function Databricks has but this app does not is a catalog error, not a crash
  doc intel     parse, rules extraction and a process run of text, CSV and HTML files work, a model engine asked for explicitly is a clear error, and every status is below 500
  vyx           a space is created, asked a question (the answer carries the "no chat model" message and the question is kept in the history), benchmarks run to a verdict of error and
                never stay running, benchmark generation is a 400, the editor stream ends with a `setup` error, and nothing answers 500
  parse units   a Docling paragraph that runs over a page break is cut at its page spans, and a paragraph whose parser lines stand apart (an invoice header) is read line by line
  compact       the Databricks forms of the `ai_extract` schema and the `ai_classify` labels expand to full bodies, and malformed ones are refused with a message
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HOME = tempfile.mkdtemp(prefix="lh-ai-unconfigured-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "disabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.ai import gateway  # noqa: E402
from app.vector import embedding  # noqa: E402
from app.docintel.document import BBox, Block, Line  # noqa: E402
from app.docintel.extract import grounding  # noqa: E402
from app.docintel.parse import worker  # noqa: E402
from app.docintel.sqlfuncs import compact  # noqa: E402
from app.main import app  # noqa: E402
from app.routers import vyx as vyx_router  # noqa: E402

failures: list[str] = []
client: TestClient


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS  " if ok else "FAIL  ") + name + (f"  {detail[:300]}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def message(r) -> str:
    try:
        return str(r.json().get("detail") or r.json().get("message") or "")
    except ValueError:
        return r.text


def sse(r) -> list[dict]:
    return [json.loads(ln[6:]) for ln in r.text.splitlines() if ln.startswith("data: ")]


def sql(statement: str):
    return client.post("/api/sql/execute", json={"statement": statement, "engine": "duckdb"})


def table() -> None:
    created = sql("CREATE TABLE main.faq AS SELECT 1 AS id, 'How do I reset my password?' AS question, 'account' AS topic")
    check("a table for the index and the space exists", created.status_code == 200, created.text)


def ai_search() -> None:
    models = client.get("/api/vector/embedding-models").json()
    check("no embedding model: not ready, no default", models["ready"] is False and models["default"] is None and models["options"] == [], str(models))
    for body in ({"name": "docs_idx", "source": {"kind": "documents"}},
                 {"name": "faq_idx", "source": {"kind": "table", "engine": "duckdb", "schema": "main", "table": "faq", "text_column": "question", "id_column": "id"}}):
        first, second = client.post("/api/vector/indexes", json=body), client.post("/api/vector/indexes", json=body)
        check(f"creating {body['name']} without an embedding model is a 400 that says what to add", first.status_code == 400 and "embedding model" in message(first).lower()
              and "AI Gateway" in message(first), f"{first.status_code} {first.text}")
        check(f"creating {body['name']} again answers the same", (second.status_code, message(second)) == (first.status_code, message(first)), second.text)
    check("no index is left behind by the refused creations", client.get("/api/vector/indexes").json()["items"] == [])
    gone = client.post("/api/vector/indexes/docs_idx/query", json={"query": "x"})
    check("querying an index that was never created is a 404", gone.status_code == 404, gone.text)
    spec = [{"id": "ollama:probe", "label": "probe", "source": "ollama", "model": "probe"}]
    with mock.patch.object(embedding, "options", return_value=spec), mock.patch.object(embedding, "embed", new=mock.AsyncMock(return_value=[[0.0] * 8])):
        made = client.post("/api/vector/indexes", json={"name": "probe_idx", "source": {"kind": "documents"}})
        again = client.post("/api/vector/indexes", json={"name": "probe_idx", "source": {"kind": "documents"}})
    check("an index is created once a model exists, and creating it again is a 409", made.status_code == 202 and again.status_code == 409, f"{made.status_code} {again.status_code} {made.text[:200]}")
    down = mock.AsyncMock(side_effect=embedding.EmbeddingError("Could not reach Ollama at http://127.0.0.1:1: refused"))
    with mock.patch.object(embedding, "embed", new=down):
        r = client.post("/api/vector/indexes/probe_idx/query", json={"query": "x"})
    check("searching while the embedding model is unreachable is a 400 with the reason, not a 500", r.status_code == 400 and "Could not reach Ollama" in message(r), f"{r.status_code} {r.text}")
    check("the index is listed with the status it had", [i["name"] for i in client.get("/api/vector/indexes").json()["items"]] == ["probe_idx"])
    check("the index is deleted", client.delete("/api/vector/indexes/probe_idx").status_code == 200 and client.delete("/api/vector/indexes/probe_idx").status_code == 404)


def sql_functions() -> None:
    r = sql("SELECT ai_generate('hello')")
    check("ai_generate without a chat model: 400 with the setup message", r.status_code == 400 and "No chat model is available" in message(r) and "AI Gateway" in message(r), f"{r.status_code} {r.text}")
    r = sql("SELECT ai_generate(q) FROM (VALUES ('a'), ('b')) AS t(q)")
    check("ai_generate over several rows fails once with the same message, not a NULL per row", r.status_code == 400 and "No chat model is available" in message(r), f"{r.status_code} {r.text}")
    r = sql("""SELECT ai_extract('Invoice 12 total 40 EUR', '["invoice_id", "total"]', '{"input": "text"}')::JSON -> '$.error' AS err""")
    check("ai_extract with the compact field list (Databricks form) runs without a model", r.status_code == 200 and r.json()["rows"][0][0] in (None, "null"), f"{r.status_code} {r.text}")
    r = sql("""SELECT ai_classify('please refund me', '["billing", "tech"]', '{"input": "text"}')::JSON -> '$.error.code' AS code""")
    check("ai_classify without a model answers a per-document model_unavailable error", r.status_code == 200 and "model_unavailable" in str(r.json()["rows"][0][0]), f"{r.status_code} {r.text}")
    r = sql("SELECT ai_query('model', 'prompt')")
    check("ai_query without any chat model is a 400 that says the endpoint does not exist", r.status_code == 400 and "does not exist" in message(r) and "Traceback" not in r.text, f"{r.status_code} {r.text}")
    r = sql("SELECT ai_no_such_function(1)")
    check("a function this app does not offer is a plain 400, not a crash", r.status_code == 400 and "ai_no_such_function" in message(r) and "Traceback" not in r.text, f"{r.status_code} {r.text}")
    r = sql("""SELECT ai_extract('x', '[1, 2]', '{"input": "text"}')""")
    check("a malformed compact schema is a 400 that says what a field list is", r.status_code == 400 and "field names" in message(r), f"{r.status_code} {r.text}")


def doc_intel() -> None:
    project = client.post("/api/docintel/projects", json={"name": "unconfigured"})
    check("project is created", project.status_code == 201, project.text)
    pid = project.json()["id"]
    files = {"invoice.txt": b"Invoice number: INV-1\nVendor: Acme Corp\nTotal due: 120.50 EUR\n", "rows.csv": b"region,revenue\nnorth,100\nsouth,200\n",
             "page.html": b"<html><body><h1>Terms</h1><p>Payment within 30 days.</p></body></html>"}
    ids: dict[str, str] = {}
    for name, data in files.items():
        r = client.post("/api/docintel/documents", data={"project_id": pid}, files={"file": (name, data)})
        again = client.post("/api/docintel/documents", data={"project_id": pid}, files={"file": (name, data)})
        parsed = client.post("/api/docintel/parse", json={"document_id": r.json()["id"], "project_id": pid, "include_document": False})
        check(f"{name} uploads and parses without a model", r.status_code == 201 and parsed.status_code == 200 and parsed.json()["summary"]["page_count"] >= 1, f"{r.status_code} {parsed.status_code} {parsed.text[:200]}")
        check(f"{name} uploaded twice is the same document", again.status_code in (200, 201) and again.json()["id"] == r.json()["id"], again.text)
        ids[name] = r.json()["id"]
    check("markdown of the text file is its text", "INV-1" in client.get(f"/api/docintel/documents/{ids['invoice.txt']}/markdown").text)
    check("the CSV is a table", client.get(f"/api/docintel/documents/{ids['rows.csv']}/tables/0").status_code == 200)
    schema = client.post("/api/docintel/schemas", json={"project_id": pid, "name": "invoice", "body": {"name": "invoice", "fields": [
        {"name": "invoice_number", "type": "string", "description": "Invoice number"}, {"name": "vendor", "type": "string", "description": "Vendor"}]}})
    check("a schema is stored", schema.status_code == 201, schema.text)
    ext = client.post("/api/docintel/extract", json={"document_id": ids["invoice.txt"], "schema": schema.json()["id"], "project_id": pid})
    fields = ext.json().get("fields", {}) if ext.status_code == 200 else {}
    check("rules extraction reads each value up to the end of its line", ext.status_code == 200 and fields.get("invoice_number", {}).get("value") == "INV-1"
          and fields.get("vendor", {}).get("value") == "Acme Corp", f"{ext.status_code} {ext.text[:300]}")
    llm = client.post("/api/docintel/extract", json={"document_id": ids["invoice.txt"], "schema": schema.json()["id"], "project_id": pid, "options": {"engine": "llm"}})
    check("extraction with the language model asked for is a structured model_unavailable error with the setup message",
          llm.status_code == 503 and llm.json().get("code") == "model_unavailable" and "AI Gateway" in message(llm), f"{llm.status_code} {llm.text[:300]}")
    run = client.post("/api/docintel/process", json={"project_id": pid, "document_id": ids["invoice.txt"]})
    check("a process run answers below 500", run.status_code < 500, f"{run.status_code} {run.text[:300]}")
    for method, path in (("get", f"/api/docintel/stats?project_id={pid}"), ("get", f"/api/docintel/retention?project_id={pid}"), ("get", f"/api/docintel/projects/{pid}/results"),
                         ("get", f"/api/docintel/review/items?project_id={pid}"), ("get", f"/api/docintel/batches?project_id={pid}")):
        r = getattr(client, method)(path)
        check(f"{path.split('?')[0]} answers below 500", r.status_code < 500, f"{r.status_code} {r.text[:200]}")


def vyx() -> None:
    space = client.post("/api/vyx/spaces", json={"name": "FAQ space", "engine": "duckdb", "tables": [["main", "faq"]], "sample_questions": ["How many questions are there?"],
                                                  "instructions": "Answer about the faq table"})
    check("a space is created without a model", space.status_code == 201, space.text)
    sid = space.json()["id"]
    check("space settings and sample questions are kept", client.get(f"/api/vyx/spaces/{sid}").json()["sample_questions"] == ["How many questions are there?"])
    asked = client.post(f"/api/vyx/spaces/{sid}/chat", json={"question": "How many questions are there?"})
    events = sse(asked)
    answer = next((e["message"] for e in events if e.get("type") == "message"), {})
    check("asking answers 200 and the answer says no chat model is available", asked.status_code == 200 and "No chat model is available" in str(answer.get("error")), asked.text[:400])
    check("the stream ends with the answer (no endless spinner)", events and events[-1].get("type") == "message", str(events[-1:]))
    conversations = client.get(f"/api/vyx/spaces/{sid}/conversations").json()["items"]
    check("the question is kept in the history", [c["title"] for c in conversations] == ["How many questions are there?"], str(conversations))
    detail = client.get(f"/api/vyx/conversations/{conversations[0]['id']}")
    check("the conversation can be opened", detail.status_code == 200 and "No chat model" in str(detail.json()["messages"][-1]["error"]), detail.text[:300])
    ran = client.post(f"/api/vyx/spaces/{sid}/run", json={"sql": "select topic, count(*) from main.faq group by 1"})
    check("running SQL in the space needs no model", ran.status_code == 200 and ran.json()["row_count"] == 1, ran.text[:300])
    refused = client.post(f"/api/vyx/spaces/{sid}/run", json={"sql": "drop table main.faq"})
    check("a write is refused with a 400", refused.status_code == 400, refused.text[:300])
    bench = client.post(f"/api/vyx/spaces/{sid}/benchmarks", json={"question": "count", "sql": "select count(*) from main.faq"})
    check("a benchmark is stored", bench.status_code == 201, bench.text)
    started = client.post(f"/api/vyx/spaces/{sid}/benchmark-runs", json={})
    check("a benchmark run starts", started.status_code == 202, started.text)
    client.delete(f"/api/vyx/benchmark-runs/{started.json()['id']}")  # the request's own task ends with the TestClient call; the run is driven below on a loop of its own
    run = vyx_router.store.create_run(sid, "Evaluation 1", 1, "check")
    asyncio.run(vyx_router._execute_run(run["id"], sid, vyx_router.store.list_benchmarks(sid), {"username": "check", "id": None}))
    done = next((r for r in client.get(f"/api/vyx/spaces/{sid}/benchmark-runs").json()["items"] if r["id"] == run["id"]), {})
    check("the benchmark run finishes with a verdict of error that names the missing model",
          done.get("status") == "completed" and done["results"] and all(x["verdict"] == "error" and "No chat model" in x["detail"] for x in done["results"]), str(done)[:400])
    gen = client.post(f"/api/vyx/spaces/{sid}/benchmarks/generate", json={"question": "how many", "sql": "select 1"})
    check("generating a benchmark needs a model: 400 with the setup message", gen.status_code == 400 and "No chat model" in message(gen), gen.text[:300])
    turn = client.post("/api/vyx/editor/turn", json={"message": "write a query"})
    events = sse(turn)
    check("the editor assistant answers with a setup error event", turn.status_code == 200 and events and events[-1].get("type") == "error" and events[-1].get("setup") is True
          and "No chat model" in events[-1].get("message", ""), turn.text[:300])
    for path in (f"/api/vyx/spaces/{sid}/monitoring", f"/api/vyx/spaces/{sid}/benchmarks", "/api/vyx/editor/chats", "/api/vyx/spaces"):
        check(f"{path} answers 200", client.get(path).status_code == 200)
    cloned = client.post(f"/api/vyx/spaces/{sid}/clone")
    check("a space is cloned", cloned.status_code == 201, cloned.text[:200])
    for space_id in (sid, cloned.json().get("id")):
        deleted = client.delete(f"/api/vyx/spaces/{space_id}")
        check("a space is deleted", deleted.status_code == 200, deleted.text)
    check("deleting it again is a 404", client.delete(f"/api/vyx/spaces/{sid}").status_code == 404)


def compact_forms() -> None:
    names = compact.schema(["invoice_id", "total"])
    check("a list of field names is a schema of string fields", [(f["name"], f["type"]) for f in names["fields"]] == [("invoice_id", "string"), ("total", "string")], str(names))
    typed = compact.schema({"total": {"type": "number", "description": "Total"}, "kind": {"type": "enum", "values": ["a", "b"]},
                            "lines": {"type": "array", "items": {"type": "object", "properties": {"sku": {"type": "string"}}}}})
    by = {f["name"]: f for f in typed["fields"]}
    check("typed fields keep type, description, enum values and nested properties", by["total"]["description"] == "Total" and by["kind"]["enum"] == ["a", "b"]
          and by["lines"]["fields"][0]["name"] == "sku", str(typed))
    full = {"name": "invoice", "fields": [{"name": "x", "type": "string"}]}
    check("a full schema passes through untouched", compact.schema(full) is full)
    for bad, why in (([], "empty list"), ([1], "non-string name"), ({}, "empty object"), ({"a": {"type": "bogus"}}, "unknown type"), ({"a": {"type": "enum"}}, "enum without values"),
                     ({"a": {"type": "array"}}, "array without items"), ({"a": {"type": "object"}}, "object without properties")):
        try:
            compact.schema(bad)
            check(f"a malformed compact schema is refused: {why}", False)
        except compact.CompactError as e:
            check(f"a malformed compact schema is refused: {why}", bool(str(e)))
    labels = compact.taxonomy(["urgent", "not_urgent"])
    check("a list of names is a taxonomy", [l["name"] for l in labels["labels"]] == ["urgent", "not_urgent"], str(labels))
    described = compact.taxonomy({"billing": "Payment issues", "tech": "Bugs"})
    check("an object of label to description keeps the descriptions", [(l["name"], l["description"]) for l in described["labels"]] == [("billing", "Payment issues"), ("tech", "Bugs")])
    for bad, why in ((["only"], "one label"), ([1, 2], "non-string labels"), ({"a": 1, "b": 2}, "non-string descriptions")):
        try:
            compact.taxonomy(bad)
            check(f"a malformed label list is refused: {why}", False)
        except compact.CompactError as e:
            check(f"a malformed label list is refused: {why}", bool(str(e)))


def parse_units() -> None:
    def prov(page: int, span: tuple[int, int], top: float) -> SimpleNamespace:
        bb = SimpleNamespace(to_top_left_origin=lambda height: SimpleNamespace(l=10.0, r=200.0, t=top, b=top + 12.0))
        return SimpleNamespace(page_no=page, charspan=span, bbox=bb)

    text = "Total due 10 EUR Page two: thanks"
    item = SimpleNamespace(text=text, prov=[prov(1, (0, 16), 100.0), prov(2, (17, len(text)), 40.0)])
    sizes = {1: (612.0, 792.0), 2: (612.0, 792.0)}
    parts = worker._page_parts(item, 1, (0.0, 0.0, 1.0, 1.0), text, sizes)
    check("a paragraph over a page break is cut into one part per page", [(p, t) for p, _, t in parts] == [(1, "Total due 10 EUR"), (2, "Page two: thanks")], str(parts))
    check("each part has its own box", parts[0][1] != parts[1][1], str(parts))
    only_second = worker._page_parts(item, 2, None, text, {2: (612.0, 792.0)})
    check("a page that was not asked for is dropped", [(p, t) for p, _, t in only_second] == [(2, "Page two: thanks")], str(only_second))
    broken = SimpleNamespace(text=text, prov=[prov(1, (0, 16), 100.0), prov(2, (17, 999), 40.0)])
    check("spans that do not fit the text leave it whole", worker._page_parts(broken, 1, None, text, sizes) == [(1, None, text)])
    single = SimpleNamespace(text=text, prov=[prov(1, (0, len(text)), 100.0)])
    check("an item on one page stays whole", worker._page_parts(single, 1, None, text, sizes) == [(1, None, text)])

    def lines(texts: list[str], pitch: float) -> list[Line]:
        return [Line(text=t, bbox=BBox(x0=0.1, y0=0.03 + i * pitch, x1=0.4, y1=0.03 + i * pitch + 0.014)) for i, t in enumerate(texts)]

    rows = ["INVOICE", "Invoice number: INV-2026-0042", "Vendor: Acme Corp"]
    spaced = Block(id="p1-b1", type="paragraph", page=1, text=" ".join(rows), lines=lines(rows, 0.025))
    check("lines that stand apart are read one by one", [t for t, _ in grounding.text_units(spaced)] == rows, str(grounding.text_units(spaced)))
    prose = Block(id="p1-b2", type="paragraph", page=1, text=" ".join(rows), lines=lines(rows, 0.017))
    check("tightly set lines of one paragraph stay one run", [t for t, _ in grounding.text_units(prose)] == [" ".join(rows)])
    changed = Block(id="p1-b3", type="paragraph", page=1, text="Something else entirely", lines=lines(rows, 0.025))
    check("lines that do not cover the text are not used", [t for t, _ in grounding.text_units(changed)] == ["Something else entirely"])
    broken_lines = Block(id="p1-b4", type="paragraph", page=1, text="a\nb", lines=lines(["a", "b"], 0.025))
    check("a block with its own line breaks keeps them", [t for t, _ in grounding.text_units(broken_lines)] == ["a", "b"])


def main() -> int:
    global client
    client = TestClient(app, base_url="http://localhost")
    offline = {"running": False, "url": "http://127.0.0.1:1", "models": []}
    try:
        with mock.patch.object(gateway, "ollama_status", return_value=offline):
            table()
            ai_search()
            sql_functions()
            doc_intel()
            vyx()
        parse_units()
        compact_forms()
    finally:
        shutil.rmtree(HOME, ignore_errors=True)
    print(f"\n{len(failures)} check(s) failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)  # worker threads of the app may outlive the checks
