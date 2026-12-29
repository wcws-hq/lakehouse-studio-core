# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The CLI and SDK against an isolated server with authentication off."""
import csv
import io
import json
import plistlib
import sys
import time

import pytest

from lakehouse_sdk import Client, NotFound


def test_doctor_passes_and_reports_the_server(cli):
    r = cli("doctor")
    assert r.code == 0, r.out + r.err
    lines = r.out.splitlines()
    assert not any(line.startswith("FAIL") for line in lines)
    assert any(line.startswith("PASS") and "server" in line and "/api/health answers ok" in line for line in lines)
    assert any(line.startswith("PASS") and "authentication" in line and "sign-in is off" in line for line in lines)
    assert any(line.startswith("PASS") and "api version" in line and "Lakehouse Studio" in line for line in lines)
    as_json = json.loads(cli("doctor", "--json").out)
    assert {c["name"] for c in as_json} >= {"python", "config file", "server", "authentication", "environment", "api version", "tool: java", "tool: pnpm"}
    assert {c["status"] for c in as_json} <= {"PASS", "WARN", "FAIL", "SKIP"}


def test_doctor_fails_with_exit_1_when_nothing_listens(cli):
    r = cli("doctor", "--url", "http://127.0.0.1:9")
    assert r.code == 1
    assert any(line.startswith("FAIL") and "server" in line and "not reachable" in line for line in r.out.splitlines())
    assert "SKIP  authentication" in r.out


def test_doctor_fails_for_an_unknown_environment(cli):
    r = cli("doctor", "--env", "nope")
    assert r.code == 1 and "FAIL  environment" in r.out and "'nope' does not exist" in r.out


def test_query_table_csv_json(cli):
    sql = "select 1 as id, 'a,b' as name, null as missing"
    table = cli("query", sql)
    assert table.code == 0 and "┃ id" in table.out and "a,b" in table.out and "NULL" in table.out and "1 row in" in table.err
    rows = list(csv.reader(io.StringIO(cli("query", sql, "--format", "csv").out)))
    assert rows == [["id", "name", "missing"], ["1", "a,b", ""]]
    assert json.loads(cli("query", sql, "--format", "json").out) == [{"id": 1, "name": "a,b", "missing": None}]
    assert json.loads(cli("--json", "query", sql).out) == [{"id": 1, "name": "a,b", "missing": None}]


def test_query_sources_and_limits(cli, tmp_path):
    f = tmp_path / "q.sql"
    f.write_text("select 7 as seven")
    assert json.loads(cli("query", "--file", str(f), "--format", "json").out) == [{"seven": 7}]
    assert json.loads(cli("query", "--stdin", "--format", "json", stdin="select 8 as eight").out) == [{"eight": 8}]
    cut = cli("query", "select * from range(10)", "--limit", "3", "--format", "csv")
    assert len(cut.out.strip().splitlines()) == 4 and "Result cut at 3 rows" in cut.err
    engine = cli("query", "select 1 as x", "--engine", "duckdb", "--schema", "main", "--format", "csv")
    assert engine.code == 0 and engine.out.split() == ["x", "1"]


def test_query_usage_and_sql_errors_have_their_exit_codes(cli):
    assert cli("query").code == 2
    assert cli("query", "select 1", "--stdin", stdin="select 2").code == 2
    assert cli("query", "select 1", "--format", "xml").code == 2
    bad = cli("query", "selec 1")
    assert bad.code == 1 and bad.err.startswith("error:") and "syntax error" in bad.err.lower()  # Databricks style: [PARSE_SYNTAX_ERROR] Syntax error at or near ...
    assert cli("query", "select 1", "--url", "http://127.0.0.1:9").code == 1


def test_catalog_ls_and_describe(cli, lh):
    lh.query("create or replace table warehouse.main.sdk_t as select 1 as id, 'x' as label")
    top = json.loads(cli("--json", "catalog", "ls").out)
    assert "warehouse" in [c["name"] for c in top]
    schemas = json.loads(cli("--json", "catalog", "ls", "warehouse").out)
    assert [s["name"] for s in schemas if s["kind"] == "schema"] == ["main"]
    tables = cli("catalog", "ls", "warehouse.main")
    assert tables.code == 0 and "sdk_t" in tables.out and "table" in tables.out
    d = cli("catalog", "describe", "warehouse.main.sdk_t")
    assert d.code == 0 and "warehouse.main.sdk_t" in d.out and "INTEGER" in d.out and "label" in d.out
    assert json.loads(cli("--json", "catalog", "describe", "warehouse.main.sdk_t").out)["kind"] == "table"
    assert "sdk_t" in cli("catalog", "describe", "warehouse.main").out
    missing = cli("catalog", "ls", "nope")
    assert missing.code == 1 and "does not exist" in missing.err
    assert cli("catalog", "ls", "a.b.c").code == 1


def test_environments_list_and_switch_save_the_profile(cli, lh):
    listed = json.loads(cli("--json", "env", "list").out)
    assert [e["slug"] for e in listed] == ["dev"] and listed[0]["current"] == "*"
    assert "dev" in cli("env", "list").out
    created = lh.call("POST", "/api/environments", json={"name": "Sdk Stage", "slug": "sdk-stage", "template": "empty", "run_schedulers": False})
    assert created["slug"] == "sdk-stage"
    switched = cli("env", "switch", "sdk-stage")
    assert switched.code == 0 and "sdk-stage" in switched.err
    assert 'env = "sdk-stage"' in cli.config.read_text() and oct(cli.config.stat().st_mode & 0o777) == "0o600"
    assert "sdk-stage" in cli("whoami").out
    assert cli("env", "switch", "missing").code == 1
    cli("env", "switch", "dev")
    assert json.loads(cli("--json", "whoami").out)["environment"] == "dev"
    assert json.loads(cli("--json", "--env", "sdk-stage", "whoami").out)["environment"] == "sdk-stage"
    assert cli("--env", "typo", "query", "select 1").code == 1  # an unknown environment is an error, never the default one


def test_jobs_list_run_status_logs(cli, lh):
    job = lh.call("POST", "/api/jobs", json={"name": "sdk-job", "tasks": [{"task_key": "t1", "type": "sql", "config": {"statement": "select 42 as answer"}}]})
    assert "sdk-job" in cli("jobs", "list").out
    assert json.loads(cli("--json", "jobs", "list", "-q", "sdk").out)[0]["id"] == job["id"]
    run = cli("jobs", "run", "sdk-job", "--wait")
    assert run.code == 0 and "success" in run.err
    started = cli("jobs", "run", str(job["id"]))
    run_id = started.out.strip()
    assert run_id.isdigit()
    done = cli("jobs", "run", "sdk-job", "--wait", "--json")
    final = json.loads(done.out)
    assert final["status"] == "success"
    status = cli("jobs", "status", str(final["id"]))
    assert status.code == 0 and "sdk-job" in status.out and "t1" in status.out and "success" in status.out
    logs = cli("jobs", "logs", str(final["id"]))
    assert logs.code == 0 and "select 42 as answer" in logs.out
    assert "select 42" in cli("jobs", "logs", str(final["id"]), "--task", "t1", "--follow").out
    assert cli("jobs", "run", "no-such-job").code == 1
    assert cli("jobs", "run", "sdk-job", "--param", "oops").code == 2
    assert "sdk-job" not in cli("jobs", "list", "-q", "zzz").out


def test_jobs_wait_exits_1_when_the_run_fails(cli, lh):
    lh.call("POST", "/api/jobs", json={"name": "sdk-fails", "tasks": [{"task_key": "t", "type": "sql", "config": {"statement": "select * from missing_table_xyz"}}]})
    r = cli("jobs", "run", "sdk-fails", "--wait")
    assert r.code == 1 and "failed" in r.err


def test_dbt_build_streams_and_polls(cli):
    streamed = cli("dbt", "build")
    assert streamed.code == 0, streamed.out + streamed.err
    assert "Running with dbt=" in streamed.out and "dbt build success" in streamed.err
    polled = cli("dbt", "run", "--poll", "--select", "tag:none")
    assert polled.code == 0 and "dbt run success" in polled.err
    detached = cli("dbt", "test", "--detach")
    assert detached.code == 0 and "started" in detached.err
    assert cli("dbt", "test", "--full-refresh").code == 2
    assert cli("dbt", "run", "--vars", "[not, a, mapping]").code == 1


def test_export_writes_files_and_refuses_writes(cli, lh, tmp_path):
    out = tmp_path / "rows.csv"
    r = cli("export", "select * from range(3) t(n)", "-o", str(out))
    assert r.code == 0 and out.read_text().splitlines() == ["n", "0", "1", "2"] and not list(tmp_path.glob("*.part"))
    j = tmp_path / "rows.json"
    assert cli("export", "select 1 as a", "-o", str(j), "--format", "json").code == 0 and json.loads(j.read_text()) == [{"a": 1}]
    denied = cli("export", "create table nope as select 1", "-o", str(tmp_path / "x.csv"))
    assert denied.code == 1 and "would change data" in denied.err and not (tmp_path / "x.csv").exists()
    meta = lh.export("select 1 as a", tmp_path / "sdk.csv", max_rows=1)
    assert meta["bytes"] > 0 and meta["truncated"] is False


def test_graph_path_and_impact(cli, lh):
    lh.query("create or replace table warehouse.main.sdk_src as select 1 as id, 2 as amount")
    lh.query("create or replace view warehouse.main.sdk_view as select id, amount from warehouse.main.sdk_src")
    lh.call("POST", "/api/graph/refresh")
    deadline = time.monotonic() + 60
    while lh.call("GET", "/api/graph/status")["running"]:
        assert time.monotonic() < deadline, "the graph build did not finish"
        time.sleep(0.5)
    path = cli("graph", "path", "warehouse.main.sdk_src", "warehouse.main.sdk_view", "-k", "1")
    assert path.code == 0 and "warehouse.main.sdk_view (view) derives from warehouse.main.sdk_src (table)" in path.out
    assert json.loads(cli("--json", "graph", "path", "warehouse.main.sdk_src", "warehouse.main.sdk_view").out)["paths"][0]["mode"] == "lineage"
    impact = cli("graph", "impact", "warehouse.main.sdk_src")
    assert impact.code == 0 and "warehouse.main.sdk_view (view)" in impact.out and "breaks" in impact.out
    column = json.loads(cli("--json", "graph", "impact", "warehouse.main.sdk_src", "--column", "amount", "--change", "rename").out)
    assert column["change"] == "rename" and any("sdk_view" in a["node"]["fqn"] for a in column["affected"])
    up = json.loads(cli("--json", "graph", "impact", "warehouse.main.sdk_view", "--direction", "up").out)
    assert up["direction"] == "up" and any(a["node"]["fqn"] == "warehouse.main.sdk_src" for a in up["affected"])
    missing = cli("graph", "impact", "no_such_asset")
    assert missing.code == 1 and "not in the knowledge graph" in missing.err
    assert cli("graph", "impact", "warehouse.main.sdk_src", "--change", "explode").code == 2


def test_vyx_without_spaces_is_a_clear_error(cli):
    r = cli("vyx", "ask", "how many orders?")
    assert r.code == 1 and "no Vyx spaces" in r.err


def test_assets_apply_and_promote_between_environments(cli, lh, tmp_path):
    if "sdk-promo" not in [e["slug"] for e in lh.environments()["items"]]:
        lh.call("POST", "/api/environments", json={"name": "Sdk Promo", "slug": "sdk-promo", "template": "empty", "protected": True, "run_schedulers": False})
    lh.call("POST", "/api/jobs", json={"name": "sdk-promoted", "tasks": [{"task_key": "t", "type": "sql", "config": {"statement": "select 5"}}]})
    kinds = json.loads(cli("--json", "assets", "kinds").out)
    assert "jobs" in [k["id"] for k in kinds]
    bundle = tmp_path / "bundle.json"
    assert cli("assets", "export", "--kinds", "jobs", "--only", "jobs:sdk-promoted", "-o", str(bundle)).code == 0
    items = json.loads(bundle.read_text())["items"]
    assert [(i["kind"], i["name"]) for i in items] == [("jobs", "sdk-promoted")]

    dry = cli("--env", "sdk-promo", "apply", str(bundle), "--dry-run")
    assert dry.code == 0 and "created" in dry.out
    assert "sdk-promoted" not in cli("--env", "sdk-promo", "jobs", "list").out
    assert "created" in cli("--env", "sdk-promo", "apply", str(bundle)).out
    assert "unchanged" in cli("--env", "sdk-promo", "apply", str(bundle)).out
    assert cli("apply", str(tmp_path / "missing.json")).code == 2
    (tmp_path / "bad.json").write_text('{"items": [{"nope": 1}]}')
    assert cli("apply", str(tmp_path / "bad.json")).code == 1

    lh.call("POST", "/api/jobs", json={"name": "sdk-promoted-2", "tasks": [{"task_key": "t", "type": "sql", "config": {"statement": "select 6"}}]})
    preview = cli("promote", "--from", "dev", "--to", "sdk-promo", "--kinds", "jobs", "--only", "jobs:sdk-promoted-2", "--preview")
    assert preview.code == 0 and "sdk-promoted-2" in preview.out and "1 new" in preview.err
    needs_name = cli("promote", "--from", "dev", "--to", "sdk-promo", "--kinds", "jobs", "--only", "jobs:sdk-promoted-2")
    assert needs_name.code == 1 and "--confirm" in needs_name.err
    done = cli("promote", "--from", "dev", "--to", "sdk-promo", "--kinds", "jobs", "--only", "jobs:sdk-promoted-2", "--confirm", "sdk-promo", "--json")
    result = json.loads(done.out)
    assert done.code == 0 and result["status"] == "applied" and result["counts"]["created"] == 1
    assert "sdk-promoted-2" in cli("--env", "sdk-promo", "jobs", "list").out
    history = json.loads(cli("--json", "promotions", "list").out)
    assert history[0]["id"] == result["id"]
    back = cli("promotions", "rollback", result["id"], "--confirm", "sdk-promo")
    assert back.code == 0
    assert "sdk-promoted-2" not in cli("--env", "sdk-promo", "jobs", "list").out
    assert cli("promote", "--from", "dev", "--to", "dev", "--kinds", "jobs").code == 1


def test_tokens_with_authentication_off(cli):
    created = json.loads(cli("--json", "tokens", "create", "-c", "from the tests", "--preset", "analyst", "--expires", "1d").out)
    assert created["token"].startswith("lks_") and created["comment"] == "from the tests"
    listed = json.loads(cli("--json", "tokens", "list").out)
    assert created["id"] in [t["id"] for t in listed] and all("token" not in t for t in listed)
    assert cli("tokens", "revoke", created["id"]).code == 0
    assert created["id"] not in [t["id"] for t in json.loads(cli("--json", "tokens", "list").out)]
    assert cli("tokens", "revoke", created["id"]).code == 1


def test_generated_client_shares_the_connection_and_environment(open_server):
    from lakehouse_sdk._generated.lakehouse_api.api.sql import execute_api_sql_execute_post
    from lakehouse_sdk._generated.lakehouse_api.models import SqlRequest
    with Client(open_server.url, env="dev") as lh:
        result = execute_api_sql_execute_post.sync(client=lh.api, body=SqlRequest(statement="select 3 as three"))
        assert result["rows"] == [[3]]  # the route's response is untyped in the OpenAPI document, so the generated function returns the decoded JSON
        lh.env = "dev"
        assert lh.api.get_httpx_client() is lh._http
        with pytest.raises(NotFound):
            Client(open_server.url, env="no-such-env").call("GET", "/api/catalog/engines")


def test_service_install_print_renders_the_checkouts_unit_files(cli):
    plist = cli("service", "install", "--print")
    assert plist.code == 0
    parsed = plistlib.loads(plist.out.encode())
    assert parsed["Label"] == "com.lakehouse.studio" and parsed["ProgramArguments"][0].endswith("scripts/start-prod.sh")
    unit = cli("service", "install", "--print", "--platform", "linux")
    assert unit.code == 0 and "[Service]" in unit.out and "ExecStart=" in unit.out and "WantedBy=default.target" in unit.out
    assert cli("service", "install", "--print", "--root", "/nonexistent").code == 1


def test_service_commands_on_a_machine_without_the_service(cli, tmp_path):
    home = {"HOME": str(tmp_path)}  # nothing is installed under this home, so no launchctl or systemctl call is made
    r = cli("service", "status", env=home)
    assert r.code == 1 and "not installed" in r.out and "running" in r.out
    for command in ("start", "stop"):
        r = cli("service", command, env=home)
        assert r.code == 1 and "not installed" in r.err
    assert cli("service", "uninstall", env=home).code == 0
    other = "linux" if sys.platform == "darwin" else "macos"
    for command in ("status", "start", "stop", "uninstall"):
        assert cli("service", command, "--platform", other, env=home).code == 1
