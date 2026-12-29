# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Executes one task bundle on a serverless worker. Standard library only: it runs on the worker's own Python
(the pool venv for a local worker, the cluster venv for a SkyPilot cluster), never in the API process.

Usage: runner.py <bundle dir>

The bundle holds `spec.json` and, for dbt tasks, a `project/` copy of the dbt project. Output is the task log on
stdout. Three line markers carry structured results back to the API (they are not shown in the log):

  @@RESULT {"columns": [...], "rows": [[...]], "truncated": bool}   SQL result, or {"error": "..."}
  @@artifact {"name": "...", "size": n, "data": "<base64>"}          a small output file (run_results.json ...)
  @@task_value {"name": "...", "value": ...}                          set by Python tasks through task_values.set

The process exit code is the task's outcome (0 success).
"""
import base64
import json
import math
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

ARTIFACT_LIMIT = 1_500_000
DBT_ARTIFACTS = ("run_results.json", "manifest.json", "sources.json", "catalog.json")

PYTHON_PREAMBLE = '''import builtins, json, os, runpy, sys
script = sys.argv[1]
sys.argv = [script] + sys.argv[2:]
class _TaskValues:
    def set(self, name, value):
        print("@@task_value " + json.dumps({"name": str(name), "value": value}), flush=True)
builtins.task_values = _TaskValues()
builtins.job_parameters = json.loads(os.environ.get("LAKEHOUSE_JOB_PARAMETERS", "{}"))
runpy.run_path(script, run_name="__main__")
'''


def say(text: str) -> None:
    print(text, flush=True)


def safe(v):
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "0x" + bytes(v).hex()
    if isinstance(v, dict):
        return {str(k): safe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [safe(x) for x in v]
    return str(v)


def emit_artifact(path: Path, name: str | None = None) -> None:
    size = path.stat().st_size
    if size > ARTIFACT_LIMIT:
        say(f"Artifact {name or path.name} is {size} bytes, over the {ARTIFACT_LIMIT} byte limit; not collected")
        return
    say("@@artifact " + json.dumps({"name": name or path.name, "size": size, "data": base64.b64encode(path.read_bytes()).decode()}))


def stream(argv: list[str], cwd: Path, env: dict[str, str]) -> int:
    proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1, errors="replace")
    assert proc.stdout is not None
    for line in proc.stdout:
        say(line.rstrip("\n"))
    return proc.wait()


def worker_env(spec: dict) -> dict[str, str]:
    bin_dir = str(Path(sys.executable).parent)
    env = dict(os.environ)
    env["PATH"] = bin_dir + os.pathsep + env.get("PATH", "")
    env["PYTHONUNBUFFERED"] = "1"
    env["DBT_SEND_ANONYMOUS_USAGE_STATS"] = "False"
    env["LAKEHOUSE_WORKER_DB"] = db_path(spec)
    return env


def db_path(spec: dict) -> str:
    path = os.path.expanduser(os.environ.get("LAKEHOUSE_WORKER_DB") or spec.get("db") or "~/.lakehouse/warehouse.duckdb")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    return path


def run_dbt(spec: dict, bundle: Path) -> int:
    project = bundle / "project"
    if not project.is_dir():
        say("Error: the bundle has no dbt project")
        return 2
    db = db_path(spec)
    (project / "profiles.yml").write_text(
        f"{spec['profile']}:\n  target: duckdb\n  outputs:\n    duckdb:\n      type: duckdb\n      path: {json.dumps(db)}\n      schema: main\n      threads: 4\n")
    dbt = str(Path(sys.executable).parent / "dbt")
    argv = [dbt, *spec["dbt_args"], "--target", "duckdb", "--project-dir", str(project), "--profiles-dir", str(project)]
    say(f"$ dbt {' '.join(spec['dbt_args'])}")
    say(f"Worker database: {db}")
    code = stream(argv, project, worker_env(spec))
    for name in DBT_ARTIFACTS:
        f = project / "target" / name
        if f.is_file() and (name == "run_results.json" or spec.get("collect_all")):
            emit_artifact(f)
    return code


def run_sql(spec: dict, bundle: Path) -> int:
    statement = spec["config"]["statement"]
    limit = int(spec.get("row_limit") or 1000)
    db = db_path(spec)
    try:
        import duckdb

        con = duckdb.connect(db)
        try:
            cur = con.execute(statement)
            if cur.description is None:
                out = {"columns": [], "rows": [], "truncated": False}
            else:
                cols = [d[0] for d in cur.description]
                rows = cur.fetchmany(limit + 1)
                out = {"columns": cols, "rows": [[safe(v) for v in r] for r in rows[:limit]], "truncated": len(rows) > limit}
        finally:
            con.close()
    except Exception as e:  # noqa: BLE001 - every DuckDB failure is reported to the caller as text
        out = {"error": str(e).strip()}
    say("@@RESULT " + json.dumps(out, default=str))
    return 1 if "error" in out else 0


def run_shell(spec: dict, bundle: Path) -> int:
    say(f"$ {spec['config']['command']}")
    return stream(["bash", "-c", spec["config"]["command"]], bundle, worker_env(spec))


def run_python(spec: dict, bundle: Path) -> int:
    script = bundle / "lh_task"
    script.write_text(str(spec["config"]["code"]))
    runner = bundle / "lh_python_runner"
    runner.write_text(PYTHON_PREAMBLE)
    env = worker_env(spec)
    env["LAKEHOUSE_JOB_PARAMETERS"] = json.dumps(spec.get("parameters") or {})
    argv = [sys.executable, str(runner), str(script), *[str(a) for a in spec["config"].get("parameters") or []]]
    return stream(argv, bundle, env)


RUNNERS = {"dbt": run_dbt, "sql": run_sql, "shell": run_shell, "python": run_python}


def main() -> int:
    bundle = Path(sys.argv[1]).resolve()
    spec = json.loads((bundle / "spec.json").read_text())
    kind = spec["type"]
    if kind not in RUNNERS:
        say(f"Error: unsupported task type {kind}")
        return 2
    say(f"Runner started: {kind} task, Python {sys.version.split()[0]}")
    return RUNNERS[kind](spec, bundle)


if __name__ == "__main__":
    raise SystemExit(main())
