# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

import lakehouse

app = FastAPI(title="Warehouse JSON API", description="Rows and SQL over the Lakehouse Studio warehouse.")


class QueryRequest(BaseModel):
    statement: str
    row_limit: int = Field(1000, ge=1, le=100000)


def as_json(result: lakehouse.Result) -> dict:
    return {"columns": result.columns, "rows": result.to_records(), "row_count": len(result), "truncated": result.truncated}


@app.exception_handler(lakehouse.LakehouseError)
def lakehouse_error(_, exc: lakehouse.LakehouseError):
    return JSONResponse({"detail": str(exc)}, status_code=400)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/tables")
def list_tables() -> dict:
    return {"tables": lakehouse.tables()}


@app.get("/rows")
def rows(table: str, limit: int = Query(100, ge=1, le=10000)) -> dict:
    """First rows of a table or view in the main schema."""
    if table not in lakehouse.tables():
        raise HTTPException(status_code=404, detail=f"Unknown table '{table}'")
    return {"table": table, **as_json(lakehouse.table_rows(table, limit))}


@app.post("/query")
def run_query(req: QueryRequest) -> dict:
    """Run a SQL statement on the warehouse."""
    return as_json(lakehouse.query(req.statement, req.row_limit))


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Warehouse JSON API</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  body { font: 14px/1.5 system-ui, sans-serif; margin: 0; background: #12171c; color: #e6edf3; }
  main { max-width: 960px; margin: 0 auto; padding: 24px; }
  h1 { font-size: 22px; margin: 0 0 4px; } h2 { font-size: 15px; margin: 28px 0 8px; }
  p, label { color: #95a3b1; } a { color: #5a97da; }
  select, textarea, button { font: inherit; color: inherit; background: #1b2229; border: 1px solid #2d363e; border-radius: 6px; padding: 6px 10px; }
  textarea { width: 100%; box-sizing: border-box; font-family: ui-monospace, Menlo, monospace; }
  button { background: #5a97da; color: #0d1217; border: 0; cursor: pointer; font-weight: 600; }
  table { border-collapse: collapse; width: 100%; margin-top: 10px; }
  th, td { text-align: left; padding: 6px 10px; border-bottom: 1px solid #2d363e; }
  th { color: #95a3b1; font-weight: 600; } .err { color: #f0706a; } code { background: #1b2229; padding: 1px 5px; border-radius: 4px; }
</style></head>
<body><main>
  <h1>Warehouse JSON API</h1>
  <p>Endpoints: <code>GET tables</code>, <code>GET rows?table=&amp;limit=</code>, <code>POST query</code>. Interactive docs at <a href="docs">docs</a>.</p>

  <h2>Rows</h2>
  <label>Table <select id="table"></select></label> <button id="load">Load rows</button>

  <h2>Query</h2>
  <textarea id="sql" rows="4">select * from sales_by_franchise order by revenue desc</textarea>
  <p><button id="run">Run query</button></p>

  <div id="status"></div>
  <table id="grid"></table>
</main>
<script>
  // Relative URLs keep this page working both directly and behind the Lakehouse Studio proxy.
  const $ = (id) => document.getElementById(id);
  function show(data) {
    $("status").className = "";
    $("status").textContent = data.row_count + " rows" + (data.truncated ? " (truncated)" : "");
    const grid = $("grid"); grid.replaceChildren();
    const head = grid.insertRow();
    for (const c of data.columns) { const th = document.createElement("th"); th.textContent = c; head.appendChild(th); }
    for (const r of data.rows) {
      const tr = grid.insertRow();
      for (const c of data.columns) tr.insertCell().textContent = r[c] === null ? "null" : String(r[c]);
    }
  }
  async function call(url, init) {
    const res = await fetch(url, init);
    const body = await res.json();
    if (!res.ok) { $("status").className = "err"; $("status").textContent = body.detail; $("grid").replaceChildren(); return null; }
    return body;
  }
  $("load").onclick = async () => { const d = await call("rows?limit=100&table=" + encodeURIComponent($("table").value)); if (d) show(d); };
  $("run").onclick = async () => {
    const d = await call("query", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ statement: $("sql").value }) });
    if (d) show(d);
  };
  call("tables").then((d) => {
    if (!d) return;
    for (const t of d.tables) $("table").add(new Option(t, t));
    if (d.tables.includes("sales_by_franchise")) $("table").value = "sales_by_franchise";
  });
</script></body></html>
"""


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def index() -> str:
    return PAGE
