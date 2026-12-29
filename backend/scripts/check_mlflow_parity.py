#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for MLflow tracking, tracing, the model registry and the feature store as people use them, with LAKEHOUSE_AUTH=enabled. Exits non-zero on a failure.

    cd backend && uv run python scripts/check_mlflow_parity.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME and a managed MLflow on a shifted port (LAKEHOUSE_PORT_OFFSET), so nothing of the
live launcher is touched. What is checked (who may do what per level is `check_ml_ownership.py`'s job; this file checks the behaviour behind the levels):

  client      the real `mlflow` Python client logs a run with params, step metrics, an artifact and a model, and an instrumented function with feedback, against the managed server;
              the API then shows all of it (run page, metric history, artifact listing and download, logged models, trace with its assessments)
  search      run filters (`metrics.rmse < 1 and params.lr = '0.1'`, LIKE, !=, attributes, tags), ordering and paging; a malformed filter or order is a 400 with a reason
  lifecycle   deleting and restoring an experiment or a run twice answers the same both times; a deleted experiment leaves the default list and shows under `view=deleted`;
              a trace deleted twice reports 0 the second time; a name used by a deleted experiment is a 409 with a reason
  levels      CAN_READ reads only, CAN_EDIT edits runs and tags, CAN_MANAGE deletes and shares; a person with no entry gets 404, never 403, on an experiment and its runs
  sharing     a list that names a person twice, an unknown level or an unknown person is a 422 and changes nothing
  registry    create, version from a run, alias (set twice), stage, tags, rename, delete; a reserved tag key, a missing version and a bad stage are refused with a reason
  down        MLflow that stops answering in the middle of a request, or cannot start, is a 503 with a plain message on the tracking, artifact and registry routes, never a 500;
              the status route keeps answering
  features    a lookup through the feature server that is not running is a 409 that says so
  evals       a malformed import is a 400 that names the format problem
"""
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from unittest import mock

HOME = tempfile.mkdtemp(prefix="lh-mlparity-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["MLFLOW_HTTP_REQUEST_MAX_RETRIES"] = "0"  # a dead server fails at once instead of after the client's backoff
os.environ["MLFLOW_HTTP_REQUEST_TIMEOUT"] = "10"


def _free_offset() -> int:
    import socket
    for offset in range(9017, 10900, 13):
        busy = False
        for base in (5010, 5100, 5199):
            with socket.socket() as s:
                busy = busy or s.connect_ex(("127.0.0.1", base + offset)) == 0
        if not busy:
            return offset
    raise SystemExit("no free port offset for the sandbox's MLflow")


os.environ["LAKEHOUSE_PORT_OFFSET"] = str(_free_offset())
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.ops import limits as rate_limits  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []
client = TestClient(app)
GET, POST, PUT, PATCH, DELETE = "GET", "POST", "PUT", "PATCH", "DELETE"
H: dict[str, dict[str, str]] = {}
PID: dict[str, str] = {}
ST: dict[str, Any] = {}


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def R(who: str, method: str, path: str, **kw):
    return client.request(method, path, headers=H[who], **kw)


def why(r) -> str:
    return f"{r.request.method} {r.request.url.path} -> {r.status_code} {r.text[:200]}"


def person(username: str, role: str) -> None:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", f"{username}@example.com", username, [role_id], [])
    H[username] = {"Authorization": f"Bearer {settings_store.create_token(p['id'], creator=p, comment='mlflow parity', lifetime_days=1, all_permissions=True, allow_admin=False)[1]}"}
    PID[username] = p["id"]


def setup() -> bool:
    owner = settings_store.owner()
    settings_store.update_token_policy({"allow_admin_scopes": True})
    H["owner"] = {"Authorization": f"Bearer {settings_store.create_token(owner['id'], creator=owner, comment='mlflow parity', lifetime_days=1, all_permissions=True, allow_admin=True)[1]}"}
    PID["owner"] = owner["id"]
    for name, role in (("alice", "Editor"), ("bob", "Analyst"), ("carol", "Analyst")):
        person(name, role)
    rate_limits.save({"enabled": False})
    from app.ml import tracking
    error: Exception | None = None
    for _ in range(25):
        try:
            tracking.ensure_server()
            return True
        except Exception as e:  # noqa: BLE001 - retried while the server boots; the last reason is printed
            error = e
            time.sleep(3)
    print(f"skip  everything: the sandbox's MLflow did not start on port {tracking.MLFLOW_PORT}: {error}")
    return False


def share(owner: str, exp_id: str, entries: list[dict[str, str]]):
    return R(owner, PUT, f"/api/ml-permissions/experiment/{exp_id}", json={"entries": entries})


def entry(who: str, level: str) -> dict[str, str]:
    return {"principal_kind": "user", "principal_id": PID[who], "level": level}


def names(r) -> list[str]:
    return [x["name"] for x in r.json()["items"]] if r.status_code == 200 else [why(r)]


def scenario_client() -> None:
    print("\n-- the real mlflow client against the managed server")
    import mlflow
    import mlflow.pyfunc
    from app.ml import tracking
    mlflow.set_tracking_uri(tracking.MLFLOW_URI)
    mlflow.set_registry_uri(tracking.MLFLOW_URI)
    r = R("alice", POST, "/api/experiments", json={"name": "parity/main", "type": "machine_learning"})
    check("client: alice creates the experiment through the API", r.status_code == 201, why(r))
    eid = r.json()["experiment_id"]
    ST["exp"] = eid

    class Echo(mlflow.pyfunc.PythonModel):
        def predict(self, context, model_input, params=None):
            return model_input

    run_ids = []
    for i, (lr, base) in enumerate((("0.1", 0.5), ("0.1", 1.5), ("0.2", 0.3))):
        with mlflow.start_run(experiment_id=eid, run_name=f"run{i}") as run:
            mlflow.log_params({"lr": lr, "depth": str(i)})
            for step in range(4):
                mlflow.log_metric("rmse", base + 0.1 * (3 - step), step=step)
            mlflow.log_metric("r2", 0.9 - 0.1 * i)
            mlflow.set_tag("team", "ml")
            mlflow.log_text("hello", "sub/a.txt")
            if i == 0:
                mlflow.pyfunc.log_model(name="model", python_model=Echo())
            run_ids.append(run.info.run_id)
    ST["runs"] = run_ids
    r0 = run_ids[0]
    r = R("alice", GET, f"/api/experiments/runs/{r0}")
    body = r.json() if r.status_code == 200 else {}
    check("client: the run shows its params, last metric values and tag", r.status_code == 200 and body["params"] == {"lr": "0.1", "depth": "0"} and body["metrics"]["rmse"] == 0.5 and body["tags"].get("team") == "ml", why(r))
    r = R("alice", GET, f"/api/experiments/runs/{r0}/metrics", params={"keys": "rmse"})
    check("client: metric history keeps every step in order", r.status_code == 200 and [p["step"] for p in r.json()["rmse"]] == [0, 1, 2, 3] and r.json()["rmse"][0]["value"] == 0.8, why(r))
    r = R("alice", GET, f"/api/experiments/runs/{r0}/artifacts", params={"path": "sub"})
    check("client: the artifact is listed", r.status_code == 200 and [i["name"] for i in r.json()["items"]] == ["a.txt"], why(r))
    r = R("alice", GET, f"/api/experiments/runs/{r0}/artifact", params={"path": "sub/a.txt"})
    check("client: the artifact downloads as text", r.status_code == 200 and r.text == "hello" and r.headers["content-type"].startswith("text/plain"), why(r))
    r = R("alice", GET, f"/api/experiments/runs/{r0}/artifact", params={"path": "sub/missing.txt"})
    check("client: a missing artifact is a 404 that names the file and not the storage path", r.status_code == 404 and "sub/missing.txt" in r.text and f"{eid}/{r0}" not in r.text, why(r))
    r = R("alice", GET, f"/api/experiments/runs/{r0}/artifact", params={"path": "../x"})
    check("client: a path that climbs out of the run is a 400", r.status_code == 400, why(r))
    r = R("alice", GET, f"/api/experiments/{eid}/models")
    models = r.json().get("items", []) if r.status_code == 200 else []
    check("client: the logged model is listed for the experiment", len(models) == 1 and models[0]["run_id"] == r0, why(r))
    ST["model_run"] = r0


def scenario_search() -> None:
    print("\n-- run search")
    eid = ST["exp"]

    def runs(**p):
        return names(R("alice", GET, f"/api/experiments/{eid}/runs", params=p))

    cases = {
        "metrics.rmse < 1 and params.lr = '0.1'": ["run0"],
        "metrics.rmse < 1": ["run2", "run0"],
        "params.lr != '0.1'": ["run2"],
        "params.lr LIKE '0.%'": ["run2", "run1", "run0"],
        "metrics.r2 >= 0.8 AND metrics.rmse > 0.1": ["run1", "run0"],
        "attributes.run_name = 'run1'": ["run1"],
        "tags.team = 'ml' and params.depth = '2'": ["run2"],
        "metrics.nope = 1": [],
    }
    for f, want in cases.items():
        got = runs(filter=f)
        check(f"search: {f}", sorted(got) == sorted(want), f"got {got}")
    check("search: order by metrics.rmse ASC", runs(order_by="metrics.rmse ASC") == ["run2", "run0", "run1"], str(runs(order_by="metrics.rmse ASC")))
    check("search: limit pages", len(runs(limit=2)) == 2)
    for label, params in (("a filter that is not a filter", {"filter": "garbage (("}), ("an unquoted parameter value", {"filter": "params.lr = 0.1"}), ("an order key that does not exist", {"order_by": "bogus"})):
        r = R("alice", GET, f"/api/experiments/{eid}/runs", params=params)
        check(f"search: {label} is a 400 with a reason", r.status_code == 400 and bool(r.json().get("detail")), why(r))
    r = R("alice", GET, "/api/experiments/runs/compare", params={"ids": ",".join(ST["runs"])})
    check("search: comparing three runs returns them with metric history", r.status_code == 200 and len(r.json()["runs"]) == 3 and "metric_history" in r.json(), why(r))
    r = R("alice", GET, "/api/experiments/runs/compare", params={"ids": ST["runs"][0] + ",doesnotexist"})
    check("search: comparing with a missing run is a 404", r.status_code == 404, why(r))


def scenario_lifecycle() -> None:
    print("\n-- delete and restore twice")
    eid, run = ST["exp"], ST["runs"][2]
    for label, path, method, want in (("run delete", "/api/experiments/runs/delete", POST, 200), ("run restore", "/api/experiments/runs/restore", POST, 200)):
        codes = [R("alice", method, path, json={"run_ids": [run]}).status_code for _ in range(2)]
        check(f"lifecycle: {label} answers {want} both times", codes == [want, want], str(codes))
    r = R("alice", POST, "/api/experiments", json={"name": "parity/gone"})
    gone = r.json()["experiment_id"]
    codes = [R("alice", DELETE, f"/api/experiments/{gone}").status_code for _ in range(2)]
    check("lifecycle: deleting an experiment twice answers 204 both times", codes == [204, 204], str(codes))
    check("lifecycle: a deleted experiment leaves the default list", "parity/gone" not in names(R("alice", GET, "/api/experiments")))
    check("lifecycle: it shows under view=deleted", "parity/gone" in names(R("alice", GET, "/api/experiments", params={"view": "deleted"})))
    r = R("alice", POST, "/api/experiments", json={"name": "parity/gone"})
    check("lifecycle: its name cannot be reused while it is deleted (409 with a reason)", r.status_code == 409 and "already exists" in r.text, why(r))
    codes = [R("alice", POST, f"/api/experiments/{gone}/restore").status_code for _ in range(2)]
    check("lifecycle: restoring twice answers 200 both times", codes == [200, 200], str(codes))
    check("lifecycle: the restored experiment is back in the list", "parity/gone" in names(R("alice", GET, "/api/experiments")))
    check("lifecycle: search narrows the experiment list by name", names(R("alice", GET, "/api/experiments", params={"search": "parity/go"})) == ["parity/gone"])
    R("alice", DELETE, f"/api/experiments/{gone}")
    r = R("alice", GET, "/api/experiments/999999")
    check("lifecycle: an experiment that does not exist is a 404", r.status_code == 404, why(r))
    r = R("alice", PATCH, f"/api/experiments/{eid}", json={"name": "parity/main-renamed"})
    check("lifecycle: renaming an experiment works", r.status_code == 200 and r.json()["name"] == "parity/main-renamed", why(r))
    r = R("alice", PATCH, f"/api/experiments/{eid}", json={"name": "parity/main"})
    check("lifecycle: and back", r.status_code == 200, why(r))


def scenario_levels() -> None:
    print("\n-- levels and sharing")
    eid, run = ST["exp"], ST["runs"][0]
    probes = {
        "read": lambda who: R(who, GET, f"/api/experiments/runs/{run}").status_code,
        "edit": lambda who: R(who, PUT, f"/api/experiments/runs/{run}/tags", json={"key": "by", "value": who}).status_code,
        "manage": lambda who: R(who, GET, f"/api/ml-permissions/experiment/{eid}").status_code,
    }
    check("levels: bob with no entry gets 404 on the experiment, its runs and its runs list",
          [R("bob", GET, f"/api/experiments/{eid}").status_code, R("bob", GET, f"/api/experiments/{eid}/runs").status_code, probes["read"]("bob")] == [404, 404, 404])
    check("levels: the experiment is not in bob's list", "parity/main" not in names(R("bob", GET, "/api/experiments")))
    r = share("alice", eid, [entry("bob", "CAN_READ")])
    check("levels: alice shares with bob as CAN_READ", r.status_code == 200, why(r))
    check("levels: CAN_READ reads", probes["read"]("bob") == 200 and "parity/main" in names(R("bob", GET, "/api/experiments")))
    check("levels: CAN_READ cannot edit a run (403)", probes["edit"]("bob") == 403)
    check("levels: CAN_READ cannot delete a run (403)", R("bob", POST, "/api/experiments/runs/delete", json={"run_ids": [run]}).status_code == 403)
    share("alice", eid, [entry("bob", "CAN_EDIT")])
    check("levels: CAN_EDIT edits run tags", probes["edit"]("bob") == 200)
    check("levels: CAN_EDIT cannot delete the experiment (403)", R("bob", DELETE, f"/api/experiments/{eid}").status_code == 403)
    check("levels: CAN_EDIT cannot change who has access (403)", share("bob", eid, [entry("bob", "CAN_MANAGE")]).status_code == 403)
    share("alice", eid, [entry("bob", "CAN_MANAGE")])
    r = share("bob", eid, [entry("bob", "CAN_MANAGE"), entry("carol", "CAN_READ")])
    check("levels: CAN_MANAGE shares with others", r.status_code == 200 and len(r.json()["entries"]) == 2, why(r))
    check("levels: carol reads through that grant", R("carol", GET, f"/api/experiments/runs/{run}").status_code == 200)
    before = R("alice", GET, f"/api/ml-permissions/experiment/{eid}").json()["entries"]
    for label, entries in (("a person listed twice", [entry("carol", "CAN_READ"), entry("carol", "CAN_EDIT")]), ("an unknown level", [entry("carol", "CAN_FLY")]),
                           ("an unknown person", [{"principal_kind": "user", "principal_id": "nobody", "level": "CAN_READ"}])):
        r = share("alice", eid, entries)
        check(f"sharing: {label} is refused (422, or 404 for the person)", r.status_code == (404 if "person" in label and "twice" not in label else 422), why(r))
    check("sharing: and those refusals changed nothing", R("alice", GET, f"/api/ml-permissions/experiment/{eid}").json()["entries"] == before)
    check("sharing: a read-only person cannot see the list of an experiment they cannot read (404 or 403)", R("bob", GET, "/api/ml-permissions/experiment/999999").status_code in (403, 404))
    share("alice", eid, [])


def scenario_traces() -> None:
    print("\n-- traces and assessments")
    import mlflow
    from mlflow.entities import AssessmentSource, AssessmentSourceType
    eid = ST["exp"]
    mlflow.set_experiment(experiment_id=eid)

    @mlflow.trace(name="outer")
    def outer(x: int) -> int:
        return inner(x) + 1

    @mlflow.trace
    def inner(x: int) -> int:
        return x * 2

    @mlflow.trace(name="broken")
    def broken() -> None:
        raise ValueError("boom")

    outer(1)
    try:
        broken()
    except ValueError:
        pass
    mlflow.flush_trace_async_logging()
    bad_id = mlflow.get_last_active_trace_id()
    mlflow.log_feedback(trace_id=bad_id, name="quality", value=0.5, source=AssessmentSource(source_type=AssessmentSourceType.HUMAN, source_id="reviewer@example.com"), rationale="meh")
    mlflow.log_expectation(trace_id=bad_id, name="answer", value="42")
    r = R("alice", GET, f"/api/experiments/{eid}/traces")
    rows = r.json().get("items", []) if r.status_code == 200 else []
    check("traces: both traces are listed with their names and states", {(t["name"], t["state"]) for t in rows} == {("outer", "OK"), ("broken", "ERROR")}, why(r))
    r = R("alice", GET, f"/api/experiments/{eid}/traces", params={"state": "ERROR"})
    check("traces: the state filter narrows the list", [t["name"] for t in r.json().get("items", [])] == ["broken"], why(r))
    r = R("alice", GET, f"/api/experiments/traces/{bad_id}")
    body = r.json() if r.status_code == 200 else {}
    got = {a["name"]: a for a in body.get("assessments", [])}
    check("traces: the trace shows its spans and its error", r.status_code == 200 and body["spans"][0]["status"] == "ERROR" and "boom" in (body["spans"][0]["status_message"] or ""), why(r))
    check("traces: the feedback is shown with value, rationale and who gave it", got.get("quality", {}).get("value") == 0.5 and got["quality"]["rationale"] == "meh" and got["quality"]["kind"] == "feedback"
          and got["quality"]["source_id"] == "reviewer@example.com", str(got))
    check("traces: the expectation is shown as an expectation", got.get("answer", {}).get("kind") == "expectation" and got["answer"]["value"] == "42", str(got))
    check("traces: bob (no entry) cannot list or open them", R("bob", GET, f"/api/experiments/{eid}/traces").status_code == 404 and R("bob", GET, f"/api/experiments/traces/{bad_id}").status_code == 404)
    r = R("alice", POST, f"/api/experiments/{eid}/traces/delete", json={"trace_ids": [bad_id]})
    again = R("alice", POST, f"/api/experiments/{eid}/traces/delete", json={"trace_ids": [bad_id]})
    check("traces: deleting twice reports 1 and then 0", (r.json().get("deleted"), again.json().get("deleted")) == (1, 0), f"{why(r)} / {why(again)}")
    other = R("alice", POST, "/api/experiments", json={"name": "parity/other"}).json()["experiment_id"]
    kept = next(t["trace_id"] for t in rows if t["name"] == "outer")
    r = R("alice", POST, f"/api/experiments/{other}/traces/delete", json={"trace_ids": [kept]})
    check("traces: a trace of another experiment is not deleted through this one", r.status_code == 200 and r.json()["deleted"] == 0 and R("alice", GET, f"/api/experiments/traces/{kept}").status_code == 200, why(r))


def scenario_registry() -> None:
    print("\n-- model registry")
    run = ST["model_run"]
    name = "parity-model"
    r = R("alice", POST, "/api/models", json={"name": name, "description": "d", "tags": {"team": "ml"}})
    check("registry: alice creates a model", r.status_code == 201, why(r))
    check("registry: the same name again is a 409", R("alice", POST, "/api/models", json={"name": name}).status_code == 409)
    r = R("alice", POST, f"/api/models/{name}/versions", json={"run_id": run})
    check("registry: a version is registered from the run that logged the model", r.status_code == 201 and r.json()["version"] == "1", why(r))
    r = R("alice", POST, f"/api/models/{name}/versions", json={"run_id": ST["runs"][1]})
    check("registry: a run with no logged model is a 400 with a reason", r.status_code == 400 and "no logged model" in r.text, why(r))
    codes = [R("alice", PUT, f"/api/models/{name}/aliases/champion", json={"version": "1"}).status_code for _ in range(2)]
    check("registry: setting an alias twice answers 200 both times", codes == [200, 200], str(codes))
    check("registry: an alias on a missing version is a 404", R("alice", PUT, f"/api/models/{name}/aliases/ghost", json={"version": "99"}).status_code == 404)
    check("registry: a reserved alias is a 400", R("alice", PUT, f"/api/models/{name}/aliases/v1", json={"version": "1"}).status_code == 400)
    r = R("alice", POST, f"/api/models/{name}/versions/1/stage", json={"stage": "Staging"})
    check("registry: stage moves to Staging", r.status_code == 200 and r.json()["stage"] == "Staging", why(r))
    check("registry: a stage that does not exist is a 422", R("alice", POST, f"/api/models/{name}/versions/1/stage", json={"stage": "Bogus"}).status_code == 422)
    check("registry: a reserved tag key is a 422", R("alice", PUT, f"/api/models/{name}/tags", json={"key": "mlflow.x", "value": "1"}).status_code == 422)
    check("registry: a model tag is saved", R("alice", PUT, f"/api/models/{name}/tags", json={"key": "stage_note", "value": "ok"}).status_code == 200
          and R("alice", GET, f"/api/models/{name}").json()["tags"].get("stage_note") == "ok")
    check("registry: bob cannot see it (404) and it is not in his list", R("bob", GET, f"/api/models/{name}").status_code == 404 and name not in names(R("bob", GET, "/api/models")))
    check("registry: search by name finds it and a miss finds nothing", names(R("alice", GET, "/api/models", params={"search": "parity-mod"})) == [name] and names(R("alice", GET, "/api/models", params={"search": "zzz"})) == [])
    r = R("alice", PATCH, f"/api/models/{name}", json={"name": "parity-model-2"})
    check("registry: rename", r.status_code == 200 and R("alice", GET, "/api/models/parity-model-2/versions/1").status_code == 200 and R("alice", GET, f"/api/models/{name}").status_code == 404, why(r))
    codes = [R("alice", DELETE, "/api/models/parity-model-2").status_code for _ in range(2)]
    check("registry: delete answers 204 and then 404", codes == [204, 404], str(codes))


def scenario_down() -> None:
    print("\n-- MLflow down")
    from app.ml import tracking
    from app.ml.procs import ProcessError
    from app.routers import experiments
    eid, run = ST["exp"], ST["runs"][0]
    with mock.patch.object(tracking, "ensure_server", side_effect=ProcessError("MLflow did not start: the port is in use. The details are in the MLflow log of this environment.")):
        for label, method, path in (("experiments", GET, "/api/experiments"), ("runs", GET, f"/api/experiments/{eid}/runs"), ("models", GET, "/api/models"), ("traces", GET, f"/api/experiments/{eid}/traces"),
                                    ("create", POST, "/api/experiments")):
            r = R("alice", method, path, **({"json": {"name": "parity/down"}} if method == POST else {}))
            check(f"down: {label} cannot start MLflow: 503 with the reason", r.status_code == 503 and "did not start" in r.text, why(r))
        r = R("alice", GET, "/api/experiments/server")
        check("down: the status route still answers", r.status_code == 200 and "running" in r.json(), why(r))
        r = R("alice", GET, "/api/experiments/runs/compare", params={"ids": run})
        check("down: compare is a 503, not a 500", r.status_code == 503, why(r))
    dead = f"http://127.0.0.1:{_dead_port()}"
    with mock.patch.object(tracking, "ensure_server", lambda: None), mock.patch.object(tracking, "MLFLOW_URI", dead):
        for label, method, path in (("experiments", GET, "/api/experiments"), ("models", GET, "/api/models"), ("traces", GET, f"/api/experiments/{eid}/traces"), ("run", GET, f"/api/experiments/runs/{run}")):
            r = R("alice", method, path)
            check(f"down: {label} while MLflow stops answering mid-request: 503 with a plain message", r.status_code == 503 and "not answering" in r.text and "Traceback" not in r.text, why(r))
    client_ok = tracking.client()
    with mock.patch.object(experiments.tracking, "client", lambda: client_ok), mock.patch.object(experiments, "MLFLOW_URI", dead):
        r = R("alice", GET, f"/api/experiments/runs/{run}/artifact", params={"path": "sub/a.txt"})
        check("down: an artifact read while MLflow is gone is a 503", r.status_code == 503 and "not answering" in r.text, why(r))
        r = R("alice", GET, f"/api/experiments/{eid}/metric-history", params={"run_ids": run, "keys": "rmse"})
        check("down: metric history while MLflow is gone is a 503", r.status_code == 503, why(r))
    check("down: and everything works again afterwards", R("alice", GET, "/api/experiments").status_code == 200 and R("alice", GET, f"/api/experiments/runs/{run}/artifact", params={"path": "sub/a.txt"}).text == "hello")


def _dead_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def scenario_features_evals() -> None:
    print("\n-- feature server and evaluation imports")
    from app.auth import data_access
    data_access.set_mode("open")
    for statement in ("create schema if not exists mlparity", "create or replace table mlparity.fv_src as select 1::bigint as id, 0.5::double as score, now()::timestamp as event_ts"):
        r = R("owner", POST, "/api/sql/execute", json={"statement": statement})
        assert r.status_code == 200, why(r)
    r = R("alice", POST, "/api/features/entities", json={"name": "parityent", "join_key": "id", "value_type": "INT64"})
    check("features: alice creates an entity", r.status_code == 201, why(r))
    r = R("alice", POST, "/api/features/views", json={"name": "parityview", "entity": "parityent", "schema_name": "mlparity", "table": "fv_src", "key_column": "id", "feature_columns": ["score"],
                                                      "timestamp_column": "event_ts"})
    check("features: alice creates a view", r.status_code == 201, why(r))
    r = R("alice", POST, "/api/features/online", json={"features": ["parityview:score"], "entities": [{"id": 1}], "via": "server"})
    check("features: a lookup through the feature server that is not running is a 409 that says so", r.status_code == 409 and "not running" in r.text, why(r))
    r = R("alice", POST, "/api/features/online", json={"features": ["nope:score"], "entities": [{"id": 1}]})
    check("features: an unknown view is a 400", r.status_code == 400, why(r))
    check("features: bob cannot see the view (404)", R("bob", GET, "/api/features/views/parityview").status_code == 404)
    for label, body in (("a JSON value that is not a list of objects", {"name": "bad1", "format": "json", "content": "[1, 2]"}), ("JSON that does not parse", {"name": "bad2", "format": "json", "content": "[{"}),
                        ("a CSV without an input column", {"name": "bad3", "format": "csv", "content": "question,answer\nq,a\n"})):
        r = R("alice", POST, "/api/evals/sets/import", json=body)
        check(f"evals: {label} is a 400 about the file", r.status_code == 400 and "Could not read" in r.text and "subscriptable" not in r.text, why(r))
    r = R("alice", POST, "/api/evals/sets/import", json={"name": "parity-set", "format": "csv", "content": "input,expected\nq1,a1\nq2,a2\n"})
    check("evals: a valid CSV imports two rows", r.status_code == 201 and len(r.json()["rows"]) == 2, why(r))
    check("evals: the same name again is a 409", R("alice", POST, "/api/evals/sets/import", json={"name": "parity-set", "format": "csv", "content": "input\nq\n"}).status_code == 409)
    check("evals: bob cannot see the set", R("bob", GET, f"/api/evals/sets/{r.json()['id']}").status_code == 404)


def main() -> int:
    if not setup():
        return 1
    for scenario in (scenario_client, scenario_search, scenario_lifecycle, scenario_levels, scenario_traces, scenario_registry, scenario_down, scenario_features_evals):
        scenario()
    return 1 if failures else 0


if __name__ == "__main__":
    started = time.time()
    code = main()
    print(f"\n{len(failures)} failed in {time.time() - started:.0f}s" if failures else f"\nall checks passed in {time.time() - started:.0f}s")
    sys.stdout.flush()
    shutil.rmtree(HOME, ignore_errors=True)
    os._exit(code)
