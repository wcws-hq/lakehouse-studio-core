# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Seed of the catalog area for scripts/check_pagination.py: schemas, tables, views, a volume, favorites, grants and table history (catalog, delta), profiling, quality
suites, PII, contracts, discover domains, policies, anomaly monitors, vector index documents, glossary and graph, dbt, ingestion pipelines, prep flows, query assets.

Everything is created through the app's own routes (SQL statements for the objects); a kind this stack cannot create is reported by `ctx.seed` as a note."""
import time

CAT = "warehouse"  # the one catalog of the DuckDB engine (the only engine this stack runs without a Unity Catalog server)
SCH = "pgseed"
TABLES = 30
USERS = [f"seed{i:02d}@example.com" for i in range(28)]  # created by the base seeding


def _tab(i: int) -> str:
    return f"t{i:02d}"


def seed(ctx) -> None:
    def sql(statement: str, headers: dict | None = None):
        return ctx.post("/api/sql/execute", {"statement": statement}, headers)

    def put(path: str, body: dict, headers: dict | None = None):
        r = ctx.client.put(path, headers=headers or ctx.OWNER, json=body)
        if r.status_code not in (200, 201):
            raise RuntimeError(f"PUT {path} -> {r.status_code} {r.text[:120]}")
        return r.json() if r.content else None

    def stage(name: str, fn) -> None:
        try:
            fn()
        except Exception as e:  # noqa: BLE001 - one stage failing must not hide the others
            ctx.notes.append(f"catalog seed stage {name}: {type(e).__name__}: {str(e)[:140]}")

    def bind(template: str, **values: str) -> None:
        for k, v in values.items():
            ctx.bind[f"{template}:{k}"] = v

    def poll(fn, what: str, seconds: float = 90.0) -> None:
        """Wait until fn() is true: background runs (profiling, scans) finish in a thread."""
        end = time.time() + seconds
        while time.time() < end:
            if fn():
                return
            time.sleep(0.3)
        raise RuntimeError(f"{what} did not finish")

    def get(path: str, **params):
        r = ctx.get(path, **params)
        if r.status_code != 200:
            raise RuntimeError(f"GET {path} -> {r.status_code} {r.text[:120]}")
        return r.json()

    hub = f"{CAT}.{SCH}.hub"

    # ------------------------------------------------------------------------------------------------ catalog objects
    def objects() -> None:
        sql(f"create schema {CAT}.{SCH}")
        ctx.seed("catalog schemas", lambda i: sql(f"create schema {CAT}.pgs{i:02d}"))
        ctx.seed("catalog tables", lambda i: sql(f"create table {CAT}.{SCH}.{_tab(i)} (id int, name varchar, amount double, country varchar, created_at timestamp) using delta"), TABLES)
        ctx.seed("catalog table comments", lambda i: sql(f"comment on table {CAT}.{SCH}.{_tab(i)} is 'seeded table {i}'"), TABLES)
        ctx.seed("catalog table tags", lambda i: put("/api/catalog/tags", {"fqn": f"{CAT}.{SCH}.{_tab(i)}", "tags": [{"key": "team", "value": f"team{i % 4}"}, {"key": f"k{i:02d}", "value": "v"}]}), TABLES)
        ctx.seed("catalog views", lambda i: sql(f"create view {CAT}.{SCH}.v{i:02d} as select id, name from {CAT}.{SCH}.{_tab(i)}"), 6)
        # a table with many columns: /api/catalog/columns, profiling metrics and drift page its columns
        cols = ", ".join(f"c{i:02d} int" for i in range(1, 31))
        sql(f"create table {CAT}.{SCH}.wide (id int, name varchar, {cols}) using delta")
        sql(f"insert into {CAT}.{SCH}.wide values (1, 'a', {', '.join(str(i) for i in range(1, 31))}), (2, 'b', {', '.join(str(i * 2) for i in range(1, 31))})")
        for i in range(TABLES):
            sql(f"insert into {CAT}.{SCH}.{_tab(i)} values (1, 'a', 1.5, 'US', timestamp '2026-01-01 00:00:00'), (2, 'b', 2.5, 'UK', timestamp '2026-01-02 00:00:00'), (3, 'c', 3.5, 'ES', timestamp '2026-01-03 00:00:00')")
        bind("/api/catalog/schemas/{catalog}/{schema}", catalog=CAT, schema=SCH)
        bind("/api/catalog/table/{catalog}/{schema}/{table}/history", catalog=CAT, schema=SCH, table=_tab(1))
        ctx.query["/api/catalog/tables"] = {"schema": SCH}
        ctx.query["/api/catalog/columns"] = {"table": "wide", "schema": SCH}
        ctx.query["/api/catalog/grants"] = {"fqn": f"{CAT}.{SCH}.{_tab(0)}"}
        # volume with files
        ctx.post("/api/catalog/volumes", {"catalog": CAT, "schema_name": SCH, "name": "vol"})
        for i in range(0, 32, 8):
            r = ctx.client.post(f"/api/catalog/volumes/{CAT}/{SCH}/vol/files", headers=ctx.OWNER,
                                files=[("files", (f"file{j:02d}.txt", f"seed {j}".encode(), "text/plain")) for j in range(i, i + 8)])
            if r.status_code != 200:
                raise RuntimeError(f"upload {r.status_code} {r.text[:100]}")
        bind("/api/catalog/volumes/{catalog}/{schema}/{volume}/files", catalog=CAT, schema=SCH, volume="vol")
        # favorites of the owner
        ctx.seed("catalog favorites", lambda i: put("/api/catalog/favorites", {"fqn": f"{CAT}.{SCH}.{_tab(i)}"}), TABLES)
        # grants on one table, one per seeded user
        ctx.seed("catalog grants", lambda i: ctx.post("/api/catalog/grants", {"fqn": f"{CAT}.{SCH}.{_tab(0)}", "principals": [USERS[i]], "privileges": ["SELECT"]}), len(USERS))
        # events of one table: every grant and revoke writes one
        t1 = f"{CAT}.{SCH}.{_tab(1)}"
        ctx.seed("catalog table events", lambda i: ctx.post("/api/catalog/grants" if i % 2 == 0 else "/api/catalog/grants/revoke",
                                                          {"fqn": t1, "principals": [USERS[i // 2]], "privileges": ["SELECT"]} if i % 2 == 0
                                                          else {"fqn": t1, "grants": [{"principal": USERS[i // 2], "privilege": "SELECT"}]}), 30)

    stage("objects", objects)

    # ------------------------------------------------------------------------------------------------ delta
    def delta() -> None:
        sql(f"create table {CAT}.{SCH}.hist (id int, v varchar) using delta")
        ctx.seed("delta commits", lambda i: sql(f"insert into {CAT}.{SCH}.hist values ({i}, 'v{i}')"), 30)
        bind("/api/delta/table/{catalog}/{schema}/{table}/history", catalog=CAT, schema=SCH, table="hist")

    stage("delta", delta)

    # ------------------------------------------------------------------------------------------------ a hub table with many views on it (lineage, graph impact)
    def hub_views() -> None:
        sql(f"create table {hub} (id int, name varchar) using delta")
        sql(f"insert into {hub} values (1, 'a'), (2, 'b')")
        ctx.seed("views on one table", lambda i: sql(f"create view {CAT}.{SCH}.hubv{i:02d} as select id, name from {hub}"))
        ctx.query["/api/lineage/explore"] = {"node": hub}

    stage("hub", hub_views)

    # ------------------------------------------------------------------------------------------------ profiling
    def profiling() -> None:
        wide = f"{CAT}.{SCH}.wide"
        path = f"/api/profiling/{CAT}/{SCH}/wide"
        put(path, {"mode": "snapshot"})

        def run(i: int) -> None:
            r = ctx.client.post(path + "/run", headers=ctx.OWNER)
            if r.status_code != 202:
                raise RuntimeError(f"run {r.status_code} {r.text[:100]}")
            poll(lambda: get(path)["running"] is None, "a profiling run")
            if i == 1:
                sql(f"insert into {wide} (id, name, c01) values (3, 'c', 99)")  # the next run differs from this one: drift has something to show

        ctx.seed("profiling runs", run, 8)
        ctx.arrive["/api/profiling/{catalog}/{schema}/{table}/runs"] = lambda: run(2)
        for suffix in ("runs", "metrics", "drift"):
            bind(f"/api/profiling/{{catalog}}/{{schema}}/{{table}}/{suffix}", catalog=CAT, schema=SCH, table="wide")

    stage("profiling", profiling)

    # ------------------------------------------------------------------------------------------------ quality
    def quality() -> None:
        exps = [{"type": "not_null", "column": "id"}, {"type": "row_count_between", "params": {"min": 1, "max": 1000}}]
        made: list[str] = []

        def suite(i: int) -> None:
            made.append(ctx.post("/api/quality/suites", {"name": f"seed suite {i:02d}", "table": f"{CAT}.{SCH}.{_tab(i)}", "expectations": exps})["id"])

        ctx.seed("quality suites", suite)
        ctx.seed("quality runs", lambda i: ctx.post(f"/api/quality/suites/{made[0]}/run", {}), 8)
        ctx.seed("quality runs of other suites", lambda i: ctx.post(f"/api/quality/suites/{made[1 + i]}/run", {}), min(10, len(made) - 1))
        bind("/api/quality/suites/{suite_id}/runs", suite_id=made[0])
        ctx.arrive["/api/quality/suites/{suite_id}/runs"] = lambda: ctx.post(f"/api/quality/suites/{made[0]}/run", {})

    stage("quality", quality)

    # ------------------------------------------------------------------------------------------------ PII: scans, tagged columns
    def pii() -> None:
        ctx.seed("pii column tags", lambda i: put("/api/catalog/tags", {"fqn": f"{CAT}.{SCH}.wide", "column": f"c{i + 1:02d}",
                                                                          "tags": [{"key": "pii.email", "value": ""}, {"key": f"pii.k{i:02d}", "value": ""}]}), 30)
        ctx.query["/api/pii/erasure/targets"] = {"tag_key": "pii.email"}
        ctx.query["/api/pii/columns"] = {"table": f"{CAT}.{SCH}.wide"}
        ctx.query["/api/pii/scans"] = {"table": f"{CAT}.{SCH}.{_tab(0)}"}

        def scan(table: str) -> None:
            body = ctx.post("/api/pii/scan", {"table": table, "sample_size": 50}, ctx.OWNER, (200, 202))
            poll(lambda: get(f"/api/pii/scans/{body['id']}")["status"] != "running", "a PII scan")

        ctx.seed("pii scans of one table", lambda i: scan(f"{CAT}.{SCH}.{_tab(0)}"), 8)
        ctx.arrive["/api/pii/scans"] = lambda: scan(f"{CAT}.{SCH}.{_tab(0)}")
        ctx.seed("pii scans of other tables", lambda i: scan(f"{CAT}.{SCH}.{_tab(i + 1)}"), 27)

    stage("pii", pii)

    # ------------------------------------------------------------------------------------------------ maintenance
    def maintenance() -> None:
        ctx.seed("maintenance runs", lambda i: ctx.post(f"/api/maintenance/policies/{CAT}/{SCH}/{_tab(0)}/run", {"operation": "optimize"}), 8)
        ctx.arrive["/api/maintenance/runs"] = lambda: ctx.post(f"/api/maintenance/policies/{CAT}/{SCH}/{_tab(0)}/run", {"operation": "optimize"})

    stage("maintenance", maintenance)

    # ------------------------------------------------------------------------------------------------ contracts
    def contracts() -> None:
        cols = [{"name": "id", "type": "INTEGER"}, {"name": "name", "type": "VARCHAR"}, {"name": "amount", "type": "DOUBLE"}, {"name": "country", "type": "VARCHAR"},
                {"name": "created_at", "type": "TIMESTAMP"}]
        made: list[int] = []
        ctx.seed("contracts", lambda i: made.append(ctx.post("/api/contracts", {"table": f"{CAT}.{SCH}.{_tab(i)}", "schema": cols, "status": "active", "owner": "seed"})["id"]))
        cid = made[0]
        ctx.seed("contract checks", lambda i: ctx.post(f"/api/contracts/{cid}/check", {}), 8)

        def revise(i: int) -> None:
            more = cols + [{"name": f"extra{j}", "type": "INTEGER"} for j in range(i + 1)]
            put(f"/api/contracts/{cid}", {"schema": more, "status": "active", "owner": "seed", "change_note": f"revision {i}"})

        ctx.seed("contract versions", revise, 8)
        bind("/api/contracts/{contract_id}/checks", contract_id=str(cid))
        ctx.arrive["/api/contracts/{contract_id}/checks"] = lambda: ctx.post(f"/api/contracts/{cid}/check", {})
        bind("/api/contracts/{contract_id}/versions", contract_id=str(cid))

    stage("contracts", contracts)

    # ------------------------------------------------------------------------------------------------ discover domains, glossary, graph, lineage
    def domains() -> None:
        ctx.seed("discover domains", lambda i: ctx.post("/api/discover/domains", {"name": f"seed domain {i:02d}", "tag": f"team{i % 4}" if i < 4 else None}))

    stage("discover", domains)

    def glossary() -> None:
        ctx.seed("glossary terms", lambda i: ctx.post("/api/graph/glossary", {"name": f"seed term {i:02d}", "definition": f"definition {i}", "status": "approved" if i % 2 else "draft"}))

    stage("glossary", glossary)

    def graph() -> None:
        ctx.post("/api/graph/refresh", {}, None, (200, 202))
        poll(lambda: not get("/api/graph/status").get("running"), "the graph build")
        ctx.query["/api/graph/impact"] = {"node": f"table:{hub}"}
        ctx.query["/api/graph/search"] = {"q": "seed"}

    stage("graph", graph)

    # ------------------------------------------------------------------------------------------------ policies
    def policies() -> None:
        owner_id = ctx.owner["id"]
        ctx.seed("compute policies", lambda i: ctx.post("/api/policies/compute", {"name": f"seed compute policy {i:02d}", "cedar": 'permit (principal, action == Action::"instance.launch", resource);'}))
        ctx.seed("governed tags", lambda i: put(f"/api/policies/data/tags/governed/gov{i:02d}", {"description": f"governed {i}", "allowed_values": ["a", "b"]}))
        ctx.seed("model access rules", lambda i: ctx.post("/api/policies/models/rules", {"kind": "dashboard", "object": f"pgobj{i:02d}", "principal": {"kind": "user", "id": owner_id},
                                                                                         "level": "CAN_VIEW", "effect": "allow", "note": "seed"}))

    stage("policies", policies)

    # ------------------------------------------------------------------------------------------------ anomalies
    def anomalies() -> None:
        from app.stores import anomalies as store
        ids: list[int] = []
        ctx.seed("anomaly monitors", lambda i: ids.append(ctx.post("/api/anomalies/monitors", {"table": f"{CAT}.{SCH}.{_tab(i)}"})["id"]))
        m = store.get_monitor(ids[0])
        metric = m["metrics"][0]
        now = int(time.time() * 1000)
        verdict = {"flagged": False, "score": 0.1, "z": 0.0, "expected": 3.0, "lower": 1.0, "upper": 5.0}
        ctx.seed("anomaly points", lambda i: store.add_point(ids[0], metric, now - (40 - i) * 600_000, 3.0, verdict), 40)
        for i in range(30):
            point = {"ts": now - (30 - i) * 60_000, "severity": ("low", "medium", "high", "critical")[i % 4], "score": 0.9, "z": 4.0, "value": 50.0 + i, "expected": 3.0, "lower": 1.0, "upper": 5.0}
            a = store.open_anomaly(ids[i % len(ids)], metric, f"{CAT}.{SCH}.{_tab(i % len(ids))}", "open", point)
            if i % 3:
                store.resolve_anomaly(a["id"], now, "seed")  # a resolved episode leaves room for the next one of the same monitor and metric
        bind("/api/anomalies/monitors/{monitor_id}/series", monitor_id=str(ids[0]))
        ctx.query["/api/anomalies/monitors/{monitor_id}/series"] = {"metric": metric}

    stage("anomalies", anomalies)

    # ------------------------------------------------------------------------------------------------ vector indexes and documents (stores: no embedding model runs here)
    def vector() -> None:
        from app.stores import ml as ml_store
        from app.stores import vector as store
        spec = {"kind": "gateway", "model": "seed"}

        def index(i: int) -> None:
            name = f"seed_index_{i:02d}"
            store.create_index(name=name, description=f"seed {i}", source={"kind": "documents"}, embedding=spec, dimension=8, hybrid=True, chunk_size=800, chunk_overlap=100,
                               created_by=ctx.owner["username"])
            store.update_index(name, status="ready")
            ml_store.set_owner("vector-index", name, ctx.owner["username"])

        ctx.seed("vector indexes", index)

        def document(i: int) -> None:
            d = store.add_document("seed_index_00", f"doc{i:02d}.txt", 10 + i, f"/nonexistent/doc{i:02d}.txt")
            store.update_document(d["id"], status="ready", chunks=1)

        ctx.seed("vector documents", document, 30)
        bind("/api/vector/indexes/{name}/documents", name="seed_index_00")

    stage("vector", vector)

    # ------------------------------------------------------------------------------------------------ ingestion, prep, query assets
    def ingestion() -> None:
        def pipeline(i: int) -> None:
            ctx.post("/api/ingestion/pipelines", {"name": f"seed pipeline {i:02d}", "kind": "rest", "source": {"base_url": "https://example.invalid/api", "path": f"/items{i}"},
                                                  "target": {"engine": "duckdb", "schema_name": SCH, "table": f"ing{i:02d}", "mode": "replace"}})

        ctx.seed("ingestion pipelines", pipeline)

    stage("ingestion", ingestion)

    def prep() -> None:
        ctx.seed("prep flows", lambda i: ctx.post("/api/prep/flows", {"name": f"seed flow {i:02d}", "engine": "duckdb", "graph": {"nodes": [], "edges": []}}))

    stage("prep", prep)

    def assets() -> None:
        q = ctx.post("/api/queries", {"name": "seed query assets", "statement": "select 1"})
        qid = str(q["id"])
        ctx.seed("query visualizations", lambda i: ctx.post(f"/api/query-assets/{qid}/visualizations", {"name": f"viz {i:02d}", "type": "bar", "config": {}}), 10)
        ctx.seed("query comments", lambda i: ctx.post(f"/api/query-assets/{qid}/comments", {"body": f"comment {i:02d}"}), 10)
        ctx.seed("query versions", lambda i: ctx.post(f"/api/query-assets/{qid}/versions", {"statement": f"select {i}"}), 10)
        for kind in ("visualizations", "comments", "versions"):
            bind(f"/api/query-assets/{{query_id}}/{kind}", query_id=qid)

    stage("query assets", assets)

    # ------------------------------------------------------------------------------------------------ dbt: a project in the workspace home, runs in the store
    def dbt() -> None:
        from app import dbtmeta
        from app.stores import jobs as jobs_store
        root = dbtmeta.DBT_DIR
        (root / "models").mkdir(parents=True, exist_ok=True)
        (root / "dbt_project.yml").write_text('name: pgproject\nversion: "1.0.0"\nprofile: pgproject\nmodel-paths: ["models"]\nmacro-paths: ["macros"]\n')
        (root / "profiles.yml").write_text("pgproject:\n  target: dev\n  outputs:\n    dev:\n      type: duckdb\n      path: pg.duckdb\n      schema: main\n")
        sources = "".join(f"      - name: raw{i:02d}\n        freshness: {{warn_after: {{count: 1, period: day}}}}\n        loaded_at_field: created_at\n" for i in range(28))
        (root / "models" / "sources.yml").write_text(f"version: 2\nsources:\n  - name: seed\n    schema: main\n    tables:\n{sources}")
        for i in range(28):
            (root / "models" / f"m{i:02d}.sql").write_text(f"select {i} as id\n")
        ctx.seed("dbt runs", lambda i: jobs_store.create_dbt_run("build", {"select": f"m{i:02d}"}, "ui"))
        ctx.arrive["/api/dbt/runs"] = lambda: jobs_store.create_dbt_run("build", {"select": "m00"}, "ui")

    stage("dbt", dbt)
