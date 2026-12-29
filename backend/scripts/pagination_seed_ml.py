# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Seed of the ML area for check_pagination.py: experiments, runs, traces, logged models, artifacts, registered models and versions, serving endpoints and their request
log, evaluation sets and runs, agents (versions, runs, conversations), skills, MCP servers, the gateway (models, keys, request log), the Playground, feature store objects,
Vyx spaces (conversations, benchmarks, benchmark runs and tables), AI governance (templates, versions, assignments, activity, review queue, retention runs) and AI protection
(legal access grants, their items and log).

The managed MLflow server starts as a sidecar of the throwaway LAKEHOUSE_HOME (the port of this environment, 5010 unless LAKEHOUSE_PORT_OFFSET moves it). When it cannot start
the routes that need it are skipped with that reason; everything else is seeded through the app's own routes or stores."""
import json
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

N = 28  # more than 25 of every kind
CHILD = 10  # more than 7 per child list: page_size 3 takes four pages


def _bind(ctx, template: str, param: str, value: str) -> None:
    ctx.bind.setdefault(f"{template}:{param}", str(value))


def seed(ctx) -> None:
    mlflow_ok = _mlflow(ctx)
    _evals(ctx)
    _agents(ctx)
    _skills(ctx)
    _mcp(ctx)
    gateway_aliases = _gateway(ctx)
    _playground(ctx, gateway_aliases)
    _vyx(ctx)
    _features(ctx)
    _governance(ctx)
    _protection(ctx)
    if mlflow_ok:
        _models_and_serving(ctx)


# ------------------------------------------------------------------------------------------------------------------------------------------------ MLflow

MLFLOW: dict[str, Any] = {}

MLFLOW_ROUTES = ("/api/experiments", "/api/experiments/{experiment_id}/runs", "/api/experiments/{experiment_id}/models", "/api/experiments/{experiment_id}/traces",
                 "/api/experiments/runs/{run_id}/artifacts", "/api/models", "/api/models/{name}", "/api/models/{name}/lineage", "/api/serving", "/api/serving/{name}/requests")


def _mlflow(ctx) -> bool:
    from app.ml import tracking
    try:
        tracking.ensure_server()
    except Exception as e:  # noqa: BLE001 - the reason is the skip text
        last = e
        for _ in range(20):
            time.sleep(3)
            try:
                tracking.ensure_server()
                break
            except Exception as e2:  # noqa: BLE001
                last = e2
        else:
            for route in MLFLOW_ROUTES:
                ctx.skip[route] = f"the sandbox's MLflow server did not start on port {tracking.MLFLOW_PORT}: {str(last)[:100]}"
            return False
    import mlflow
    import mlflow.pyfunc
    c = tracking.client()

    class Echo(mlflow.pyfunc.PythonModel):
        def predict(self, context, model_input: list[list[int]], params=None) -> list[list[int]]:
            return model_input

    ctx.seed("experiments", lambda i: ctx.post("/api/experiments", {"name": f"pgseed experiment {i:02d}", "description": f"seeded {i}"}))
    exps = ctx.get("/api/experiments").json()["items"]
    mine = next((e for e in exps if e["name"] == "pgseed experiment 00"), None)
    if mine is None:
        ctx.notes.append("ml seed: no experiment to hang runs on")
        return True
    eid = mine["experiment_id"]

    # runs of one experiment: tiny, with a metric and a parameter each; the first one logs a real model and the artifacts the artifact listing needs
    runs: list[str] = []

    def make_run(i: int) -> None:
        r = c.create_run(eid, run_name=f"pgseed run {i:02d}")
        c.log_metric(r.info.run_id, "loss", 1.0 / (i + 1))
        c.log_param(r.info.run_id, "i", str(i))
        c.set_terminated(r.info.run_id)
        runs.append(r.info.run_id)

    ctx.seed("runs", make_run, N)
    if not runs:
        return True
    first = runs[-1]
    with mlflow.start_run(experiment_id=eid) as run:
        info = mlflow.pyfunc.log_model(name="model", python_model=Echo(), pip_requirements=["mlflow"])
    MLFLOW.update(run_id=run.info.run_id, model_id=info.model_id, experiment=eid)
    ctx.seed("run artifacts", lambda i: c.log_text(first, f"pgseed artifact {i}", f"note-{i:02d}.txt"), CHILD)
    ctx.seed("logged models", lambda i: c.finalize_logged_model(c.create_logged_model(eid, name=f"pgseed logged {i:02d}", source_run_id=first).model_id, "READY"), CHILD)
    _bind(ctx, "/api/experiments/{experiment_id}/runs", "experiment_id", eid)
    _bind(ctx, "/api/experiments/{experiment_id}/models", "experiment_id", eid)
    _bind(ctx, "/api/experiments/{experiment_id}/traces", "experiment_id", eid)
    _bind(ctx, "/api/experiments/runs/{run_id}/artifacts", "run_id", first)

    from app.agents import tracing
    tracing._configure()

    def make_trace(i: int) -> None:
        root = c.start_trace(f"pgseed trace {i:02d}", experiment_id=eid, inputs={"q": str(i)}, tags={"user": "check"})
        c.end_trace(root.trace_id, outputs={"a": str(i)})

    ctx.seed("traces", make_trace, CHILD + 2)
    mlflow.flush_trace_async_logging()
    for _ in range(60):
        if len(c.search_traces(locations=[eid], max_results=50, include_spans=False)) >= CHILD + 2:
            break
        time.sleep(0.5)
    return True


def _models_and_serving(ctx) -> None:
    if "model_id" not in MLFLOW:
        return
    base = {"run_id": MLFLOW["run_id"], "model_id": MLFLOW["model_id"]}
    ctx.seed("registered models", lambda i: ctx.post(f"/api/models/pgseed-model-{i:02d}/versions", base))
    for _ in range(CHILD - 1):  # versions of one model: its lineage and its own list page over them
        ctx.post("/api/models/pgseed-model-00/versions", base)
    _bind(ctx, "/api/models/{name}", "name", "pgseed-model-00")
    _bind(ctx, "/api/models/{name}/lineage", "name", "pgseed-model-00")

    ctx.seed("serving endpoints", lambda i: ctx.post("/api/serving", {"name": f"pgseed-endpoint-{i:02d}", "model_name": f"pgseed-model-{i:02d}", "ref_type": "version", "ref": "1", "start": False}))
    from app.stores import ml as ml_store
    ctx.seed("serving requests", lambda i: ml_store.record_request("pgseed-endpoint-00", 5.0 + i, 200 if i % 5 else 500, 10, 10, "owner", f"request {i}", f"response {i}", None if i % 5 else "boom"), 30)
    _bind(ctx, "/api/serving/{name}/requests", "name", "pgseed-endpoint-00")


# ------------------------------------------------------------------------------------------------------------------------------------------------ evaluations

def _evals(ctx) -> None:
    from app.stores import agents as agent_store
    ctx.seed("eval sets", lambda i: ctx.post("/api/evals/sets", {"name": f"pgseed eval set {i:02d}", "rows": [{"input": f"What is {i}+1?", "expected": str(i + 1)}]}))
    sets = ctx.get("/api/evals/sets").json()["items"]
    if not sets:
        return
    target = sets[0]

    def make_run(i: int) -> None:
        rid = agent_store.create_eval_run(name=f"pgseed eval run {i:02d}", set_id=target["id"], set_name=target["name"], target_kind="model", target_name="pgseed-chat-00", judge_model=None,
                                          criteria=None, total=1, created_by=ctx.owner["username"], worker=os.getpid())
        agent_store.update_eval_run(rid, status="completed")

    ctx.seed("eval runs", make_run)


# ------------------------------------------------------------------------------------------------------------------------------------------------ agents and skills

def _agents(ctx) -> None:
    from app.stores import agents as store
    ctx.seed("agents", lambda i: ctx.post("/api/agents", {"name": f"pgseed-agent-{i:02d}", "description": f"seeded {i}", "instructions": "be brief"}))
    name = "pgseed-agent-00"
    if not any(a["name"] == name for a in ctx.get("/api/agents").json()["items"]):
        return

    def edit(i: int) -> None:
        r = ctx.client.put(f"/api/agents/{name}", headers=ctx.OWNER, json={"description": f"edit {i}", "instructions": f"be brief {i}"})
        assert r.status_code == 200, r.text[:100]

    ctx.seed("agent versions", edit, CHILD)
    ctx.seed("agent runs", lambda i: _agent_run(store, name, i, ctx.owner["username"]), CHILD)
    ctx.seed("agent conversations", lambda i: store.create_conversation(name, f"pgseed conversation {i:02d}", ctx.owner["username"]), CHILD)
    for tail in ("conversations", "runs", "versions"):
        _bind(ctx, f"/api/agents/{{name}}/{tail}", "name", name)


def _agent_run(store, agent: str, i: int, username: str) -> None:
    rid = uuid.uuid4().hex[:12]
    store.create_run(rid, agent, 1, "api", f"pgseed question {i}", username, None)
    store.finish_run(rid, status="completed", output_text=f"answer {i}", duration_ms=10 + i)


SKILL_CODE = 'def add(a: int, b: int) -> int:\n    """Add two numbers."""\n    return a + b\n'


def _skills(ctx) -> None:
    ctx.seed("skills", lambda i: ctx.post("/api/skills", {"name": f"pgseed-skill-{i:02d}", "description": f"seeded {i}", "instructions": "i", "python_code": SKILL_CODE}))
    name = "pgseed-skill-00"

    def edit(i: int) -> None:
        r = ctx.client.put(f"/api/skills/{name}", headers=ctx.OWNER, json={"description": f"edit {i}", "instructions": f"i {i}", "python_code": SKILL_CODE})
        assert r.status_code == 200, r.text[:100]

    ctx.seed("skill versions", edit, CHILD)
    _bind(ctx, "/api/skills/{name}/versions", "name", name)


def _mcp(ctx) -> None:
    ctx.seed("mcp servers", lambda i: ctx.post("/api/mcp/servers", {"name": f"pgseed mcp {i:02d}", "transport": "http", "url": f"http://pgseed-mcp-{i:02d}.invalid/mcp", "auth_type": "none"}))


# ------------------------------------------------------------------------------------------------------------------------------------------------ gateway and playground

def _gateway(ctx) -> list[str]:
    from app.stores import ai as ai_store
    provider = ai_store.create_provider(name="pgseed provider", kind="ollama", config={}, secrets={})
    aliases: list[str] = []

    def model(i: int) -> None:
        alias = f"pgseed-chat-{i:02d}"
        ai_store.create_model(alias=alias, provider_id=provider["id"], upstream="llama3", kind="chat", created_by=ctx.owner["username"])
        aliases.append(alias)

    ctx.seed("gateway models", model)
    ctx.seed("gateway keys", lambda i: ctx.post("/api/gateway/keys", {"name": f"pgseed key {i:02d}", "models": []}))
    ctx.seed("gateway log", lambda i: ai_store.add_spend(request_id=f"pgseed-{i:03d}", model=aliases[i % max(1, len(aliases))] if aliases else "pgseed-chat-00", provider="ollama", key_id=None,
                                                         key_name=f"pgseed key {i % 4}", source="api", status="success" if i % 6 else "failure", prompt_tokens=10, completion_tokens=5,
                                                         total_tokens=15, cost=0.0, latency_ms=20 + i, error=None if i % 6 else "boom"), 60)
    return aliases


def _playground(ctx, aliases: list[str]) -> None:
    if not aliases:
        ctx.notes.append("ml seed: no gateway model, so no playground conversations")
        return
    ctx.seed("playground conversations", lambda i: ctx.post("/api/playground/conversations", {"title": f"pgseed chat {i:02d}", "config": {"panels": [{"model": aliases[0]}]}}))


# ------------------------------------------------------------------------------------------------------------------------------------------------ Vyx

def _sql(ctx, statement: str) -> None:
    r = ctx.client.post("/api/sql/execute", headers=ctx.OWNER, json={"statement": statement})
    assert r.status_code == 200, r.text[:100]


def _vyx(ctx) -> None:
    from app.stores import vyx as store
    _sql(ctx, "create schema if not exists pgml")
    for t in range(8):
        _sql(ctx, f"create or replace table pgml.t{t:02d} as select {t} as id, 'x' as txt")
    ctx.seed("vyx spaces", lambda i: ctx.post("/api/vyx/spaces", {"name": f"pgseed space {i:02d}", "engine": "duckdb", "tables": [["pgml", "t00"]]}))
    spaces = ctx.get("/api/vyx/spaces").json()["items"]
    space = next((s for s in spaces if s["name"] == "pgseed space 00"), None)
    if space is None:
        return
    sid = space["id"]
    ctx.seed("vyx benchmarks", lambda i: ctx.post(f"/api/vyx/spaces/{sid}/benchmarks", {"question": f"pgseed question {i:02d}", "sql": f"select {i} as v"}), CHILD)
    ctx.seed("vyx conversations", lambda i: store.create_conversation(sid, f"pgseed conversation {i:02d}", ctx.owner["username"]), CHILD)

    def bench_run(i: int) -> None:
        run = store.create_run(sid, f"Evaluation {i + 1}", 1, ctx.owner["username"])
        store.finish_run(run["id"], "completed")

    ctx.seed("vyx benchmark runs", bench_run, CHILD)
    for tail in ("conversations", "benchmark-runs", "benchmarks"):
        _bind(ctx, f"/api/vyx/spaces/{{space_id}}/{tail}", "space_id", sid)


# ------------------------------------------------------------------------------------------------------------------------------------------------ feature store

def _features(ctx) -> None:
    """One entity, view and service through the routes; the other 27 of each straight into the store: every route call re-applies the whole feature repository (about
    four seconds each), and the lists under test read the store."""
    from app.stores import ml as ml_store
    for s in range(8):
        _sql(ctx, f"create schema if not exists pgfeat{s}")
        _sql(ctx, f"create or replace table pgfeat{s}.src as select 1::bigint as id, 0.5::double as score, now()::timestamp as event_ts")
    ctx.post("/api/features/entities", {"name": "pgent00", "join_key": "id", "value_type": "INT64"})
    ctx.post("/api/features/views", {"name": "pgview00", "entity": "pgent00", "schema_name": "pgfeat0", "table": "src", "key_column": "id", "feature_columns": ["score"], "timestamp_column": "event_ts"})
    ctx.post("/api/features/services", {"name": "pgservice00", "features": [{"view": "pgview00", "features": ["score"]}]})
    who = ctx.owner["username"]
    ctx.seed("feature entities", lambda i: ml_store.put_entity(f"pgent{i + 1:02d}", "id", "INT64", f"seeded {i}", who), N - 1)
    ctx.seed("feature views", lambda i: ml_store.put_view({"name": f"pgview{i + 1:02d}", "entity": "pgent00", "key_column": "id", "engine": "duckdb", "schema_name": f"pgfeat{i % 8}",
                                                          "table_name": "src", "timestamp_column": "event_ts", "feature_columns": ["score"], "ttl_days": None, "online": True,
                                                          "description": f"seeded {i}", "tags": {}}), N - 1)
    ctx.seed("feature services", lambda i: ml_store.put_service(f"pgservice{i + 1:02d}", [{"view": "pgview00", "features": ["score"]}], f"seeded {i}", who), N - 1)


# ------------------------------------------------------------------------------------------------------------------------------------------------ AI governance

def _governance(ctx) -> None:
    from app.ai.governance import decisions, purge, templates
    ctx.seed("governance templates", lambda i: ctx.post("/api/ai-governance/templates", {"name": f"pgseed policy {i:02d}", "description": f"seeded {i}", "base": templates.OPEN_ID}))
    found = ctx.get("/api/ai-governance/templates").json()["items"]
    mine = next((t for t in found if t["name"] == "pgseed policy 00"), None)
    if mine is not None:
        tid = mine["id"]

        def edit(i: int) -> None:
            body = ctx.get(f"/api/ai-governance/templates/{tid}").json()["current"]["body"]
            body["retention"]["chat_days"] = 30 + i
            r = ctx.client.put(f"/api/ai-governance/templates/{tid}", headers=ctx.OWNER, json={"body": body, "note": f"edit {i}"})
            assert r.status_code == 200, r.text[:100]

        ctx.seed("governance template versions", edit, CHILD)
        _bind(ctx, "/api/ai-governance/templates/{template_id}/versions", "template_id", tid)
        agents = [a["name"] for a in ctx.get("/api/agents").json()["items"] if a["name"].startswith("pgseed-agent-")]
        ctx.seed("governance assignments", lambda i: ctx.client.put("/api/ai-governance/assignments", headers=ctx.OWNER,
                                                                    json={"scope_kind": "agent", "scope_id": agents[i], "template_id": tid}).raise_for_status(), min(len(agents), N))

    users = ["alice", "bob", "carol", "dave"]
    for i in range(36):
        blocked = i % 3 == 0
        decisions.record(decisions.Decision(decision="blocked" if blocked else "allowed", username=f"{users[i % 4]}@example.com", source=f"pgseed-{i % 5}", model="pgseed-chat-00",
                                            template_id=templates.OPEN_ID, template_name="Open (sandbox)", template_version=1, policy_source="workspace", reasons=["dlp_blocked"] if blocked else [],
                                            prompt_hash=f"{i:064x}", review=blocked, ts=(datetime.now(timezone.utc) - timedelta(seconds=40 - i)).isoformat(timespec="milliseconds")))
    decisions.drain(30)
    ctx.seed("retention runs", lambda i: purge.run_purge(True, trigger="manual", actor=ctx.owner, background=False), CHILD)


# ------------------------------------------------------------------------------------------------------------------------------------------------ AI protection

def _protection(ctx) -> None:
    from app.aiprotect import legal
    from app.stores import settings as settings_store
    users = [u for u in settings_store.list_principals("user") if u["id"] != ctx.owner["id"]]
    real = ctx.client.post("/api/ai-protection/legal-access", headers=ctx.OWNER,
                           json={"owner_id": ctx.alice["id"], "reason": "Court order 2026-314 requires the chat history of this employee", "ttl_minutes": 30})
    if real.status_code != 200:
        ctx.notes.append(f"ml seed: legal access grant -> {real.status_code} {real.text[:100]}")
        return
    gid = real.json()["id"]
    _bind(ctx, "/api/ai-protection/legal-access/{grant_id}/items", "grant_id", gid)
    ctx.query["/api/ai-protection/legal-access/{grant_id}/items"] = {"kind": "vyx-chat"}
    now = datetime.now(timezone.utc)

    def grant(i: int) -> None:  # the route allows five an hour: the rest are written the way the route writes them, with the audit row of the grant
        u = users[i % len(users)]
        made = (now - timedelta(minutes=i + 1)).isoformat(timespec="seconds")
        row_id = uuid.uuid4().hex[:12]
        with legal._tx() as c:  # noqa: SLF001
            c.execute("insert into legal_access (id, admin_id, admin_name, owner_id, owner_name, reason, created_at, expires_at, notify_owner) values (?,?,?,?,?,?,?,?,?)",
                      (row_id, ctx.owner["id"], ctx.owner["username"], u["id"], u["username"], f"Court order 2026-{i:03d} requires this person's history", made,
                       (now + timedelta(minutes=30)).isoformat(timespec="seconds"), 0))
            row = c.execute("select * from legal_access where id = ?", (row_id,)).fetchone()
        legal._audit(ctx.owner, "grant", row, ttl_minutes=30, notify_owner=False, expires_at=row["expires_at"])  # noqa: SLF001

    ctx.seed("legal access grants", grant)
    ctx.seed("legal access reads", lambda i: ctx.get(f"/api/ai-protection/legal-access/{gid}/items", kind="vyx-chat", limit=3).raise_for_status(), 6)
