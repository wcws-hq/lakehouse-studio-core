#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the authenticated MLflow tracking endpoint, with LAKEHOUSE_AUTH=enabled. Exits non-zero on a failure.

    cd backend && uv run python scripts/check_mlflow_auth.py

Runs the real app on a real HTTP port (uvicorn in a thread of this process) against a throwaway LAKEHOUSE_HOME and a managed MLflow on a shifted port, so nothing of the live
launcher is touched. The real `mlflow` client runs in child processes with `MLFLOW_TRACKING_URI` (the workspace address) and `MLFLOW_TRACKING_TOKEN` (an API token), as a
person's code would. What is checked:

  flow        an Editor logs params, step metrics, an artifact, a model, a registered model and a trace, searches, loads the model and deletes a run; everything works, the
              experiment and the model belong to their creator (CAN_MANAGE) and carry the lakehouse.owner tag
  private     a person with no access reads, searches, lists and changes nothing of it (404 like a missing object), searches leave it out, paging stays exact
  levels      CAN_READ reads and cannot write (403), CAN_EDIT writes runs, tags and artifacts and cannot delete the experiment, CAN_MANAGE deletes it; a model needs CAN_EDIT to
              change, CAN_MANAGE_STAGING_VERSIONS for stages and CAN_MANAGE to delete; a Viewer role cannot write even with a grant; an administrator reaches everything
  credentials anonymous 401, a forged token, a revoked token, the token of an inactive person and a token whose scopes do not cover the call are refused; a read-only scope
              searches but cannot create
  raw port    the MLflow server itself refuses an anonymous call, a person's token, Basic credentials and a forged proxy header; only the platform's credential opens it
  hostile     dot segments (also encoded twice), empty segments, backslashes, NUL, huge or zero-padded ids, camelCase and repeated spellings of a field, body against query,
              forged headers, reserved tags and names, custom artifact locations, a model version from a run the caller cannot read
  tables      every route of the gateway needs the token scope its table says; every endpoint of the installed MLflow is served or deliberately not served
"""
import atexit
import http.client
import json
import os
import re
import random
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.parse import quote

HOME = tempfile.mkdtemp(prefix="lh-mlauth-")
atexit.register(shutil.rmtree, HOME, True)
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR", "LAKEHOUSE_IDENTITY_DB",
             "LAKEHOUSE_ORIGINS", "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "MLFLOW_TRACKING_URI", "MLFLOW_TRACKING_TOKEN"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["MLFLOW_HTTP_REQUEST_MAX_RETRIES"] = "0"  # a refused call fails at once instead of after the client's backoff
os.environ["MLFLOW_HTTP_REQUEST_TIMEOUT"] = "30"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _free_offset() -> int:
    for _ in range(200):
        offset = random.randrange(9017, 10900)
        busy = False
        for base in (5010, 5100, 5199):
            with socket.socket() as s:
                busy = busy or s.connect_ex(("127.0.0.1", base + offset)) == 0
        if not busy:
            return offset
    raise SystemExit("no free port offset for the sandbox's MLflow")


os.environ["LAKEHOUSE_PORT_OFFSET"] = str(_free_offset())  # the managed MLflow of this sandbox listens on 5010 + offset, never on the live launcher's port
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402
import uvicorn  # noqa: E402

from app.main import app  # noqa: E402
from app.ml import MLFLOW_URI, SERVER_TOKEN, gateway, tracking  # noqa: E402
from app.ops import limits as rate_limits  # noqa: E402
from app.routers import models as models_router  # noqa: E402
from app.auth import scopes  # noqa: E402
from app.stores import ml as ml_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []
API_PORT = _free_port()
BASE = f"http://127.0.0.1:{API_PORT}"
TOK: dict[str, str] = {}
TID: dict[str, str] = {}
PID: dict[str, str] = {}
NAME: dict[str, str] = {}  # the user name (an address) each short name was created with: what creator records hold
http_client = httpx.Client(base_url=BASE, timeout=120)
SCRATCH = Path(tempfile.mkdtemp(prefix="lh-mlauth-client-"))
atexit.register(shutil.rmtree, SCRATCH, True)


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def H(who: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {TOK[who]}"}


def api(who: str | None, method: str, path: str, token: str | None = None, **kw: Any) -> httpx.Response:
    headers = {**kw.pop("headers", {}), **({"Authorization": f"Bearer {token}"} if token else H(who) if who else {})}
    return http_client.request(method, path, headers=headers, **kw)


def gw(who: str | None, method: str, rest: str, token: str | None = None, version: str = "2.0", **kw: Any) -> httpx.Response:
    return api(who, method, f"/api/{version}/mlflow/{rest}", token, **kw)


def err(r: httpx.Response) -> str:
    return f"{r.request.method} {r.request.url.path} -> {r.status_code} {r.text[:240]}"


def person(username: str, role: str) -> None:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", f"{username}@example.com", username, [role_id], [])
    view, secret = settings_store.create_token(p["id"], creator=p, comment="mlflow auth check", lifetime_days=1, all_permissions=True, allow_admin=role == "Admin")
    TOK[username], TID[username], PID[username], NAME[username] = secret, view["id"], p["id"], p["username"]

API_SERVER: list[uvicorn.Server] = []
API_THREAD: list[threading.Thread] = []


def stop_api() -> None:
    """Let the application shut down (its lifespan stops the managed processes) while the interpreter can still run threads."""
    for server in API_SERVER:
        server.should_exit = True
    for thread in API_THREAD:
        thread.join(60)


def boot() -> bool:
    owner = settings_store.owner()
    settings_store.update_token_policy({"allow_admin_scopes": True})
    view, secret = settings_store.create_token(owner["id"], creator=owner, comment="mlflow auth check", lifetime_days=1, all_permissions=True, allow_admin=True)
    TOK["owner"], TID["owner"], PID["owner"] = secret, view["id"], owner["id"]
    for username, role in (("adam", "Admin"), ("alice", "Editor"), ("erin", "Editor"), ("bob", "Analyst"), ("vic", "Viewer")):
        person(username, role)
    rate_limits.save({"enabled": False})
    API_SERVER.append(uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=API_PORT, log_level="warning")))
    API_THREAD.append(threading.Thread(target=API_SERVER[0].run, daemon=True, name="mlauth-api"))
    API_THREAD[0].start()
    for _ in range(100):
        try:
            if http_client.get("/api/health").status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.3)
    last: Exception | None = None
    for _ in range(25):
        try:
            tracking.ensure_server()
            return True
        except Exception as e:  # noqa: BLE001 - retried while the server boots; the last reason is printed
            last = e
            time.sleep(3)
    print(f"skip  everything: the sandbox's MLflow did not start on port {tracking.MLFLOW_PORT}: {last}")
    return False


# ---------------------------------------------------------------------------------------------------------------------------------- the real client

DRIVER = r'''
import json, os, sys, tempfile
from pathlib import Path
import mlflow, mlflow.pyfunc
from mlflow import MlflowClient
from mlflow.exceptions import MlflowException

ctx = json.loads(os.environ["CTX"])
tmp = Path(tempfile.mkdtemp())


class Echo(mlflow.pyfunc.PythonModel):
    def predict(self, context, model_input, params=None):
        return model_input


def code_of(e):
    if isinstance(e, MlflowException):
        return e.get_http_status_code()
    resp = getattr(e, "response", None)
    return getattr(resp, "status_code", type(e).__name__)


def attempt(fn):
    try:
        fn()
        return "ok"
    except Exception as e:  # noqa: BLE001
        return code_of(e)


def flow():
    mlflow.set_experiment(ctx["exp_name"])
    with mlflow.start_run(run_name="r1") as run:
        mlflow.log_param("lr", 0.1)
        mlflow.log_metric("rmse", 1.5, step=1)
        mlflow.log_metric("rmse", 1.2, step=2)
        mlflow.log_metrics({"a": 1.0, "b": 2.0})
        mlflow.set_tag("note", "x")
        f = tmp / "a.txt"
        f.write_text("hello")
        mlflow.log_artifact(str(f))
        if ctx.get("model_name"):
            info = mlflow.pyfunc.log_model(name="model", python_model=Echo())
            mv = mlflow.register_model(info.model_uri, ctx["model_name"])
    out = {"exp_id": run.info.experiment_id, "run_id": run.info.run_id}
    if ctx.get("model_name"):
        out["version"] = mv.version
        out["loaded"] = mlflow.pyfunc.load_model(f"models:/{ctx['model_name']}/{mv.version}").predict([[1]]) is not None
        c = MlflowClient()
        c.set_registered_model_alias(ctx["model_name"], "champ", mv.version)
        out["alias"] = c.get_model_version_by_alias(ctx["model_name"], "champ").version
        out["models"] = [m.name for m in c.search_registered_models()]
        out["versions"] = [v.version for v in c.search_model_versions(f"name = '{ctx['model_name']}'")]
        out["download"] = Path(mlflow.artifacts.download_artifacts(run_id=run.info.run_id, artifact_path="a.txt")).read_text()
    @mlflow.trace
    def traced(x):
        return x + 1
    with mlflow.start_run(run_id=run.info.run_id):
        traced(1)
    try:
        mlflow.flush_trace_async_logging()
    except Exception:  # noqa: BLE001
        pass
    c = MlflowClient()
    out["experiments"] = [e.name for e in c.search_experiments()]
    out["runs"] = [r.info.run_id for r in c.search_runs([run.info.experiment_id])]
    out["history"] = [m.value for m in c.get_metric_history(run.info.run_id, "rmse")]
    out["traces"] = len(mlflow.search_traces(locations=[run.info.experiment_id], return_type="list"))
    out["artifacts"] = [a.path for a in c.list_artifacts(run.info.run_id)]
    c.delete_run(run.info.run_id)
    c.restore_run(run.info.run_id)
    return out


def visible():
    c = MlflowClient()
    return {"experiments": [e.name for e in c.search_experiments()], "models": [m.name for m in c.search_registered_models()],
            "versions": [v.name for v in c.search_model_versions("name LIKE '%'")],
            "runs": len(c.search_runs([ctx["exp_id"]])) if ctx.get("search_runs") else None}


def read():
    c = MlflowClient()
    out = {}
    out["experiment"] = attempt(lambda: c.get_experiment(ctx["exp_id"]))
    out["by_name"] = attempt(lambda: mlflow.get_experiment_by_name(ctx["exp_name"]).experiment_id)
    out["run"] = attempt(lambda: c.get_run(ctx["run_id"]))
    out["search_runs"] = attempt(lambda: c.search_runs([ctx["exp_id"]]))
    out["history"] = attempt(lambda: c.get_metric_history(ctx["run_id"], "rmse"))
    out["artifacts"] = attempt(lambda: c.list_artifacts(ctx["run_id"]))
    out["download"] = attempt(lambda: mlflow.artifacts.download_artifacts(run_id=ctx["run_id"], artifact_path="a.txt", dst_path=str(tmp / "dl")))
    out["traces"] = attempt(lambda: mlflow.search_traces(locations=[ctx["exp_id"]], return_type="list"))
    if ctx.get("model_name"):
        out["model"] = attempt(lambda: c.get_registered_model(ctx["model_name"]))
        out["version"] = attempt(lambda: c.get_model_version(ctx["model_name"], "1"))
        out["load"] = attempt(lambda: mlflow.pyfunc.load_model(f"models:/{ctx['model_name']}/1"))
    return out


def write():
    c = MlflowClient()
    out = {}
    out["log_metric"] = attempt(lambda: c.log_metric(ctx["run_id"], "m2", 2.0))
    out["set_tag"] = attempt(lambda: c.set_tag(ctx["run_id"], "t2", "v"))
    out["log_param"] = attempt(lambda: c.log_param(ctx["run_id"], "p2", "v"))
    f = tmp / "w.txt"
    f.write_text("w")
    out["log_artifact"] = attempt(lambda: c.log_artifact(ctx["run_id"], str(f)))
    out["create_run"] = attempt(lambda: c.create_run(ctx["exp_id"]))
    out["rename_experiment"] = attempt(lambda: c.rename_experiment(ctx["exp_id"], ctx["exp_name"] + "-renamed"))
    out["experiment_tag"] = attempt(lambda: c.set_experiment_tag(ctx["exp_id"], "t", "v"))
    out["delete_run"] = attempt(lambda: c.delete_run(ctx["run_id"]))
    out["restore_run"] = attempt(lambda: c.restore_run(ctx["run_id"]))
    out["delete_experiment"] = attempt(lambda: c.delete_experiment(ctx["exp_id"]))
    out["restore_experiment"] = attempt(lambda: c.restore_experiment(ctx["exp_id"]))
    if ctx.get("model_name"):
        n = ctx["model_name"]
        out["model_tag"] = attempt(lambda: c.set_registered_model_tag(n, "k", "v"))
        out["model_describe"] = attempt(lambda: c.update_registered_model(n, "d"))
        out["version_tag"] = attempt(lambda: c.set_model_version_tag(n, "1", "k", "v"))
        out["alias"] = attempt(lambda: c.set_registered_model_alias(n, "other", "1"))
        out["stage"] = attempt(lambda: c.transition_model_version_stage(n, "1", "Staging"))
        out["new_version"] = attempt(lambda: c.create_model_version(n, f"runs:/{ctx['run_id']}/model", run_id=ctx["run_id"]))
        out["delete_version"] = attempt(lambda: c.delete_model_version(n, "1"))
        out["rename_model"] = attempt(lambda: c.rename_registered_model(n, n + "-renamed"))
        out["delete_model"] = attempt(lambda: c.delete_registered_model(n))
    return out


def own():
    mlflow.set_experiment(ctx["exp_name"])
    with mlflow.start_run() as run:
        mlflow.log_param("a", 1)
    return {"exp_id": run.info.experiment_id, "run_id": run.info.run_id}


def big():
    os.environ["MLFLOW_ENABLE_PROXY_MULTIPART_UPLOAD"] = "true"  # the client tries a multipart upload first for a file over the minimum size
    os.environ["MLFLOW_MULTIPART_UPLOAD_MINIMUM_FILE_SIZE"] = str(5 * 1024 * 1024)
    mlflow.set_experiment(ctx["exp_name"])
    f = tmp / "big.bin"
    f.write_bytes(os.urandom(40 * 1024 * 1024))
    with mlflow.start_run() as run:
        mlflow.log_artifact(str(f))
    got = Path(mlflow.artifacts.download_artifacts(run_id=run.info.run_id, artifact_path="big.bin", dst_path=str(tmp / "dl")))
    return {"size": got.stat().st_size, "same": got.read_bytes() == f.read_bytes()}


STEPS = {"flow": flow, "visible": visible, "read": read, "write": write, "own": own, "big": big}
results = {}
for name in json.loads(os.environ["STEPS"]):
    try:
        results[name] = STEPS[name]()
    except Exception as e:  # noqa: BLE001
        results[name] = {"error": f"{type(e).__name__}: {str(e)[:300]}"}
print("@@RESULT@@" + json.dumps(results, default=str))
'''


def client(who: str | None, steps: list[str], ctx: dict[str, Any] | None = None, uri: str = BASE) -> dict[str, Any]:
    """Run the real `mlflow` client in a child process as `who` (a token of theirs in MLFLOW_TRACKING_TOKEN); {step: result}."""
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(SCRATCH), "MLFLOW_TRACKING_URI": uri, "MLFLOW_DISABLE_AGENT_HINT": "1", "MLFLOW_HTTP_REQUEST_MAX_RETRIES": "0",
           "MLFLOW_HTTP_REQUEST_TIMEOUT": "60", "STEPS": json.dumps(steps), "CTX": json.dumps(ctx or {}), "PYTHONUNBUFFERED": "1"}
    if who:
        env["MLFLOW_TRACKING_TOKEN"] = TOK[who]
    done = subprocess.run([sys.executable, "-c", DRIVER], env=env, cwd=str(SCRATCH), capture_output=True, text=True, timeout=600)
    for line in done.stdout.splitlines()[::-1]:
        if line.startswith("@@RESULT@@"):
            return json.loads(line[len("@@RESULT@@"):])
    return {s: {"error": f"the client printed no result: {done.stderr[-400:]}"} for s in steps}


def share(who: str, kind: str, obj: str, entries: list[tuple[str, str]]) -> httpx.Response:
    return api(who, "PUT", f"/api/ml-permissions/{kind}/{quote(obj, safe='')}",
               json={"entries": [{"principal_kind": "user", "principal_id": PID[p], "level": level} for p, level in entries]})


def refused(codes: dict[str, Any], *names: str, status: int = 404) -> bool:
    return all(codes.get(n) == status for n in names)


def exchange(token: str | None, method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None) -> tuple[int, str]:
    """One request with the path sent exactly as given (no client rewrites dot segments or escapes)."""
    conn = http.client.HTTPConnection("127.0.0.1", API_PORT, timeout=60)
    h = {"Host": f"127.0.0.1:{API_PORT}", **({"Authorization": f"Bearer {token}"} if token else {}), **(headers or {})}
    if body is not None:
        h.setdefault("Content-Type", "application/json")
    conn.request(method, path, body=body, headers=h)
    r = conn.getresponse()
    data = r.read().decode("utf-8", "replace")
    conn.close()
    return r.status, data


# ---------------------------------------------------------------------------------------------------------------------------------- scenarios

ST: dict[str, Any] = {}


def scenario_flow() -> None:
    print("\n-- flow: the real client as an Editor")
    ST["alice_exp_name"], ST["alice_model"] = "auth/alice-exp", "alice_model"
    out = client("alice", ["flow"], {"exp_name": ST["alice_exp_name"], "model_name": ST["alice_model"]})["flow"]
    ok = "error" not in out
    check("flow: params, metrics, artifact, model, registered model, alias, search, load, trace and delete work with MLFLOW_TRACKING_TOKEN", ok, str(out))
    if not ok:
        raise SystemExit("the flow of the real client failed; the rest of the check needs it")
    ST.update(alice_exp=out["exp_id"], alice_run=out["run_id"])
    check("flow: the registered model, its version and the metric history come back", out["version"] == "1" and out["alias"] == "1" and out["history"] == [1.5, 1.2] and out["download"] == "hello", str(out))
    check("flow: the loaded model predicts and the searches show the person's own objects", out["loaded"] and ST["alice_exp_name"] in out["experiments"]
          and ST["alice_model"] in out["models"] and out["runs"] == [out["run_id"]], str(out))
    check("flow: the run's artifacts are listed", "a.txt" in out["artifacts"], str(out["artifacts"]))
    check("flow: a traced call is stored with its experiment (`mlflow.search_traces`)", out["traces"] >= 1, str(out["traces"]))
    check("flow: the experiment belongs to its creator and carries the owner tag (private by default, CAN_MANAGE)",
          ml_store.owner_of("experiment", out["exp_id"]) == NAME["alice"] and api("alice", "GET", f"/api/experiments/{out['exp_id']}").json().get("created_by") == NAME["alice"], "")
    check("flow: the registered model belongs to its creator", ml_store.owner_of("registered-model", ST["alice_model"]) == NAME["alice"]
          and api("alice", "GET", f"/api/models/{ST['alice_model']}").json().get("owner") == NAME["alice"], "")
    r = api("alice", "GET", f"/api/ml-permissions/experiment/{out['exp_id']}")
    check("flow: the creator's access view says restricted and owned by alice", r.status_code == 200 and r.json().get("owner") == NAME["alice"], err(r))
    r = api("alice", "GET", "/api/experiments")
    check("flow: the REST list shows the experiment made through the MLflow client", r.status_code == 200 and any(e["name"] == ST["alice_exp_name"] for e in r.json()["items"]), err(r))
    r = api("alice", "GET", f"/api/experiments/runs/{out['run_id']}")
    check("flow: the REST run page shows what the client logged", r.status_code == 200 and r.json()["params"] == {"lr": "0.1"} and r.json()["metrics"]["rmse"] in (1.2, 1.5), err(r))
    check("flow: creating through the endpoint is audited like the REST route", settings_store.query_audit(None, "experiment.create", ST["alice_exp_name"], 5, 0)["total"] >= 1, "")
    r = gw("alice", "GET", "experiments/get", params={"experiment_id": out["exp_id"]})
    check("flow: a plain REST call with the same token answers like the MLflow server", r.status_code == 200 and r.json()["experiment"]["name"] == ST["alice_exp_name"], err(r))
    r = gw("alice", "POST", "experiments/create", json={"name": ST["alice_exp_name"]})
    check("flow: creating the same name twice is refused by the server and the creator record stays", r.status_code == 400 and "RESOURCE_ALREADY_EXISTS" in r.text
          and ml_store.owner_of("experiment", out["exp_id"]) == NAME["alice"], err(r))
    for path in ("experiments/delete", "experiments/restore"):
        a = gw("alice", "POST", path, json={"experiment_id": out["exp_id"]})
        b = gw("alice", "POST", path, json={"experiment_id": out["exp_id"]})
        check(f"flow: {path} twice answers the same both times", a.status_code == b.status_code == 200, f"{a.status_code} {b.status_code}")


def scenario_private() -> None:
    print("\n-- private: a person with no access")
    ctx = {"exp_id": ST["alice_exp"], "exp_name": ST["alice_exp_name"], "run_id": ST["alice_run"], "model_name": ST["alice_model"]}
    out = client("bob", ["read", "write", "visible"], ctx)
    read, write, vis = out["read"], out["write"], out["visible"]
    check("private: bob reads nothing of alice's experiment, run, metrics, artifacts, traces, model or version (404 like a missing object)",
          refused(read, "experiment", "run", "search_runs", "history", "artifacts", "traces", "model", "version"), str(read))
    check("private: bob cannot download her artifact or load her model", read["download"] != "ok" and read["load"] != "ok", str(read))
    check("private: looking her experiment up by name answers like a missing one", read["by_name"] in (404, "AttributeError"), str(read))
    check("private: bob changes nothing of hers (every write is a 404)", all(v == 404 for v in write.values()), str(write))
    check("private: searches leave her experiment, model and versions out", ST["alice_exp_name"] not in vis["experiments"] and ST["alice_model"] not in vis["models"]
          and ST["alice_model"] not in vis["versions"], str(vis))
    r = gw("owner", "GET", "experiments/get", params={"experiment_id": ST["alice_exp"]})
    check("private: an administrator-level owner still reads it", r.status_code == 200, err(r))
    r = gw("adam", "POST", "runs/search", json={"experiment_ids": [ST["alice_exp"]]})
    check("private: a workspace administrator searches her runs", r.status_code == 200 and len(r.json().get("runs", [])) == 1, err(r))
    r = api("alice", "GET", f"/api/experiments/{ST['alice_exp']}/models")
    check("private: she still sees her own after bob's attempts (nothing was changed)", r.status_code == 200 and write["delete_experiment"] == 404, err(r))
    for who, token in (("bob", None),):
        a = gw(who, "GET", "artifacts/list", params={"run_id": ST["alice_run"]})
        check("private: the artifact list of her run is a 404 for bob", a.status_code == 404, err(a))
        a = api(who, "GET", "/api/2.0/mlflow-artifacts/artifacts", params={"path": ST["alice_exp"]})
        check("private: her experiment folder in the artifact store is a 404 for bob", a.status_code == 404, err(a))
        a = api(who, "GET", "/api/2.0/mlflow-artifacts/artifacts")
        names = [f["path"] for f in a.json().get("files", [])] if a.status_code == 200 else []
        check("private: the artifact root lists none of her experiments", a.status_code == 200 and ST["alice_exp"] not in names, err(a))
        a = api(who, "GET", f"/api/2.0/mlflow-artifacts/artifacts/{ST['alice_exp']}/{ST['alice_run']}/artifacts/a.txt")
        check("private: her artifact file is a 404 for bob", a.status_code == 404, err(a))
        a = api(who, "PUT", f"/api/2.0/mlflow-artifacts/artifacts/{ST['alice_exp']}/{ST['alice_run']}/artifacts/evil.txt", content=b"x")
        check("private: bob cannot upload into her run", a.status_code == 404, err(a))
        a = api(who, "DELETE", f"/api/2.0/mlflow-artifacts/artifacts/{ST['alice_exp']}/{ST['alice_run']}/artifacts/a.txt")
        check("private: bob cannot delete her artifact", a.status_code == 404, err(a))
    check("private: her artifact is intact after the attempts", api("alice", "GET", f"/api/2.0/mlflow-artifacts/artifacts/{ST['alice_exp']}/{ST['alice_run']}/artifacts/a.txt").text == "hello", "")
    own = client("bob", ["own"], {"exp_name": "auth/bob-exp"})["own"]
    check("private: bob logs into an experiment of his own", "error" not in own, str(own))
    ST.update(bob_exp=own["exp_id"], bob_run=own["run_id"])
    check("private: his experiment belongs to him", ml_store.owner_of("experiment", own["exp_id"]) == NAME["bob"], "")
    r = api("alice", "GET", f"/api/experiments/{own['exp_id']}")
    check("private: and alice cannot see it", r.status_code == 404, err(r))


def scenario_paging() -> None:
    print("\n-- paging: searches filtered to what the caller reads")
    mine, others = [], []
    for i in range(5):
        r = gw("bob", "POST", "experiments/create", json={"name": f"auth/page-bob-{i}"})
        mine.append(r.json().get("experiment_id"))
    for i in range(8):
        r = gw("alice" if i % 2 else "owner", "POST", "experiments/create", json={"name": f"auth/page-other-{i}"})
        others.append(r.json().get("experiment_id"))
    mine.append(ST["bob_exp"])
    check("paging: eleven experiments were created through the endpoint", None not in mine and None not in others, f"{mine} {others}")
    seen, sizes, token = [], [], None
    for _ in range(40):
        body: dict[str, Any] = {"max_results": 2, **({"page_token": token} if token else {})}
        r = gw("bob", "POST", "experiments/search", json=body)
        if r.status_code != 200:
            check("paging: every page answers", False, err(r))
            return
        items = r.json().get("experiments", [])
        seen += [e["experiment_id"] for e in items]
        sizes.append(len(items))
        token = r.json().get("next_page_token")
        if not token:
            break
    check("paging: bob's pages hold exactly his six experiments, once each, never another person's", sorted(seen) == sorted(mine) and len(set(seen)) == len(seen), f"{seen} vs {mine}")
    check("paging: every page but the last is full (two)", all(s == 2 for s in sizes[:-1]) and 1 <= sizes[-1] <= 2, str(sizes))
    r = gw("bob", "POST", "experiments/search", json={"max_results": 100})
    check("paging: one big page holds the same six", r.status_code == 200 and sorted(e["experiment_id"] for e in r.json()["experiments"]) == sorted(mine) and "next_page_token" not in r.json(), err(r))
    r = gw("bob", "GET", "experiments/search", params={"max_results": "3", "filter": "name LIKE 'auth/page-%'"})
    check("paging: the GET form with a filter is filtered too", r.status_code == 200 and all(e["experiment_id"] in mine for e in r.json()["experiments"]) and len(r.json()["experiments"]) == 3, err(r))
    for bad in ("garbage", "e30", "eyJ0IjogMSwgInMiOiAxfQ=="):
        r = gw("bob", "POST", "experiments/search", json={"max_results": 2, "page_token": bad})
        check(f"paging: a page token the endpoint did not make ({bad}) is a 400", r.status_code == 400, err(r))
    for bad in (0, -1, "x"):
        r = gw("bob", "POST", "experiments/search", json={"max_results": bad})
        check(f"paging: max_results {bad!r} is a 400", r.status_code == 400, err(r))
    r = gw("owner", "POST", "experiments/search", json={"max_results": 100})
    names = [e["name"] for e in r.json()["experiments"]]
    check("paging: the owner (an administrator) sees all of them", r.status_code == 200 and all(f"auth/page-other-{i}" in names for i in range(8)) and "auth/alice-exp" in names, err(r))
    for who, n in (("alice", 4), ("bob", 3)):
        for i in range(n):
            gw(who, "POST", "registered-models/create", json={"name": f"page_model_{who}_{i}"})
    seen, token = [], None
    for _ in range(20):
        params = {"max_results": "2", **({"page_token": token} if token else {})}
        r = gw("bob", "GET", "registered-models/search", params=params)
        seen += [m["name"] for m in r.json().get("registered_models", [])]
        token = r.json().get("next_page_token")
        if not token:
            break
    check("paging: registered model pages hold exactly bob's three", sorted(seen) == [f"page_model_bob_{i}" for i in range(3)], str(seen))
    r = gw("bob", "GET", "model-versions/search", params={"filter": f"name = '{ST['alice_model']}'"})
    check("paging: model versions of her model are not in bob's search", r.status_code == 200 and r.json().get("model_versions", []) == [], err(r))
    r = gw("alice", "GET", "model-versions/search", params={"filter": f"name = '{ST['alice_model']}'"})
    check("paging: they are in hers", r.status_code == 200 and len(r.json().get("model_versions", [])) == 1, err(r))


def scenario_levels() -> None:
    print("\n-- levels: CAN_READ, CAN_EDIT, CAN_MANAGE")
    ctx = {"exp_id": ST["alice_exp"], "exp_name": ST["alice_exp_name"], "run_id": ST["alice_run"], "model_name": ST["alice_model"]}
    r = share("alice", "experiment", ST["alice_exp"], [("alice", "CAN_MANAGE"), ("erin", "CAN_READ"), ("vic", "CAN_READ")])
    r2 = share("alice", "registered-model", ST["alice_model"], [("alice", "CAN_MANAGE"), ("erin", "CAN_READ"), ("vic", "CAN_READ")])
    check("levels: alice shares the experiment and the model read-only", r.status_code == 200 and r2.status_code == 200, err(r) + err(r2))
    erin = client("erin", ["read", "write", "visible"], {**ctx, "search_runs": True})
    check("levels: CAN_READ: erin reads everything of the experiment and the model", all(v == "ok" for v in erin["read"].values()), str(erin["read"]))
    check("levels: CAN_READ: erin writes nothing (403 with the reason)", all(v == 403 for v in erin["write"].values()), str(erin["write"]))
    check("levels: CAN_READ: the searches show what was shared", ST["alice_exp_name"] in erin["visible"]["experiments"] and ST["alice_model"] in erin["visible"]["models"]
          and erin["visible"]["runs"] == 1, str(erin["visible"]))
    r = gw("erin", "POST", "runs/set-tag", json={"run_id": ST["alice_run"], "key": "k", "value": "v"})
    check("levels: the 403 names the missing level", r.status_code == 403 and "CAN_EDIT" in r.text, err(r))
    vic = client("vic", ["read", "write"], ctx)
    check("levels: a Viewer role with CAN_READ reads (searches included)", all(v == "ok" for v in vic["read"].values()), str(vic["read"]))
    check("levels: a Viewer role cannot write", all(v == 403 for v in vic["write"].values()), str(vic["write"]))
    share("alice", "experiment", ST["alice_exp"], [("alice", "CAN_MANAGE"), ("erin", "CAN_EDIT"), ("vic", "CAN_EDIT")])
    share("alice", "registered-model", ST["alice_model"], [("alice", "CAN_MANAGE"), ("erin", "CAN_EDIT"), ("vic", "CAN_EDIT")])
    erin = client("erin", ["write"], ctx)["write"]
    ST["alice_exp_name"] += "-renamed"  # the write step renamed the experiment
    edits = ("log_metric", "set_tag", "log_param", "log_artifact", "create_run", "rename_experiment", "experiment_tag", "model_tag", "model_describe", "version_tag", "alias")
    check("levels: CAN_EDIT: erin logs, tags, uploads, renames and edits the model", all(erin[k] == "ok" for k in edits), str({k: erin[k] for k in edits}))
    check("levels: CAN_EDIT: erin cannot delete or restore the experiment, change a stage, delete a version or the model, or rename the model",
          all(erin[k] == 403 for k in ("delete_experiment", "restore_experiment", "stage", "delete_version", "delete_model", "rename_model")), str(erin))
    check("levels: CAN_EDIT: erin deletes and restores a run (the REST routes need CAN_EDIT for it)", erin["delete_run"] == "ok" and erin["restore_run"] == "ok", str(erin))
    check("levels: CAN_EDIT: registering a new version from the run needs only read on the run and edit on the model", erin["new_version"] in ("ok", 400), str(erin["new_version"]))
    check("levels: a Viewer role with CAN_EDIT still cannot write (read-only role)", all(v == 403 for v in client("vic", ["write"], ctx)["write"].values()), "")
    share("alice", "registered-model", ST["alice_model"], [("alice", "CAN_MANAGE"), ("erin", "CAN_MANAGE_STAGING_VERSIONS")])
    r = gw("erin", "POST", "model-versions/transition-stage", json={"name": ST["alice_model"], "version": "1", "stage": "Staging"})
    check("levels: CAN_MANAGE_STAGING_VERSIONS changes a stage (CAN_EDIT alone did not)", r.status_code == 200, err(r))
    r = gw("erin", "POST", "model-versions/set-tag", json={"name": ST["alice_model"], "version": "1", "key": "k", "value": "v"})
    check("levels: CAN_MANAGE_STAGING_VERSIONS includes editing (the levels are cumulative), as in Databricks", r.status_code == 200, err(r))
    share("alice", "experiment", ST["alice_exp"], [("alice", "CAN_MANAGE"), ("erin", "CAN_MANAGE")])
    share("alice", "registered-model", ST["alice_model"], [("alice", "CAN_MANAGE"), ("erin", "CAN_MANAGE")])
    served = [{"name": "ep", "model_name": ST["alice_model"], "ref_type": "version", "ref": "1"}]
    with mock.patch.object(models_router, "_serving_of", lambda name: served if name == ST["alice_model"] else []), mock.patch.object(ml_store, "list_endpoints", lambda: served):
        a = gw("erin", "POST", "registered-models/rename", json={"name": ST["alice_model"], "new_name": "renamed_model"})
        b = gw("erin", "DELETE", "registered-models/delete", json={"name": ST["alice_model"]})
        c = gw("erin", "DELETE", "model-versions/delete", json={"name": ST["alice_model"], "version": "1"})
    check("levels: a model an endpoint serves cannot be renamed, deleted or lose that version (409, as on the REST routes)", a.status_code == b.status_code == c.status_code == 409, f"{err(a)} {err(b)} {err(c)}")
    a = gw("erin", "DELETE", "model-versions/delete", json={"name": ST["alice_model"], "version": "1"})
    check("levels: CAN_MANAGE deletes a version", a.status_code == 200, err(a))
    a = gw("erin", "POST", "experiments/delete", json={"experiment_id": ST["alice_exp"]})
    b = gw("erin", "POST", "experiments/delete", json={"experiment_id": ST["alice_exp"]})
    check("levels: CAN_MANAGE deletes the experiment (twice, the same answer) and restores it", a.status_code == b.status_code == 200
          and gw("erin", "POST", "experiments/restore", json={"experiment_id": ST["alice_exp"]}).status_code == 200, f"{err(a)} {err(b)}")
    a = gw("erin", "POST", "registered-models/rename", json={"name": ST["alice_model"], "new_name": "alice_model_moved"})
    ok = a.status_code == 200 and ml_store.owner_of("registered-model", "alice_model_moved") == NAME["alice"] and ml_store.owner_of("registered-model", ST["alice_model"]) is None
    check("levels: renaming a model moves its creator record and access list with it", ok, err(a))
    ST["alice_model"] = "alice_model_moved"
    ad = client("adam", ["read"], {k: v for k, v in {**ctx, "exp_name": ST["alice_exp_name"]}.items() if k != "model_name"})
    check("levels: a workspace administrator reads everything of the experiment and the run", all(v == "ok" for v in ad["read"].values()), str(ad["read"]))
    r = gw("adam", "GET", "registered-models/get", params={"name": ST["alice_model"]})
    check("levels: and the model, though no list names them", r.status_code == 200, err(r))
    r = gw("adam", "DELETE", "registered-models/delete", json={"name": ST["alice_model"]})
    check("levels: an administrator deletes the model; its creator record goes with it", r.status_code == 200 and ml_store.owner_of("registered-model", ST["alice_model"]) is None, err(r))
    share("alice", "experiment", ST["alice_exp"], [("alice", "CAN_MANAGE")])


def scenario_credentials() -> None:
    print("\n-- credentials")
    r = http_client.get("/api/2.0/mlflow/experiments/search")
    check("credentials: an anonymous request is a 401", r.status_code == 401, err(r))
    r = http_client.post("/api/2.0/mlflow/runs/search", json={"experiment_ids": [ST["alice_exp"]]})
    check("credentials: an anonymous search is a 401", r.status_code == 401, err(r))
    r = http_client.get("/api/2.0/mlflow-artifacts/artifacts")
    check("credentials: the anonymous artifact root is a 401", r.status_code == 401, err(r))
    for bad in ("lks_" + "a" * 40, "garbage", "x" * 4000, "lks_%00"):
        r = http_client.get("/api/2.0/mlflow/experiments/search", headers={"Authorization": f"Bearer {bad}"})
        check(f"credentials: a forged token ({bad[:8]!r}) is a 401", r.status_code == 401, err(r))
    r = http_client.get("/api/2.0/mlflow/experiments/search", headers={"Authorization": "Basic " + "YWRtaW46cGFzc3dvcmQ="})
    check("credentials: Basic credentials are a 401", r.status_code == 401, err(r))
    out = client(None, ["visible"])["visible"]
    check("credentials: the real client without a token fails", "error" in out and ("401" in out["error"] or "Authentication" in out["error"] or "UNAUTHENTICATED" in out["error"]), str(out))
    p = settings_store.get_principal(PID["bob"])
    view, secret = settings_store.create_token(p["id"], creator=p, comment="revoked", lifetime_days=1, all_permissions=True)
    ok = gw(None, "GET", "experiments/search", token=secret).status_code
    settings_store.revoke_token(view["id"])
    r = gw(None, "GET", "experiments/search", token=secret)
    check("credentials: a token works, and a revoked one is a 401 at once", ok == 200 and r.status_code == 401, f"{ok} {err(r)}")
    person("gone", "Editor")
    ok = gw("gone", "GET", "experiments/search").status_code
    settings_store.update_principal(PID["gone"], "user", None, False, None, None)
    r = gw("gone", "GET", "experiments/search")
    check("credentials: the token of a person who was deactivated is refused", ok == 200 and r.status_code in (401, 403), f"{ok} {err(r)}")
    alice = settings_store.get_principal(PID["alice"])
    for label, wanted, expect in (("ml.read", ["ml.read"], 200), ("catalog.read", ["catalog.read"], 403)):
        view, secret = settings_store.create_token(alice["id"], creator=alice, comment=label, lifetime_days=1, scopes=wanted)
        a = gw(None, "GET", "experiments/get", token=secret, params={"experiment_id": ST["alice_exp"]})
        check(f"credentials: a token with only {label} reads with {expect}", a.status_code == expect, err(a))
        if label == "ml.read":
            s = gw(None, "POST", "experiments/search", token=secret, json={"max_results": 5})
            runs = gw(None, "POST", "runs/search", token=secret, json={"experiment_ids": [ST["alice_exp"]]})
            c = gw(None, "POST", "experiments/create", token=secret, json={"name": "auth/scoped-create"})
            w = gw(None, "POST", "runs/set-tag", token=secret, json={"run_id": ST["alice_run"], "key": "a", "value": "b"})
            up = api(None, "PUT", f"/api/2.0/mlflow-artifacts/artifacts/{ST['alice_exp']}/{ST['alice_run']}/artifacts/s.txt", token=secret, content=b"x")
            check("credentials: a read scope may search (POST) but cannot create, tag or upload (403, scope)", s.status_code == 200 and runs.status_code == 200 and c.status_code == 403
                  and w.status_code == 403 and up.status_code == 403 and "ml.write" in c.text, f"{err(s)} {err(c)} {err(w)} {err(up)}")
    view, secret = settings_store.create_token(alice["id"], creator=alice, comment="scoped ml.write", lifetime_days=1, scopes=["ml.write"])
    c = gw(None, "POST", "experiments/create", token=secret, json={"name": "auth/scoped-write"})
    check("credentials: a write scope creates (the creator is the token's owner)", c.status_code == 200 and ml_store.owner_of("experiment", c.json()["experiment_id"]) == NAME["alice"], err(c))
    ad = settings_store.get_principal(PID["adam"])  # a scope caps an administrator too
    view, secret = settings_store.create_token(ad["id"], creator=ad, comment="admin read", lifetime_days=1, scopes=["ml.read"])
    r = gw(None, "POST", "experiments/delete", token=secret, json={"experiment_id": ST["bob_exp"]})
    check("credentials: a read-scope token of an administrator cannot delete (the scope refuses it before the level is asked)", r.status_code == 403, err(r))


def scenario_raw_port() -> None:
    print("\n-- raw port: the MLflow server itself")
    raw = httpx.Client(base_url=MLFLOW_URI, timeout=30)
    path = "/api/2.0/mlflow/experiments/search"
    check("raw port: an anonymous call is a 401", raw.get(path).status_code == 401 and raw.post(path, json={}).status_code == 401, "")
    check("raw port: a person's API token is a 401", raw.get(path, headers=H("owner")).status_code == 401, "")
    check("raw port: Basic credentials are a 401", raw.get(path, headers={"Authorization": "Basic YWRtaW46cGFzc3dvcmQ="}).status_code == 401, "")
    check("raw port: a forged platform header does not open it", raw.get(path, headers={"x-lakehouse-proxy": "x", "x-forwarded-user": "owner", "x-lakehouse-kernel": "x"}).status_code == 401, "")
    check("raw port: the UI, the AJAX API, GraphQL and the artifact proxy are all closed", all(raw.get(p).status_code == 401 for p in ("/", "/ajax-api/2.0/mlflow/experiments/search", "/graphql", "/api/2.0/mlflow-artifacts/artifacts")), "")
    check("raw port: the OTLP intake is closed", raw.post("/v1/traces", content=b"", headers={"content-type": "application/x-protobuf"}).status_code == 401, "")
    check("raw port: only the health probes answer without a credential", raw.get("/health").status_code == 200, "")
    r = raw.get(path, params={"max_results": 1}, headers={"Authorization": f"Bearer {SERVER_TOKEN}"})
    check("raw port: the platform's own credential opens it", r.status_code == 200, err(r))
    check("raw port: the credential is not in the environment of this process", all(SERVER_TOKEN not in v for v in os.environ.values()), "")
    check("raw port: the platform's own client still works (the REST routers)", api("alice", "GET", "/api/experiments").status_code == 200 and api("alice", "GET", "/api/models").status_code == 200, "")
    r = api("alice", "GET", "/api/experiments/server")
    check("raw port: the status route shows no loopback address", r.status_code == 200 and "url" not in r.json() and "port" not in r.json(), err(r))
    run = ST["alice_run"]
    r = api("alice", "GET", f"/api/experiments/runs/{run}/artifact", params={"path": "a.txt"})
    check("raw port: the REST artifact route still streams through the server", r.status_code == 200 and r.text == "hello", err(r))
    r = api("alice", "GET", f"/api/experiments/{ST['alice_exp']}/metric-history", params={"run_ids": run, "keys": "rmse"})
    check("raw port: the metric history route (an AJAX call to the server) still works", r.status_code == 200 and r.json().get("rmse"), err(r))


def scenario_hostile() -> None:
    print("\n-- hostile requests")
    bob, alice_exp, alice_run = TOK["bob"], ST["alice_exp"], ST["alice_run"]
    own_exp = ST["bob_exp"]
    art = "/api/2.0/mlflow-artifacts/artifacts"
    cases = {
        "dot segments": f"{art}/{own_exp}/../{alice_exp}/{alice_run}/artifacts/a.txt",
        "encoded dot segments": f"{art}/{own_exp}/%2e%2e/{alice_exp}/{alice_run}/artifacts/a.txt",
        "double encoded dot segments": f"{art}/{own_exp}/%252e%252e/{alice_exp}/{alice_run}/artifacts/a.txt",
        "encoded slash": f"{art}/{own_exp}%2F..%2F{alice_exp}/{alice_run}/artifacts/a.txt",
        "empty segment": f"{art}/{own_exp}//x",
        "backslash": f"{art}/{own_exp}/..%5c{alice_exp}/x",
        "NUL": f"{art}/{own_exp}/x%00/../{alice_exp}",
        "huge experiment id": f"{art}/99999999999999999999999999999/x",
        "zero padded experiment id": f"{art}/0{alice_exp}/{alice_run}/artifacts/a.txt",
        "signed experiment id": f"{art}/%2B{alice_exp}/x",
        "non numeric first segment": f"{art}/shared/x",
    }
    for label, path in cases.items():
        status, text = exchange(bob, "GET", path)
        check(f"hostile: {label} never reaches her artifact (4xx, no content)", 400 <= status < 500 and "hello" not in text, f"{status} {text[:160]}")
    status, text = exchange(bob, "GET", f"{art}?path={own_exp}%2F..%2F{alice_exp}")
    check("hostile: a climbing path query is refused", 400 <= status < 500 and alice_exp not in text, f"{status} {text[:160]}")
    status, text = exchange(bob, "GET", f"/api/2.0/mlflow/artifacts/list?run_id={alice_run}&path=..%2F..")
    check("hostile: the run artifact list with a climbing path is refused", 400 <= status < 500, f"{status} {text[:160]}")
    r = gw("bob", "POST", "runs/search", json={"experimentIds": [alice_exp]})
    check("hostile: the camelCase spelling of experiment_ids is a 400, not a bypass", r.status_code == 400 and "runs" not in r.json(), err(r))
    r = gw("bob", "POST", "runs/search", json={"experiment_ids": [own_exp], "experimentIds": [alice_exp]})
    check("hostile: both spellings together are a 400", r.status_code == 400, err(r))
    r = gw("bob", "POST", "runs/search", json={"experiment_ids": [own_exp, alice_exp]})
    check("hostile: an explicit list with one unreadable experiment is a 404 for all of it", r.status_code == 404, err(r))
    r = gw("bob", "POST", "runs/search", json={"experiment_ids": []})
    check("hostile: an empty list finds nothing (never everything)", r.status_code == 200 and r.json().get("runs", []) == [], err(r))
    r = gw("bob", "POST", "runs/search", json={})
    check("hostile: an omitted list finds nothing", r.status_code == 200 and r.json().get("runs", []) == [], err(r))
    r = gw("bob", "GET", "runs/get", params=[("run_id", ST["bob_run"]), ("run_id", alice_run)])
    check("hostile: a repeated run_id with one unreadable run is a 404", r.status_code == 404, err(r))
    r = gw("bob", "GET", "runs/get", params={"run_id": ST["bob_run"], "run_uuid": alice_run})
    check("hostile: the deprecated run_uuid next to a readable run_id is checked too", r.status_code == 404, err(r))
    r = gw("bob", "GET", "runs/get", params={"run_id": ST["bob_run"]})
    check("hostile: his own run reads", r.status_code == 200, err(r))
    r = gw("bob", "GET", "runs/get", content=json.dumps({"run_id": alice_run}).encode(), headers={"content-type": "application/json"})
    check("hostile: a GET with a JSON body (the server reads it when there is no query) is checked from the body", r.status_code == 404, err(r))
    r = gw("bob", "POST", "runs/log-metric", params={"run_id": ST["bob_run"]}, json={"run_id": alice_run, "key": "k", "value": 1, "timestamp": 1, "step": 0})
    check("hostile: a readable run in the query next to an unreadable one in the body is a 404 (the body counts, the query is ignored)", r.status_code == 404, err(r))
    r = gw("bob", "POST", "runs/log-metric", params={"run_id": alice_run}, json={"key": "k", "value": 1, "timestamp": 1, "step": 0})
    check("hostile: a run named only in the query of a POST is refused (400, not acted on)", r.status_code == 400, err(r))
    r = gw("bob", "POST", "runs/log-batch", json={"run_id": ST["bob_run"], "tags": [{"key": "lakehouse.owner", "value": "alice"}]})
    check("hostile: a run tag of the platform's own namespace is a 400", r.status_code == 400, err(r))
    for label, body in (("an owner tag", {"name": "auth/h1", "tags": [{"key": "lakehouse.owner", "value": "alice"}]}), ("a custom artifact location", {"name": "auth/h2", "artifact_location": "file:///etc"}),
                        ("an mlflow-artifacts location", {"name": "auth/h3", "artifact_location": f"mlflow-artifacts:/{alice_exp}"}), ("a platform trace name", {"name": "agents/zzz"}),
                        ("an empty name", {"name": "  "}), ("a huge name", {"name": "x" * 300})):
        r = gw("bob", "POST", "experiments/create", json=body)
        check(f"hostile: creating an experiment with {label} is a 400", r.status_code == 400, err(r))
    r = gw("bob", "POST", "experiments/update", json={"experiment_id": own_exp, "new_name": "agents/mine"})
    check("hostile: renaming into a platform trace name is a 400", r.status_code == 400, err(r))
    r = gw("bob", "POST", "experiments/set-experiment-tag", json={"experiment_id": own_exp, "key": "lakehouse.owner", "value": "alice"})
    check("hostile: an experiment tag of the platform's namespace is a 400", r.status_code == 400, err(r))
    for label, body in (("a slash in the name", {"name": "a/b"}), ("a period", {"name": "a.b"}), ("a reserved tag", {"name": "okname", "tags": [{"key": "lakehouse.owner", "value": "x"}]}),
                        ("an mlflow. tag", {"name": "okname", "tags": [{"key": "mlflow.x", "value": "x"}]})):
        r = gw("bob", "POST", "registered-models/create", json=body)
        check(f"hostile: creating a registered model with {label} is a 400", r.status_code == 400, err(r))
    r = gw("bob", "POST", "model-versions/create", json={"name": "page_model_bob_0", "source": f"runs:/{alice_run}/model", "run_id": alice_run})
    check("hostile: a model version from a run bob cannot read is a 404", r.status_code == 404, err(r))
    r = gw("bob", "POST", "model-versions/create", json={"name": "page_model_bob_0", "source": f"runs:/{ST['bob_run']}/model"})
    check("hostile: a model version that names neither run nor logged model is a 400", r.status_code == 400, err(r))
    r = gw("bob", "POST", "model-versions/create", json={"name": "page_model_bob_0", "source": "s3://bucket/x", "run_id": ST["bob_run"]})
    check("hostile: a model version source outside the artifact store is a 400", r.status_code == 400, err(r))
    r = gw("bob", "POST", "model-versions/create", json={"name": ST["alice_model"], "source": f"runs:/{ST['bob_run']}/model", "run_id": ST["bob_run"]})
    check("hostile: a version of someone else's model is a 404", r.status_code == 404, err(r))
    r = gw("bob", "POST", "traces/search", version="3.0", json={"locations": [{"type": "MLFLOW_EXPERIMENT", "mlflow_experiment": {"experiment_id": alice_exp}}]})
    check("hostile: a trace search in her experiment is a 404", r.status_code == 404, err(r))
    r = gw("bob", "POST", "traces/search", version="3.0", json={"locations": [{"type": "MLFLOW_EXPERIMENT", "mlflow_experimentId": {"experiment_id": alice_exp}}]})
    check("hostile: a misspelled location field is a 400", r.status_code == 400, err(r))
    r = gw("bob", "POST", "traces/search", version="3.0", json={"locations": [{"type": "UC_SCHEMA", "uc_schema": {"catalog_name": "c", "schema_name": "s"}}]})
    check("hostile: a location that is not an MLflow experiment is a 400", r.status_code == 400, err(r))
    r = gw("alice", "POST", "traces/search", version="3.0", json={"locations": [{"type": "MLFLOW_EXPERIMENT", "mlflow_experiment": {"experiment_id": alice_exp}}]})
    check("hostile: the same search by its owner works", r.status_code == 200 and len(r.json().get("traces", [])) >= 1, err(r))
    if r.status_code == 200 and r.json().get("traces"):
        tid = r.json()["traces"][0]["trace_id"]
        for label, resp in (("get", gw("bob", "GET", f"traces/{tid}", version="3.0")), ("info", gw("bob", "GET", f"traces/{tid}/info")),
                            ("batch", gw("bob", "POST", "traces/batchGetInfos", version="3.0", json={"trace_ids": [tid]})),
                            ("tag", gw("bob", "PATCH", f"traces/{tid}/tags", version="3.0", json={"key": "k", "value": "v"})),
                            ("link", gw("bob", "POST", "traces/link-to-run", json={"run_id": ST["bob_run"], "trace_ids": [tid]}))):
            check(f"hostile: her trace ({label}) is a 404 for bob", resp.status_code == 404, err(resp))
    r = gw("bob", "POST", "logged-models/search", version="2.0", json={"experiment_ids": [alice_exp]})
    check("hostile: a logged model search in her experiment is a 404", r.status_code == 404, err(r))
    r = gw("bob", "GET", "metrics/get-history-bulk-interval", params=[("run_ids", ST["bob_run"]), ("run_ids", alice_run), ("metric_key", "rmse")])
    check("hostile: a bulk metric read with one unreadable run is a 404", r.status_code == 404, err(r))
    status, text = exchange(bob, "GET", f"/api/2.0/mlflow/runs/get?run_id={alice_run}", headers={"X-Lakehouse-Proxy": "forged", "X-Forwarded-For": "10.0.0.1", "X-Lakehouse-Kernel": "x"})
    check("hostile: forged platform headers change nothing (still bob, still a 404)", status == 404, f"{status} {text[:160]}")
    status, text = exchange(bob, "POST", "/api/2.0/mlflow/runs/search", body=b'{"experiment_ids": ["' + alice_exp.encode() + b'"], "experiment_ids": ["' + own_exp.encode() + b'"]}')
    check("hostile: a JSON body with the key twice is read the way the server reads it (the last wins), so what is allowed is what is searched", status == 200, f"{status} {text[:160]}")
    status, text = exchange(bob, "POST", "/api/2.0/mlflow/runs/search", body=b'{"experiment_ids": ["' + own_exp.encode() + b'"], "experiment_ids": ["' + alice_exp.encode() + b'"]}')
    check("hostile: and the other way round is refused", status == 404, f"{status} {text[:160]}")
    status, text = exchange(bob, "POST", "/api/2.0/mlflow/runs/search", body=json.dumps(json.dumps({"experiment_ids": [alice_exp]})).encode())
    check("hostile: a JSON string holding the object (the form old clients use) is a 400", status == 400, f"{status} {text[:160]}")
    status, text = exchange(bob, "POST", "/api/2.0/mlflow/runs/search", body=b"{not json")
    check("hostile: invalid JSON is a 400", status == 400, f"{status} {text[:160]}")
    status, text = exchange(bob, "POST", "/api/2.0/mlflow/runs/search", body=b"[" * 100000)
    check("hostile: a deeply nested body is a 400, not a crash", status in (400, 413), f"{status} {text[:100]}")
    for rest, method in (("gateway/endpoints/list", "GET"), ("webhooks", "GET"), ("review-queues/list", "GET"), ("datasets/search", "POST"), ("scorers/list", "GET"), ("issues/search", "POST"),
                         ("prompt-optimization/jobs", "POST"), ("workspaces", "GET"), ("runs/get/", "GET"), ("traces/link-prompts", "POST"), ("experiments/search-datasets", "POST"),
                         ("unified-traces", "GET"), ("get-online-trace-details", "GET")):
        for version in ("2.0", "3.0"):
            r = gw("owner", method, rest, version=version, **({"json": {}} if method == "POST" else {}))
            check(f"hostile: {method} /api/{version}/mlflow/{rest} is not served (403, even for the owner)", r.status_code == 403, err(r))
    root = "/api/2.0/mlflow-artifacts"
    for path, method in ((f"{root}/mpu/complete/{own_exp}/x", "POST"), (f"{root}/mpu/abort/{own_exp}/x", "POST"), (f"{root}/presigned/{own_exp}/x", "GET")):
        status, text = exchange(TOK["owner"], method, path, body=b"{}" if method == "POST" else None)
        check(f"hostile: {method} {path.split('mlflow-artifacts/')[1][:22]} is not served", status == 403, f"{status} {text[:100]}")
    status, text = exchange(bob, "POST", f"{root}/mpu/create/{own_exp}/x", body=b"{}")
    check("hostile: multipart upload is declined in the words the client falls back on", status == 400 and "multipart" in text.lower(), f"{status} {text[:160]}")
    status, text = exchange(bob, "POST", "/api/2.0/mlflow/experiments/search", body=b"{}", headers={"Origin": "http://evil.example"})
    check("hostile: a bearer call from a foreign origin works the same (no cookie, no CSRF surface)", status == 200, f"{status} {text[:100]}")
    for method in ("HEAD", "OPTIONS", "TRACE"):
        status, text = exchange(bob, method, "/api/2.0/mlflow/experiments/search")
        check(f"hostile: {method} is no way in", status in (200, 204, 400, 401, 403, 404, 405) and "experiments" not in text, f"{status} {text[:100]}")


def _sample(pattern: str) -> str:
    """A path that the route pattern matches: named groups filled in, the first option of each alternation."""
    s = pattern.rstrip("$")
    s = re.sub(r"\(\?P<key>[^)]*\)", "k", s)
    s = re.sub(r"\(\?P<path>[^)]*\)", "1/x", s)
    s = re.sub(r"\(\?P<id>[^)]*\)", "tr-abc", s).replace("[A-Za-z0-9_.:-]{1,200}", "a-1")
    s = re.sub(r"\(([^()|]+)(?:\|[^()]*)+\)", lambda m: m.group(1), s)
    return s.replace(".+", "1/x")


# What the gateway does not serve on purpose: the AI gateway of MLflow, review queues, label schemas, datasets, scorers, issues, prompt optimisation, webhooks, workspaces,
# GraphQL, presigned URLs, multipart uploads (answered so the client falls back), jobs, the demo and evaluation invokers, provider listings, and a few legacy search routes.
NOT_SERVED = ("gateway/", "review-queues", "label-schemas", "datasets", "scorers", "scorer/", "issues", "prompt-optimization", "webhooks", "workspaces", "graphql", "presigned",
              "mpu/", "search-datasets", "unified-traces", "get-online-trace-details", "traces/link-prompts", "jobs/", "demo/", "genai/", "supported-", "provider-config")


def scenario_resilience() -> None:
    print("\n-- artifacts of size, and a server that restarts")
    out = client("alice", ["big"], {"exp_name": ST["alice_exp_name"]})["big"]
    check("artifacts: a 40 MB binary file uploads (the multipart attempt is declined and the client falls back to one request) and downloads unchanged", out.get("same") is True, str(out))
    tracking.server().stop()
    started, statuses = time.time(), []
    while time.time() - started < 120:
        r = gw("alice", "GET", "experiments/get", params={"experiment_id": ST["alice_exp"]})
        statuses.append(r.status_code)
        if r.status_code == 200:
            break
        time.sleep(2)
    check("restart: after the server stopped, calls get 503 (plain message) while it starts again, then succeed with the same credential", statuses[-1] == 200 and all(s in (200, 503) for s in statuses), str(statuses))
    check("restart: the platform's own routes work again too", api("alice", "GET", "/api/experiments").status_code == 200, "")


def scenario_tables() -> None:
    print("\n-- tables: scopes and coverage")
    from mlflow.server import handlers  # noqa: PLC0415
    wrong = []
    for family, routes in (("api", gateway.API_ROUTES), ("artifacts", gateway.ARTIFACT_ROUTES)):
        for route in routes:
            rest = _sample(route.regex.pattern)
            path = f"/api/2.0/mlflow-artifacts/{rest}" if family == "artifacts" else f"/api/2.0/mlflow/{rest}"
            for method in sorted(route.methods):
                found = gateway.match(method, family, rest)
                needs = scopes.route_needs(method, path)
                level = "read" if needs == ("ml.read",) else "write" if needs == ("ml.write",) else None
                if found is None or found[0] is not route or level != route.scope:
                    wrong.append((method, path, route.scope, needs, found is not None and found[0] is route))
    check("tables: every route of the gateway needs the token scope its table says (ml.read or ml.write)", not wrong, str(wrong[:4]))
    served, unclassified, seen = 0, [], set()
    for path, _handler, methods in handlers.get_endpoints():
        if path.startswith("/ajax-api"):
            continue
        rest = re.sub(r"<[^>]+>", "x-1", path.replace("<path:artifact_path>", "1/x"))
        for method in methods:
            if (method, rest) in seen:
                continue
            seen.add((method, rest))
            family = "artifacts" if "mlflow-artifacts" in rest else "api"
            tail = re.sub(r"^/api/\d\.\d/mlflow(-artifacts)?/?", "", rest)
            if gateway.match(method, family, tail):
                served += 1
            elif not any(mark in rest for mark in NOT_SERVED):
                unclassified.append((method, rest))
    check("tables: every endpoint of the installed MLflow is served or deliberately not served (a new one after an upgrade shows here)", not unclassified, str(unclassified[:6]))
    check("tables: the gateway serves the tracking, registry and artifact endpoints", served >= 60, str(served))


def main() -> int:
    if not boot():
        return 1
    scenario_flow()
    scenario_private()
    scenario_paging()
    scenario_levels()
    scenario_credentials()
    scenario_raw_port()
    scenario_hostile()
    scenario_resilience()
    scenario_tables()
    stop_api()
    print(f"\n{len(failures)} failure(s)" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    sys.exit(code)  # normal exit: the managed MLflow and the sandbox directories are stopped and removed by their exit hooks
