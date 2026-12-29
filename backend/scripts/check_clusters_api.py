#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the Databricks compatible Clusters API (`/api/2.1/clusters`). Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_clusters_api.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME with sign-in on. It covers:

  shapes        list and get: ids, names, states, no invented fields, paging (page_size, page_token), unknown ids are 404 RESOURCE_DOES_NOT_EXIST
  engines       chdb start, restart and delete (twice each: nothing happens the second time), the Spark engine's spark_conf edit with its guards and compute policy
  pools         create (a local serverless pool, started like Databricks does), edit, start, restart, delete, permanent-delete, refusals while a task runs
  events        order, event_types, time range, paging, who may read them
  refusals      every Databricks field Lakehouse cannot honor and every unknown field is a 400 that names it; a body that is not a JSON object is MALFORMED_REQUEST
  permissions   Viewer, Analyst and Editor change nothing; an Admin and the Owner may; a token with compute.read only reads
  audit         the same audit actions as the Compute pages, none for a call that changes nothing

The local serverless worker normally builds a virtualenv image with pip and starts a process. The check replaces that backend with a stand-in that only records
states (the pool, cluster and audit code above it is the real one), so it needs no network and leaves no process behind. Starting a real worker process (it builds
a virtualenv image with pip) is therefore not exercised here, and neither are the engines other than chdb: Spark's settings are edited, never started.
"""
import os
import sys
import tempfile
import time
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-clusters-api-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.serverless import service  # noqa: E402
from app.serverless.base import Backend  # noqa: E402
from app.stores import serverless as pools  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402
from app.stores.settings import NotFound  # noqa: E402

BASE = "/api/2.1/clusters"
STATES = {"PENDING", "RUNNING", "RESTARTING", "TERMINATING", "TERMINATED", "ERROR"}
# What a cluster may carry: Databricks field names for settings that exist here, nothing else.
FIELDS = {"cluster_id", "cluster_name", "state", "state_message", "spark_conf", "spark_version", "creator_user_name", "autotermination_minutes", "node_type_id",
          "driver_node_type_id", "start_time", "terminated_time"}
INVENTED = ("num_workers", "autoscale", "default_tags", "custom_tags", "cluster_source", "aws_attributes", "azure_attributes", "gcp_attributes", "driver", "executors",
            "jdbc_port", "spark_context_id", "data_security_mode", "runtime_engine", "enable_elastic_disk")
# Fields Databricks has and Lakehouse cannot honor, plus one nobody has.
UNSUPPORTED = ["num_workers", "autoscale", "spark_version", "node_type_id", "driver_node_type_id", "instance_pool_id", "driver_instance_pool_id", "spark_env_vars",
               "custom_tags", "ssh_public_keys", "init_scripts", "cluster_log_conf", "docker_image", "aws_attributes", "azure_attributes", "gcp_attributes",
               "enable_elastic_disk", "enable_local_disk_encryption", "data_security_mode", "single_user_name", "runtime_engine", "policy_id", "apply_policy_default_values",
               "idempotency_token", "clone_from", "workload_type", "use_ml_runtime", "kind", "is_single_node", "libraries", "zzz_unknown"]
WRITES = ("create", "edit", "start", "restart", "delete", "permanent-delete")

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    return p, {"Authorization": f"Bearer {settings_store.create_token(p['id'], creator=p, comment='clusters api check', lifetime_days=1, all_permissions=True, allow_admin=True)[1]}"}


def audits(action: str, target_id: str | None = None) -> list[dict]:
    rows = settings_store.query_audit(None, action, None, 500, 0)["items"]
    return [r for r in rows if r["action"] == action and (target_id is None or r["target_id"] == target_id)]


def err(r, status: int, code: str, *words: str) -> bool:
    """The answer is exactly {error_code, message} with this status and code, and the message names every word."""
    try:
        body = r.json()
    except ValueError:
        return False
    return (r.status_code == status and isinstance(body, dict) and set(body) == {"error_code", "message"} and body["error_code"] == code
            and isinstance(body["message"], str) and all(w in body["message"] for w in words))


def gate_denied(r) -> bool:
    """A refusal by the sign-in layer (role or token scope): 403 with Databricks' error_code."""
    return r.status_code == 403 and isinstance(r.json(), dict) and r.json().get("error_code") == "PERMISSION_DENIED"


class StandIn(Backend):
    """The local worker without the process: provisioning succeeds at once and a stop or down changes nothing but the stored state."""
    kind = "local"

    def estimate(self, pool):
        return {"hourly_cost": 0.0, "instance": "check worker", "note": None}

    def provision(self, pool, cluster, on_line, cancel):
        return {}

    def refresh(self, pool, cluster):
        try:
            return pools.get_cluster(cluster["id"])["state"], None
        except NotFound:
            return "DOWN", None

    def stop(self, pool, cluster, on_line):
        return None

    def down(self, pool, cluster, on_line):
        return None


def main() -> int:
    client = TestClient(app)
    service.BACKENDS["local"] = StandIn()
    settings_store.update_token_policy({"allow_admin_scopes": True})
    owner_p = settings_store.owner()
    owner = {"Authorization": f"Bearer {settings_store.create_token(owner_p['id'], creator=owner_p, comment='clusters api check', lifetime_days=1, all_permissions=True, allow_admin=True)[1]}"}
    admin_p, admin = person("admin@example.com", "Admin")
    _, editor = person("editor@example.com", "Editor")
    _, analyst = person("analyst@example.com", "Analyst")
    _, viewer = person("viewer@example.com", "Viewer")
    _, auditor = person("auditor@example.com", "Auditor")
    reader = {"Authorization": f"Bearer {settings_store.create_token(admin_p['id'], creator=admin_p, comment='compute.read only', lifetime_days=1, scopes=['compute.read'])[1]}"}
    roles = {"viewer": viewer, "analyst": analyst, "editor": editor}

    def get(path: str, h=admin, **params):
        return client.get(BASE + path, headers=h, params=params)

    def post(path: str, body, h=admin):
        return client.post(BASE + path, headers=h, json=body)

    def raw(path: str, content: bytes, h=admin):
        return client.post(BASE + path, headers={**h, "Content-Type": "application/json"}, content=content)

    def info(cid: str, h=admin) -> dict:
        return get("/get", h, cluster_id=cid).json()

    def wait(cid: str, states: set[str], seconds: float = 20) -> str | None:
        end, state = time.time() + seconds, None
        while time.time() < end:
            state = info(cid).get("state")
            if state in states:
                return state
            time.sleep(0.2)
        return state

    def events(cid: str, h=admin, **body):
        return post("/events", {"cluster_id": cid, **body}, h)

    try:
        # ---- list and get
        check("shapes: signing in is required (401)", client.get(BASE + "/list").status_code == 401)
        r = get("/list")
        listed = r.json().get("clusters", []) if r.status_code == 200 else []
        ids = [c["cluster_id"] for c in listed]
        check("shapes: list answers {clusters: [...]}", r.status_code == 200 and set(r.json()) <= {"clusters", "next_page_token", "prev_page_token"} and ids, r.text[:200])
        check("shapes: engines with a lifecycle are clusters (engine:chdb, engine:spark), DuckDB is not", "engine:chdb" in ids and "engine:spark" in ids and "engine:duckdb" not in ids, str(ids))
        check("shapes: every cluster has an id, a name and a Databricks state, and nothing invented",
              all(c["cluster_name"] and c["state"] in STATES and set(c) <= FIELDS and not any(k in c for k in INVENTED) for c in listed), str(listed)[:300])
        check("shapes: ids are unique", len(ids) == len(set(ids)))
        everyone = [{c["cluster_id"] for c in get("/list", h).json().get("clusters", [])} for h in (viewer, analyst, editor, reader)]
        check("shapes: every signed-in person and a compute.read token may list", all(e == set(ids) for e in everyone))
        one = get("/list", page_size=1).json()
        walked, page = [c["cluster_id"] for c in one["clusters"]], one
        while page.get("next_page_token"):
            page = get("/list", page_size=1, page_token=page["next_page_token"]).json()
            walked += [c["cluster_id"] for c in page["clusters"]]
        check("shapes: page_size=1 with next_page_token walks the same list", len(one["clusters"]) == 1 and walked == ids and "prev_page_token" in page and "next_page_token" not in page, str(walked))
        check("shapes: page_size must be 1 to 100, page_token must be one we issued, other parameters are refused",
              all(err(get("/list", **q), 400, "INVALID_PARAMETER_VALUE", key) for key, q in (("page_size", {"page_size": 0}), ("page_size", {"page_size": 101}), ("page_size", {"page_size": "x"}),
                                                                                              ("page_token", {"page_token": "garbage"}), ("filter_by", {"filter_by": "RUNNING"}))))
        chdb = get("/get", cluster_id="engine:chdb")
        check("shapes: get returns the cluster", chdb.status_code == 200 and chdb.json()["cluster_id"] == "engine:chdb" and chdb.json()["state"] in STATES and chdb.json()["cluster_name"], chdb.text[:200])
        check("shapes: get names the cluster it was asked for, for every listed cluster", all(info(i)["cluster_id"] == i for i in ids))
        check("shapes: get without cluster_id is 400, with an unknown parameter 400", err(get("/get"), 400, "INVALID_PARAMETER_VALUE", "cluster_id")
              and err(get("/get", cluster_id="engine:chdb", extra="1"), 400, "INVALID_PARAMETER_VALUE", "extra"))
        for cid in ("engine:nope", "engine:duckdb", "serverless:sp_nope", "nope", "engine:", "serverless:"):
            check(f"shapes: get {cid!r} is 404 RESOURCE_DOES_NOT_EXIST", err(get("/get", cluster_id=cid), 404, "RESOURCE_DOES_NOT_EXIST", cid))
        check("shapes: a DuckDB id explains why it is not a cluster", "no lifecycle" in get("/get", cluster_id="engine:duckdb").json()["message"])

        # ---- bodies
        for path in (*WRITES, "events"):
            for label, content in (("not JSON", b"not json"), ("empty", b""), ("a list", b"[]"), ("a string", b'"x"'), ("null", b"null"), ("a number", b"5"), ("cut off", b'{"a":')):
                check(f"bodies: /{path} with {label} is 400 MALFORMED_REQUEST", err(raw("/" + path, content), 400, "MALFORMED_REQUEST"))
        for path in (*WRITES[1:], "events"):
            check(f"bodies: /{path} without cluster_id is 400 and says so", err(post("/" + path, {}), 400, "INVALID_PARAMETER_VALUE", "cluster_id"))
            check(f"bodies: /{path} with a cluster_id that is not text is 400", err(post("/" + path, {"cluster_id": 5}), 400, "INVALID_PARAMETER_VALUE", "cluster_id"))
            check(f"bodies: /{path} with an unknown cluster is 404", err(post("/" + path, {"cluster_id": "engine:nope"}), 404, "RESOURCE_DOES_NOT_EXIST", "engine:nope"))

        # ---- create is refused before anything exists
        for bad, word in (({}, "cluster_name"), ({"cluster_name": 5}, "cluster_name"), ({"cluster_name": "bad name!"}, "cluster_name"), ({"cluster_name": ""}, "cluster_name"),
                          ({"cluster_name": "x" * 64}, "cluster_name"), *(({"cluster_name": "pool-x", "autotermination_minutes": v}, "autotermination_minutes")
                                                                         for v in (0, 1.5, "5", True, 1441, -3, []))):
            check(f"create: {str(bad)[:60]} is 400 naming {word}", err(post("/create", bad), 400, "INVALID_PARAMETER_VALUE", word))
        for field in UNSUPPORTED:
            check(f"create: {field} is 400 and named", err(post("/create", {"cluster_name": "unsupported-create", field: 1}), 400, "INVALID_PARAMETER_VALUE", field))
        check("create: spark_conf is 400 and says only the Spark engine takes it", err(post("/create", {"cluster_name": "unsupported-create", "spark_conf": {}}), 400, "INVALID_PARAMETER_VALUE", "spark_conf", "engine:spark"))
        two = post("/create", {"cluster_name": "unsupported-create", "num_workers": 2, "node_type_id": "m5.large", "zzz_unknown": 1})
        check("create: every unsupported field is named in one answer", err(two, 400, "INVALID_PARAMETER_VALUE", "num_workers", "node_type_id", "zzz_unknown"))
        check("create: the refusals created nothing", not pools.list_pools() and all(not i.startswith("serverless:") for i in [c["cluster_id"] for c in get("/list").json()["clusters"]]))

        # ---- an engine: chdb
        started = post("/start", {"cluster_id": "engine:chdb"})
        check("engine: start answers 200 {} and chdb is RUNNING", started.status_code == 200 and started.json() == {} and wait("engine:chdb", {"RUNNING"}) == "RUNNING", started.text)
        starts = len(audits("engine.start", "chdb"))
        check("engine: start is audited as engine.start by the caller", starts == 1 and audits("engine.start", "chdb")[0]["actor"] == admin_p["username"])
        again = post("/start", {"cluster_id": "engine:chdb"})
        check("engine: starting a RUNNING cluster is 200 {} and writes nothing", again.status_code == 200 and again.json() == {} and len(audits("engine.start", "chdb")) == starts)
        listed_chdb = next(c for c in get("/list").json()["clusters"] if c["cluster_id"] == "engine:chdb")
        check("engine: a running engine lists as RUNNING with its message", listed_chdb["state"] == "RUNNING" and listed_chdb["state_message"], str(listed_chdb))
        restarted = post("/restart", {"cluster_id": "engine:chdb"})
        check("engine: restart of a RUNNING cluster is 200 {} and it is RUNNING again", restarted.status_code == 200 and restarted.json() == {} and info("engine:chdb")["state"] == "RUNNING", restarted.text)
        check("engine: restart records the stop and the start the Compute page records", len(audits("engine.stop", "chdb")) == 1 and len(audits("engine.start", "chdb")) == starts + 1)
        ended = post("/delete", {"cluster_id": "engine:chdb"})
        check("engine: delete terminates it: 200 {} and TERMINATED", ended.status_code == 200 and ended.json() == {} and info("engine:chdb")["state"] == "TERMINATED", ended.text)
        stops = len(audits("engine.stop", "chdb"))
        check("engine: deleting a TERMINATED cluster is 200 {} and writes nothing", post("/delete", {"cluster_id": "engine:chdb"}).json() == {} and len(audits("engine.stop", "chdb")) == stops)
        check("engine: restart of a TERMINATED cluster does nothing (Databricks: only a RUNNING cluster restarts)",
              post("/restart", {"cluster_id": "engine:chdb"}).json() == {} and info("engine:chdb")["state"] == "TERMINATED" and len(audits("engine.start", "chdb")) == starts + 1)
        check("engine: an engine cannot be permanently deleted (400 naming cluster_id)", err(post("/permanent-delete", {"cluster_id": "engine:chdb"}), 400, "INVALID_PARAMETER_VALUE", "cluster_id", "/delete")
              and info("engine:chdb")["cluster_id"] == "engine:chdb")
        for field in UNSUPPORTED:
            check(f"engine: edit with {field} is 400 and named", err(post("/edit", {"cluster_id": "engine:chdb", field: 1}), 400, "INVALID_PARAMETER_VALUE", field))
        check("engine: edit with spark_conf on an engine without Spark settings, or autotermination_minutes, is 400",
              err(post("/edit", {"cluster_id": "engine:chdb", "spark_conf": {}}), 400, "INVALID_PARAMETER_VALUE", "spark_conf")
              and err(post("/edit", {"cluster_id": "engine:chdb", "autotermination_minutes": 30}), 400, "INVALID_PARAMETER_VALUE", "autotermination_minutes"))
        check("engine: edit cannot rename an engine, and sending its own name is accepted",
              err(post("/edit", {"cluster_id": "engine:chdb", "cluster_name": "other"}), 400, "INVALID_PARAMETER_VALUE", "cluster_name")
              and post("/edit", {"cluster_id": "engine:chdb", "cluster_name": info("engine:chdb")["cluster_name"]}).json() == {} and post("/edit", {"cluster_id": "engine:chdb"}).json() == {})
        for path in ("start", "restart", "delete", "permanent-delete"):
            check(f"engine: /{path} with an extra field is 400 and names it", err(post("/" + path, {"cluster_id": "engine:chdb", "node_type_id": "x"}), 400, "INVALID_PARAMETER_VALUE", "node_type_id"))
        check("engine: restart_user is refused", err(post("/restart", {"cluster_id": "engine:chdb", "restart_user": "x"}), 400, "INVALID_PARAMETER_VALUE", "restart_user"))
        check("engine: the refusals changed no state", info("engine:chdb")["state"] == "TERMINATED")

        # ---- engine events (chdb went RUNNING, stop, RUNNING, stop)
        asc = events("engine:chdb", order="ASC")
        types = [e["type"] for e in asc.json().get("events", [])]
        check("events: engine events in ascending order are RUNNING, TERMINATING, RUNNING, TERMINATING", asc.status_code == 200 and types == ["RUNNING", "TERMINATING", "RUNNING", "TERMINATING"], asc.text[:300])
        newest = events("engine:chdb").json()
        check("events: the default order is newest first, with total_count", [e["type"] for e in newest["events"]] == types[::-1] and newest["total_count"] == 4)
        check("events: every event has the cluster id, a millisecond timestamp and the user", all(e["cluster_id"] == "engine:chdb" and isinstance(e["timestamp"], int) and e["timestamp"] > 10 ** 12
                                                                                                and e["details"]["user"] == admin_p["username"] for e in newest["events"]))
        check("events: event_types filters", events("engine:chdb", event_types=["RUNNING"]).json()["total_count"] == 2)
        check("events: a time range after now is empty, before now has them", events("engine:chdb", start_time=10 ** 13).json()["events"] == []
              and events("engine:chdb", end_time=10 ** 13).json()["total_count"] == 4)
        first = events("engine:chdb", order="ASC", page_size=1).json()
        second = events("engine:chdb", order="ASC", page_size=1, page_token=first.get("next_page_token")).json()
        check("events: page_size and next_page_token page through them", len(first["events"]) == 1 and first["events"][0]["type"] == "RUNNING" and second["events"][0]["type"] == "TERMINATING"
              and "prev_page_token" in second)
        for label, bad, word in (("order", {"order": "UP"}, "order"), ("event_types", {"event_types": ["NOPE"]}, "event_types"), ("offset", {"offset": 1}, "offset"),
                                 ("page_token", {"page_token": "garbage"}, "page_token"), ("start_time", {"start_time": "x"}, "start_time"), ("unknown", {"zzz_unknown": 1}, "zzz_unknown")):
            check(f"events: a bad {label} is 400 and named", err(events("engine:chdb", **bad), 400, "INVALID_PARAMETER_VALUE", word))
        for who in ("viewer", "analyst", "editor"):
            check(f"events: {who} is refused by the gate (an event list is a POST, and the Clusters API asks engines.manage for POSTs): 403 PERMISSION_DENIED", gate_denied(events("engine:chdb", roles[who])))
        check("events: the Owner may, an Auditor (no write permission) is stopped by the gate", events("engine:chdb", owner).status_code == 200 and gate_denied(events("engine:chdb", auditor)))

        # ---- the Spark engine's settings (nothing is started: Spark's session opens on the first query)
        spark = info("engine:spark")
        defaults = {"spark.master": "local[*]", "spark.driver.memory": "2g", "spark.sql.shuffle.partitions": "8"}
        check("spark: get shows the real Spark settings as spark_conf and no spark_version while it is not running",
              spark["spark_conf"] == defaults and spark["state"] in ("TERMINATED", "ERROR") and "spark_version" not in spark, str(spark))
        configured = len(audits("engine.configure", "spark"))
        r = post("/edit", {"cluster_id": "engine:spark", "spark_conf": {"spark.sql.shuffle.partitions": "16"}})
        check("spark: edit changes the setting (200 {}) and get shows it", r.status_code == 200 and r.json() == {} and info("engine:spark")["spark_conf"] == {**defaults, "spark.sql.shuffle.partitions": "16"}, r.text)
        check("spark: edit is audited as engine.configure", len(audits("engine.configure", "spark")) == configured + 1 and audits("engine.configure", "spark")[0]["actor"] == admin_p["username"])
        check("spark: the same edit again changes and writes nothing", post("/edit", {"cluster_id": "engine:spark", "spark_conf": {"spark.sql.shuffle.partitions": 16}}).json() == {}
              and len(audits("engine.configure", "spark")) == configured + 1)
        before = info("engine:spark")["spark_conf"]
        for label, conf, word in (("an unknown key", {"spark.foo": "1"}, "spark_conf.spark.foo"), ("a master other than local", {"spark.master": "yarn"}, "spark_conf"),
                                  ("a shuffle count of 0", {"spark.sql.shuffle.partitions": "0"}, "spark_conf"), ("a shuffle count that is text", {"spark.sql.shuffle.partitions": "many"}, "spark_conf"),
                                  ("a value that is not text", {"spark.driver.memory": ["2g"]}, "spark_conf"), ("memory without a unit", {"spark.driver.memory": "lots"}, "spark_conf")):
            check(f"spark: {label} is 400 and named", err(post("/edit", {"cluster_id": "engine:spark", "spark_conf": conf}), 400, "INVALID_PARAMETER_VALUE", word))
        check("spark: spark_conf that is not an object is 400", err(post("/edit", {"cluster_id": "engine:spark", "spark_conf": "x"}), 400, "INVALID_PARAMETER_VALUE", "spark_conf"))
        check("spark: the refused edits changed nothing", info("engine:spark")["spark_conf"] == before and len(audits("engine.configure", "spark")) == configured + 1)
        rule = {"name": "check-clusters-policy", "cedar": "forbid (principal, action == Action::\"engine.configure\", resource);"}
        made = client.post("/api/policies/compute", headers=admin, json=rule)
        check("policy: admin creates a policy that forbids engine.configure", made.status_code == 201, made.text[:200])
        if made.status_code == 201:
            blocked = post("/edit", {"cluster_id": "engine:spark", "spark_conf": {"spark.sql.shuffle.partitions": "32"}})
            check("policy: edit is applied through the same compute policy as the Compute page (403 PERMISSION_DENIED naming it)", err(blocked, 403, "PERMISSION_DENIED", "check-clusters-policy"), blocked.text[:200])
            check("policy: the refused edit changed nothing", info("engine:spark")["spark_conf"] == before)
            check("policy: admin deletes it", client.delete(f"/api/policies/compute/{made.json()['id']}", headers=admin).status_code == 200)
            check("policy: without it the edit goes through", post("/edit", {"cluster_id": "engine:spark", "spark_conf": {"spark.sql.shuffle.partitions": "32"}}).json() == {}
                  and info("engine:spark")["spark_conf"]["spark.sql.shuffle.partitions"] == "32")

        # ---- serverless pools: create, start, edit, restart, delete
        created = post("/create", {"cluster_name": "check-pool", "autotermination_minutes": 30})
        pid = created.json().get("cluster_id", "serverless:") if created.status_code == 200 else "serverless:"
        pool_id = pid.removeprefix("serverless:")
        check("pool: create answers 200 {cluster_id: serverless:<id>} and nothing else", created.status_code == 200 and set(created.json()) == {"cluster_id"} and pool_id.startswith("sp_"), created.text)
        check("pool: it is a local pool made by the caller with the idle time given", pools.get_pool(pool_id)["kind"] == "local" and pools.get_pool(pool_id)["created_by"] == admin_p["username"]
              and pools.get_pool(pool_id)["config"]["idle_minutes"] == 30)
        check("pool: create is audited as serverless.pool_create and the start as serverless.pool_start", len(audits("serverless.pool_create", pool_id)) == 1 and len(audits("serverless.pool_start", pool_id)) == 1)
        check("pool: create launches it, as Databricks does: it reaches RUNNING", wait(pid, {"RUNNING"}) == "RUNNING", str(info(pid)))
        pool = info(pid)
        check("pool: get shows name, creator, idle time and start time, and invents nothing",
              pool["cluster_name"] == "check-pool" and pool["creator_user_name"] == admin_p["username"] and pool["autotermination_minutes"] == 30 and isinstance(pool["start_time"], int)
              and "terminated_time" not in pool and "node_type_id" not in pool and "spark_version" not in pool and set(pool) <= FIELDS and not any(k in pool for k in INVENTED), str(pool))
        check("pool: list has it after the engines", [c["cluster_id"] for c in get("/list").json()["clusters"]] == [*ids, pid] and listed_equal(get("/list").json()["clusters"], pid, pool))
        dup = post("/create", {"cluster_name": "CHECK-POOL"})
        check("pool: a second create with the same name is 400 RESOURCE_ALREADY_EXISTS (names are unique, so a repeated create makes no second cluster)",
              err(dup, 400, "RESOURCE_ALREADY_EXISTS", "CHECK-POOL") and len(pools.list_pools()) == 1)
        workers = len(pools.list_clusters(pool_id, include_down=True))
        starts = len(audits("serverless.pool_start", pool_id))
        check("pool: starting a RUNNING cluster is 200 {} and starts nothing", post("/start", {"cluster_id": pid}).json() == {} and len(pools.list_clusters(pool_id, include_down=True)) == workers
              and len(audits("serverless.pool_start", pool_id)) == starts)
        for field in UNSUPPORTED:
            check(f"pool: edit with {field} is 400 and named", err(post("/edit", {"cluster_id": pid, field: 1}), 400, "INVALID_PARAMETER_VALUE", field))
        check("pool: edit with spark_conf says only the Spark engine takes it", err(post("/edit", {"cluster_id": pid, "spark_conf": {"spark.master": "local"}}), 400, "INVALID_PARAMETER_VALUE", "spark_conf", "engine:spark"))
        check("pool: edit validates the idle time and the name", err(post("/edit", {"cluster_id": pid, "autotermination_minutes": 0}), 400, "INVALID_PARAMETER_VALUE", "autotermination_minutes")
              and err(post("/edit", {"cluster_id": pid, "cluster_name": "bad name"}), 400, "INVALID_PARAMETER_VALUE", "cluster_name"))
        updates = len(audits("serverless.pool_update", pool_id))
        r = post("/edit", {"cluster_id": pid, "cluster_name": "check-pool-renamed", "autotermination_minutes": 45})
        check("pool: edit renames it and changes the idle time (200 {})", r.status_code == 200 and r.json() == {} and info(pid)["cluster_name"] == "check-pool-renamed"
              and info(pid)["autotermination_minutes"] == 45 and pools.get_pool(pool_id)["config"]["idle_minutes"] == 45, r.text)
        check("pool: edit is audited as serverless.pool_update", len(audits("serverless.pool_update", pool_id)) == updates + 1)
        check("pool: the same edit again, or one that sends nothing new, changes and writes nothing", post("/edit", {"cluster_id": pid, "cluster_name": "check-pool-renamed", "autotermination_minutes": 45}).json() == {}
              and post("/edit", {"cluster_id": pid}).json() == {} and len(audits("serverless.pool_update", pool_id)) == updates + 1)
        check("pool: edit does not touch the running worker", info(pid)["state"] == "RUNNING")
        second = post("/create", {"cluster_name": "check-pool-two"})
        check("pool: a second pool is created and runs", second.status_code == 200 and wait(second.json()["cluster_id"], {"RUNNING"}) == "RUNNING", second.text)
        check("pool: renaming onto another pool's name is 400 RESOURCE_ALREADY_EXISTS", err(post("/edit", {"cluster_id": pid, "cluster_name": "Check-Pool-Two"}), 400, "RESOURCE_ALREADY_EXISTS", "Check-Pool-Two")
              and info(pid)["cluster_name"] == "check-pool-renamed")
        gone = post("/permanent-delete", {"cluster_id": second.json()["cluster_id"]})
        check("pool: permanent-delete removes a running pool: 200 {}, then it does not exist (404), also a second time",
              gone.status_code == 200 and gone.json() == {} and err(get("/get", cluster_id=second.json()["cluster_id"]), 404, "RESOURCE_DOES_NOT_EXIST")
              and err(post("/permanent-delete", {"cluster_id": second.json()["cluster_id"]}), 404, "RESOURCE_DOES_NOT_EXIST") and len(audits("serverless.pool_delete")) == 1)

        stops = len(audits("serverless.cluster_stop"))
        r = post("/restart", {"cluster_id": pid})
        check("pool: restart of a RUNNING cluster is 200 {} and it is RUNNING again", r.status_code == 200 and r.json() == {} and wait(pid, {"RUNNING"}) == "RUNNING", r.text)
        check("pool: restart stops the worker and starts the stopped one again (one worker, serverless.cluster_stop and serverless.pool_start audited)",
              len(pools.list_clusters(pool_id, include_down=True)) == workers and len(audits("serverless.cluster_stop")) == stops + 1 and len(audits("serverless.pool_start", pool_id)) == starts + 1)

        # ---- who may change anything (the pool and chdb exist)
        bodies = {"create": {"cluster_name": "denied-pool"}, "edit": {"cluster_id": pid, "autotermination_minutes": 5}, "start": {"cluster_id": "engine:chdb"},
                  "restart": {"cluster_id": pid}, "delete": {"cluster_id": pid}, "permanent-delete": {"cluster_id": pid}}
        for who, h in roles.items():
            check(f"permissions: {who} gets 403 PERMISSION_DENIED on every write", all(gate_denied(post("/" + w, bodies[w], h)) for w in WRITES))
            check(f"permissions: {who} may list and get", get("/list", h).status_code == 200 and get("/get", h, cluster_id=pid).status_code == 200)
            check(f"permissions: {who} cannot read a pool's events either, for the same reason", gate_denied(events(pid, h)))
        check("permissions: the refused writes changed nothing", info(pid)["state"] == "RUNNING" and info(pid)["autotermination_minutes"] == 45 and info("engine:chdb")["state"] == "TERMINATED"
              and len(pools.list_pools()) == 1)
        check("permissions: a token with compute.read lists and gets", get("/list", reader).status_code == 200 and get("/get", reader, cluster_id=pid).status_code == 200)
        check("permissions: ... but every write is 403, even for an administrator's token", all(gate_denied(post("/" + w, bodies[w], reader)) for w in WRITES))
        check("permissions: ... and the event list, a POST, is refused to a token with compute.read only", gate_denied(events(pid, reader)))
        check("permissions: the Owner starts chdb", post("/start", {"cluster_id": "engine:chdb"}, owner).json() == {} and info("engine:chdb")["state"] == "RUNNING")
        check("permissions: the Owner terminates it again", post("/delete", {"cluster_id": "engine:chdb"}, owner).json() == {} and info("engine:chdb")["state"] == "TERMINATED")
        check("permissions: both pools were created by the Admin and audited", len(audits("serverless.pool_create")) == 2)

        # ---- a task on the worker blocks termination, and nothing is cancelled
        worker = pools.list_clusters(pool_id)[0]
        run_id = pools.create_run(pool_id, "shell", "check task", admin_p["username"])
        pools.update_run(run_id, cluster_id=worker["id"], status="running")
        blocked = post("/delete", {"cluster_id": pid})
        check("pool: delete while a task runs on the worker is 400 INVALID_STATE and cancels nothing", err(blocked, 400, "INVALID_STATE", "run") and info(pid)["state"] == "RUNNING"
              and pools.get_run(run_id)["run"]["status"] == "running", blocked.text)
        check("pool: restart while a task runs is refused the same way", err(post("/restart", {"cluster_id": pid}), 400, "INVALID_STATE") and info(pid)["state"] == "RUNNING")
        check("pool: permanent-delete while a task runs is refused the same way", err(post("/permanent-delete", {"cluster_id": pid}), 400, "INVALID_STATE") and len(pools.list_pools()) == 1)
        pools.update_run(run_id, status="success")

        # ---- terminate
        stops = len(audits("serverless.cluster_stop"))
        r = post("/delete", {"cluster_id": pid})
        ended = info(pid)
        check("pool: delete terminates it: 200 {} and TERMINATED with a terminated_time", r.status_code == 200 and r.json() == {} and ended["state"] == "TERMINATED" and isinstance(ended.get("terminated_time"), int), r.text + str(ended))
        check("pool: delete is audited as serverless.cluster_stop", len(audits("serverless.cluster_stop")) == stops + 1)
        check("pool: deleting a TERMINATED cluster is 200 {} and writes nothing", post("/delete", {"cluster_id": pid}).json() == {} and len(audits("serverless.cluster_stop")) == stops + 1)
        check("pool: restart of a TERMINATED cluster does nothing", post("/restart", {"cluster_id": pid}).json() == {} and info(pid)["state"] == "TERMINATED")
        r = post("/start", {"cluster_id": pid})
        check("pool: start of a TERMINATED cluster is 200 {} and it runs again, on the stopped worker", r.status_code == 200 and r.json() == {} and wait(pid, {"RUNNING"}) == "RUNNING"
              and len(pools.list_clusters(pool_id, include_down=True)) == workers, r.text)
        check("pool: start by a second call at once changes nothing more", post("/start", {"cluster_id": pid}).json() == {})

        # ---- pool events
        asc = events(pid, order="ASC")
        kinds = [e["type"] for e in asc.json().get("events", [])]
        check("events: a pool's events begin with CREATING and hold STARTING, RUNNING, EDITED and TERMINATING", asc.status_code == 200 and kinds[:1] == ["CREATING"]
              and {"STARTING", "RUNNING", "EDITED", "TERMINATING"} <= set(kinds), str(kinds))
        check("events: they carry the cluster id and millisecond timestamps in order", all(e["cluster_id"] == pid and isinstance(e["timestamp"], int) for e in asc.json()["events"])
              and [e["timestamp"] for e in asc.json()["events"]] == sorted(e["timestamp"] for e in asc.json()["events"]))
        check("events: event_types and paging work for pools", events(pid, event_types=["EDITED"]).json()["total_count"] == kinds.count("EDITED")
              and len(events(pid, page_size=2).json()["events"]) == 2 and "next_page_token" in events(pid, page_size=2).json())

        # ---- clean up through the API, then the end state
        check("pool: permanent-delete removes the pool: 200 {}, 404 afterwards, and it leaves the list", post("/permanent-delete", {"cluster_id": pid}).json() == {}
              and err(get("/get", cluster_id=pid), 404, "RESOURCE_DOES_NOT_EXIST") and pid not in [c["cluster_id"] for c in get("/list").json()["clusters"]] and not pools.list_pools())
        check("pool: its events are gone with it (404)", err(events(pid), 404, "RESOURCE_DOES_NOT_EXIST"))
        check("audit: pool_create, pool_start, pool_update, cluster_stop and pool_delete were recorded by the caller",
              all(audits(a) and audits(a)[0]["actor"] == admin_p["username"] for a in ("serverless.pool_create", "serverless.pool_start", "serverless.pool_update", "serverless.cluster_stop", "serverless.pool_delete")))
        check("audit: engine.start, engine.stop and engine.configure were recorded", all(audits(a) for a in ("engine.start", "engine.stop", "engine.configure")))
    finally:
        client.post(BASE + "/delete", headers=admin, json={"cluster_id": "engine:chdb"})
        for leftover in pools.list_pools():
            service.delete_pool(leftover["id"], "check")

    print(f"\n{len(failures)} failure(s)" if failures else "\nall checks passed")
    return 1 if failures else 0


def listed_equal(clusters: list[dict], cid: str, expected: dict) -> bool:
    """The list entry of a cluster is the same object get returns."""
    return next((c for c in clusters if c["cluster_id"] == cid), None) == expected


if __name__ == "__main__":
    raise SystemExit(main())
