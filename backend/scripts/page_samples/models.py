# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Local ML and AI objects for dynamic page checks in a fresh workspace."""
import os


def _registry(owner: str) -> dict[str, list[str]]:
    import numpy as np
    from mlflow import MlflowClient
    from mlflow.entities import LoggedModelOutput
    from mlflow.sklearn import save_model
    from sklearn.linear_model import LinearRegression

    from app.ml import ML_DIR
    from app.routers.serving import _next_port
    from app.stores import ml

    # The API owns its tracking server. Populate its SQLite store and artifact tree
    # directly so the seed process neither launches a server nor needs its token.
    uri = f"sqlite:///{ML_DIR / 'mlflow.db'}"
    client = MlflowClient(tracking_uri=uri, registry_uri=uri)
    experiment = client.create_experiment("Order totals", artifact_location="mlflow-artifacts:/page-orders",
                                          tags={"lakehouse.owner": owner, "lakehouse.experiment_type": "machine_learning"})
    run = client.create_run(experiment, run_name="Linear baseline", tags={"mlflow.user": owner, "lakehouse.task": "regression"})
    rid = run.info.run_id
    name = "order-total"
    logged = client.create_logged_model(experiment, name=name, source_run_id=rid)
    model = LinearRegression().fit([[1], [2], [3]], [10, 20, 30])
    path = ML_DIR / "artifacts" / logged.artifact_location.removeprefix("mlflow-artifacts:/")
    save_model(model, str(path), pip_requirements=["scikit-learn"], input_example=np.array([[2.0]]))
    client.finalize_logged_model(logged.model_id, "READY")
    client.log_outputs(rid, [LoggedModelOutput(model_id=logged.model_id, step=0)])
    client.set_terminated(rid)
    client.create_registered_model(name, tags={"lakehouse.owner": owner})
    version = str(client.create_model_version(name, source=logged.artifact_location, run_id=rid, model_id=logged.model_id,
                                              tags={"lakehouse.created_by": owner}).version)
    endpoint = ml.create_endpoint(name="order-estimator", model_name=name, ref_type="version", ref=version, port=_next_port(),
                                  description="Estimate order totals", created_by=owner, tags={}, workers=1, scale_to_zero=False,
                                  idle_minutes=15, task="Regression")
    ml.set_owner("experiment", experiment, owner)
    ml.set_owner("registered-model", name, owner)
    ml.set_owner("serving-endpoint", endpoint["name"], owner)
    return {
        "/experiments/[id]": [experiment],
        "/experiments/[id]/runs/[runId]": [experiment, rid],
        "/models/[name]": [name],
        "/models/[name]/versions/[version]": [name, version],
        "/serving/[name]": [endpoint["name"]],
        "/serving/[name]/edit": [endpoint["name"]],
    }


def _warehouse(owner: str) -> dict[str, list[str]]:
    from app.engines import get_engine
    from app.stores import ml, vyx

    engine = get_engine("duckdb")
    engine.execute("create schema page_orders")
    engine.execute("create table page_orders.orders as select 1::bigint as order_id, 2::bigint as quantity, now()::timestamp as event_ts")
    ml.put_entity("page_order", "order_id", "INT64", "Order", owner)
    view = "order_quantities"
    ml.put_view({"name": view, "entity": "page_order", "key_column": "order_id", "engine": "duckdb", "schema_name": "page_orders",
                 "table_name": "orders", "timestamp_column": "event_ts", "feature_columns": ["quantity"], "ttl_days": None,
                 "online": False, "description": "Items per order", "tags": {}})
    ml.set_owner("feature-view", view, owner)
    space = vyx.create_space(name="Order analysis", description="Order quantities", engine="duckdb", tables=[["page_orders", "orders"]],
                             instructions="", sample_questions=["How many items were ordered?"], example_sqls=[], model=None,
                             allow_writes=False, summarize=False, row_limit=100, owner=owner)
    return {
        "/features/views/[name]": [view],
        "/vyx/[id]": [space["id"]],
        "/vyx/[id]/benchmarks": [space["id"]],
        "/vyx/[id]/monitoring": [space["id"]],
    }


def _gateway(owner: str) -> dict[str, list[str]]:
    from app.agents import skills
    from app.agents.db import now_iso
    from app.routers.agents import DraftIn
    from app.stores import agents, ai, environments, mcp, ml, vector
    from app.vector import index

    provider = ai.create_provider(name="Local models", kind="ollama", config={}, secrets={})
    ai.update_provider(provider["id"], enabled=False)
    chat = ai.create_model(alias="order-chat", provider_id=provider["id"], upstream="llama3", kind="chat", created_by=owner)
    embed = ai.create_model(alias="order-embeddings", provider_id=provider["id"], upstream="nomic-embed-text", kind="embedding", created_by=owner)
    ml.set_owner("gateway-endpoint", chat["alias"], owner)
    ml.set_owner("gateway-endpoint", embed["alias"], owner)

    # An empty documents index needs its Lance table, but no embed request.
    search = vector.create_index(name="order_notes", description="Order notes", source={"kind": "documents", "metadata_columns": []},
                                 embedding={"source": "gateway", "model": embed["alias"]}, dimension=768, hybrid=True,
                                 chunk_size=800, chunk_overlap=100, created_by=owner)
    index._lance().create_table(search["name"], schema=index._schema(search["dimension"], []))
    vector.update_index(search["name"], status="ready")
    ml.set_owner("vector-index", search["name"], owner)
    port = environments.get_env("dev")["instance_port"]
    server = mcp.create_server(name="Order tools", description="", transport="http", url=f"http://127.0.0.1:{port}/mcp", command=None,
                               args=[], env={}, auth_type="none", auth_header_name=None, auth_value="", enabled=False)
    ml.set_owner("mcp-server", server["id"], owner)
    skill = skills.create("order-summary", {"description": "Summarize an order", "instructions": "Report the quantity first."}, owner)
    ml.set_owner("skill", skill["name"], owner)
    config = DraftIn.model_validate({"model": chat["alias"], "instructions": "Answer questions about orders.",
                                     "tools": {"skills": [{"name": skill["name"]}]}})
    agent = agents.create_agent("order-assistant", config.model_dump(by_alias=True), owner)
    ml.set_owner("agent", agent["name"], owner)
    dataset = agents.create_set("Order questions", "", [{"input": "How many items are in two pairs?", "expected": "4"}])
    ml.set_owner("eval-set", dataset["id"], owner)
    run = agents.create_eval_run(name="Order questions", set_id=dataset["id"], set_name=dataset["name"], target_kind="model",
                                 target_name=chat["alias"], judge_model=None, criteria=None, total=len(dataset["rows"]),
                                 created_by=owner, worker=os.getpid())
    agents.update_eval_run(run, status="stopped", finished_at=now_iso())
    return {
        "/ai-gateway/[name]": [chat["alias"]],
        "/ai-gateway/agents/[name]": [agent["name"]],
        "/ai-gateway/evals/sets/[id]": [dataset["id"]],
        "/ai-gateway/evals/runs/[id]": [run],
        "/ai-gateway/mcps/[id]": [server["id"]],
        "/ai-gateway/skills/[name]": [skill["name"]],
        "/compute/ai-search/[name]": [search["name"]],
    }


def seed() -> dict[str, list[str]]:
    from app.stores import settings

    owner = settings.owner()["username"]
    return {**_registry(owner), **_warehouse(owner), **_gateway(owner)}
