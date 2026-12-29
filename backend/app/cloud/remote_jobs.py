# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Run job tasks (dbt, SQL, Python, shell) on a Lakehouse worker host over SSH.

Called by app.routers.jobs for tasks whose config carries `run_on: {"host": <connection id>, "dbt_target": ...}`.
Tasks without run_on never reach this module.
"""
import json
import secrets
import shlex
import threading
from pathlib import Path
from typing import Any, Callable

from app.cloud import bootstrap, hosts, ssh, vault
from app.engines import EngineError, QueryResult, get_engine, remote_postgres
from app.routers import dbt as dbt_router
from app.stores import cloud as store
from app.stores.settings import NotFound, record_audit

SQL_RUNNER = Path(__file__).resolve().parent / "scripts" / "sql_runner.py"
PROJECT_EXCLUDE = ("target", "logs", "dbt_packages", ".venv", "__pycache__", "profiles.yml", "*.duckdb", "*.duckdb.wal")
SQL_ENGINES = ("duckdb", "postgres")
DBT_TARGETS = ("duckdb", "postgres")
PG_SCHEMA = "analytics"


class RemoteJobError(Exception):
    """A user-visible reason a task cannot run on its host."""


# ---------------------------------------------------------------- validation

def check_run_on(task_key: str, task_type: str, config: dict[str, Any]) -> dict[str, Any]:
    """Validate a task's run_on against the host's capabilities and return its normalised form. Raises ValueError."""
    run_on = config.get("run_on")
    if not isinstance(run_on, dict) or not isinstance(run_on.get("host"), str) or not run_on["host"]:
        raise ValueError(f"task '{task_key}': run_on needs a host id")
    cid = run_on["host"]
    try:
        conn = store.get_connection(cid)
    except NotFound as e:
        raise ValueError(f"task '{task_key}': host '{cid}' does not exist") from e
    if conn["provider"] != "custom":
        raise ValueError(f"task '{task_key}': '{conn['name']}' is a cloud account, not an SSH host; choose a host")
    caps = hosts.capabilities(cid)
    target = run_on.get("dbt_target") or None
    if target is not None and (target not in DBT_TARGETS or task_type != "dbt"):
        raise ValueError(f"task '{task_key}': dbt_target applies to dbt tasks only and must be duckdb or postgres")
    if task_type == "dbt":
        if not caps["dbt"]:
            raise ValueError(f"task '{task_key}': host '{conn['name']}' has no dbt worker. Bootstrap the duckdb component on the host page first")
        if target and not caps[target]:
            raise ValueError(f"task '{task_key}': host '{conn['name']}' has no {target} worker to use as the dbt target")
    elif task_type == "sql":
        engine = config.get("engine") or "duckdb"
        if engine not in SQL_ENGINES:
            raise ValueError(f"task '{task_key}': SQL tasks on a host use the engine duckdb or postgres, not '{engine}'")
        if not caps[engine]:
            raise ValueError(f"task '{task_key}': host '{conn['name']}' has no {engine} worker. Bootstrap it on the host page first")
    elif not caps["shell"]:
        raise ValueError(f"task '{task_key}': host '{conn['name']}' cannot run {task_type} tasks: {caps.get('reason') or 'not ready'}")
    return {"host": cid, "dbt_target": target}


def banner(run_on: dict[str, Any]) -> str:
    conn = store.get_connection(run_on["host"])
    return f"Running on host {conn['name']} ({conn['config'].get('host', '?')})"


# ---------------------------------------------------------------- helpers

def _host(run_on: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    try:
        conn = store.get_connection(run_on["host"])
    except NotFound as e:
        raise RemoteJobError("The host this task runs on no longer exists") from e
    return run_on["host"], conn["name"], (store.get_worker(run_on["host"]) or {}).get("components") or {}


def _secret_maps(cid: str) -> tuple[dict[str, Any], ...]:
    return store.secret_values(cid), store.worker_secrets(cid)


def _failure(cid: str, name: str, e: Exception) -> str:
    text = vault.redact(str(e), *_secret_maps(cid))
    if isinstance(e, ssh.SSHError):
        return f"SSH to host {name} failed ({e.code}): {text}"
    return text


def _quoted(argv: list[str]) -> str:
    return " ".join(shlex.quote(a) for a in argv)


def _session(cid: str, name: str) -> ssh.Session:
    try:
        return ssh.session(cid)
    except ssh.SSHError as e:
        raise RemoteJobError(_failure(cid, name, e)) from e


def _finish(code: int, what: str) -> tuple[bool, str | None]:
    if code == 0:
        return True, None
    if code == 130:
        return False, "Cancelled"
    if code == 124:
        return False, f"{what} timed out"
    return False, f"{what} exited with code {code}"


# ---------------------------------------------------------------- dbt

def _profiles(cid: str, comps: dict[str, Any], wanted: str | None, home: str) -> tuple[str, str]:
    outputs: dict[str, dict[str, Any]] = {}
    duck = comps.get("duckdb")
    if duck and duck.get("installed"):
        outputs["duckdb"] = {"type": "duckdb", "path": duck["database"], "schema": "main", "threads": 4}
    pg = comps.get("postgres")
    if pg and pg.get("installed"):
        password = store.worker_secrets(cid).get("postgres_password")
        if not password:
            raise RemoteJobError("No PostgreSQL password is stored for this host. Re-run the postgres bootstrap.")
        outputs["postgres"] = {"type": "postgres", "host": "127.0.0.1", "port": pg["port"], "user": pg["user"], "password": password,
                               "dbname": pg["database"], "schema": PG_SCHEMA, "threads": 4}
    target = wanted or ("duckdb" if "duckdb" in outputs else "postgres")
    if target not in outputs:
        raise RemoteJobError(f"The dbt target '{target}' is not available on this host: its {target} worker is not installed.")
    return target, bootstrap.profile_yaml(target, outputs)


def _label(run_on: dict[str, Any]) -> str:
    try:
        return store.get_connection(run_on["host"])["name"]
    except NotFound:
        return run_on["host"]


def run_dbt(config: dict[str, Any], line: Callable[[str], None], cancel: threading.Event) -> tuple[bool, str | None]:
    run_on = config["run_on"]
    try:
        cid, name, comps = _host(run_on)
        duck = comps.get("duckdb")
        if not duck or not duck.get("installed") or not duck.get("dbt_path"):
            raise RemoteJobError(f"Host {name} has no dbt worker. Bootstrap the duckdb component first.")
        spec = dbt_router.DbtSpec.model_validate(config)
        maps = _secret_maps(cid)
        safe = lambda text: line(vault.redact(text, *maps))  # noqa: E731 - one-line log wrapper
        sess = _session(cid, name)
        project = f"{bootstrap.remote_home(sess)}/.lakehouse/projects/lakehouse"
        safe(f"Syncing the dbt project to {project}")
        sess.sync_dir(dbt_router.DBT_DIR, project, exclude=PROJECT_EXCLUDE, on_line=lambda s: safe(s) if s.startswith("sync complete") else None)
        target, profiles = _profiles(cid, comps, run_on.get("dbt_target"), project)
        sess.put_bytes(profiles.encode(), f"{project}/profiles.yml", 0o600)
        safe(f"Generated profiles.yml with target {target}")
        # Same argv as the local runner, pointed at the host: build_argv ends with "--project-dir X --profiles-dir X".
        local = dbt_router.build_argv(spec)
        argv = [duck["dbt_path"], *local[1:-4], "--target", target, "--project-dir", project, "--profiles-dir", project]
        command = f"cd {shlex.quote(project)} && env DBT_SEND_ANONYMOUS_USAGE_STATS=False PYTHONUNBUFFERED=1 {_quoted(argv)}"
        safe(f"$ dbt {' '.join(argv[1:-4])}")
        r = sess.exec(command, on_line=safe, cancel=cancel)
        ok, err = _finish(r.code, f"dbt {spec.command}")
        return ok, err
    except (RemoteJobError, ssh.SSHError) as e:
        text = _failure(run_on["host"], _label(run_on), e) if isinstance(e, ssh.SSHError) else str(e)
        line(f"Error: {text}")
        return False, text


# ---------------------------------------------------------------- shell

def run_shell(config: dict[str, Any], line: Callable[[str], None], cancel: threading.Event) -> tuple[bool, str | None]:
    run_on = config["run_on"]
    try:
        cid, name, _ = _host(run_on)
        maps = _secret_maps(cid)
        sess = _session(cid, name)
        script = f'export PATH="$HOME/.lakehouse/worker/venv/bin:$HOME/.local/bin:$PATH"; cd "$HOME" && {config["command"]}'
        r = sess.exec(f"bash -c {shlex.quote(script)}", on_line=lambda s: line(vault.redact(s, *maps)), cancel=cancel)
        return _finish(r.code, "The command")
    except (RemoteJobError, ssh.SSHError) as e:
        text = _failure(run_on["host"], _label(run_on), e) if isinstance(e, ssh.SSHError) else str(e)
        line(f"Error: {text}")
        return False, text


# ---------------------------------------------------------------- python

# Runs a script with the job's parameters and a task_values helper defined, like the local Python kernel provides.
PYTHON_RUNNER = '''import builtins, json, os, runpy, sys
script = sys.argv[1]
sys.argv = [script] + sys.argv[2:]
class _TaskValues:
    def set(self, name, value):
        print("@@task_value " + json.dumps({"name": str(name), "value": value}), flush=True)
builtins.task_values = _TaskValues()
builtins.job_parameters = json.loads(os.environ.get("LAKEHOUSE_JOB_PARAMETERS", "{}"))
runpy.run_path(script, run_name="__main__")
'''


def run_python(config: dict[str, Any], parameters: dict[str, str], line: Callable[[str], None], cancel: threading.Event) -> tuple[bool, str | None]:
    run_on = config["run_on"]
    try:
        cid, name, _ = _host(run_on)
        maps = _secret_maps(cid)
        sess = _session(cid, name)
        jobs = f"{bootstrap.remote_home(sess)}/.lakehouse/jobs"
        made = sess.run(f"umask 077; mkdir -p {shlex.quote(jobs)}")
        if made.code != 0:
            raise RemoteJobError(f"Could not create {jobs} on {name}: {made.output.strip()[:200]}")
        stem = secrets.token_hex(6)
        runner, script = f"{jobs}/python_runner.py", f"{jobs}/script-{stem}.py"
        sess.put_bytes(PYTHON_RUNNER.encode(), runner, 0o700)
        sess.put_bytes(str(config["code"]).encode(), script, 0o600)
        argv = [str(a) for a in config.get("parameters") or []]
        command = (f'export PATH="$HOME/.lakehouse/worker/venv/bin:$HOME/.local/bin:$PATH"; cd "$HOME" && '
                   f"LAKEHOUSE_JOB_PARAMETERS={shlex.quote(json.dumps(parameters))} python3 {_quoted([runner, script, *argv])}")
        try:
            r = sess.exec(f"bash -c {shlex.quote(command)}", on_line=lambda s: line(vault.redact(s, *maps)), cancel=cancel)
        finally:
            sess.run(f"rm -f {shlex.quote(script)}")
        return _finish(r.code, "The Python script")
    except (RemoteJobError, ssh.SSHError) as e:
        text = _failure(run_on["host"], _label(run_on), e) if isinstance(e, ssh.SSHError) else str(e)
        line(f"Error: {text}")
        return False, text


# ---------------------------------------------------------------- sql

class RemoteDuckDB:
    """The worker's DuckDB file, queried with the host's venv python over SSH. Implements the Engine surface a SQL task needs."""

    def __init__(self, connection_id: str, host_name: str, database: str, python: str, cancel: threading.Event):
        self.connection_id, self.host_name, self.database, self.python, self.cancel = connection_id, host_name, database, python, cancel
        self.name = f"duckdb on {host_name}"

    def execute(self, statement: str, row_limit: int = 1000) -> QueryResult:
        try:
            sess = ssh.session(self.connection_id)
            jobs = f"{bootstrap.remote_home(sess)}/.lakehouse/jobs"
            made = sess.run(f"umask 077; mkdir -p {shlex.quote(jobs)}")
            if made.code != 0:
                raise EngineError(f"Could not create {jobs} on {self.host_name}: {made.output.strip()[:200]}")
            runner = f"{jobs}/sql_runner.py"
            statement_file = f"{jobs}/statement-{secrets.token_hex(6)}.sql"
            sess.put_bytes(SQL_RUNNER.read_bytes(), runner, 0o700)
            sess.put_bytes(statement.encode(), statement_file, 0o600)
            lines: list[str] = []
            try:
                r = sess.exec(_quoted([self.python, runner, self.database, statement_file, str(row_limit)]), on_line=lines.append, cancel=self.cancel)
            finally:
                sess.run(f"rm -f {shlex.quote(statement_file)}")
        except ssh.SSHError as e:
            raise EngineError(_failure(self.connection_id, self.host_name, e)) from e
        if r.code == 130:
            raise EngineError("Cancelled")
        payload = next((ln[len("@@RESULT "):] for ln in reversed(lines) if ln.startswith("@@RESULT ")), None)
        if payload is None:
            raise EngineError(f"DuckDB on {self.host_name} produced no result (exit code {r.code}): {' '.join(lines)[-300:]}")
        try:
            out = json.loads(payload)
        except json.JSONDecodeError as e:
            raise EngineError(f"The result from {self.host_name} was cut off. Select fewer columns or rows.") from e
        if "error" in out:
            raise EngineError(out["error"])
        return QueryResult(out["columns"], out["rows"], out["truncated"])

    def schemas(self) -> list[dict[str, str]]:
        raise EngineError("catalog browsing is not available for the remote DuckDB task engine")

    def tables(self, schema: str) -> list[dict[str, str]]:
        raise EngineError("catalog browsing is not available for the remote DuckDB task engine")

    def columns(self, schema: str, table: str) -> list[dict[str, str]]:
        raise EngineError("catalog browsing is not available for the remote DuckDB task engine")


def sql_engine(config: dict[str, Any], cancel: threading.Event) -> Any:
    """The engine a SQL task with run_on executes on: the host's DuckDB or its remote PostgreSQL engine."""
    run_on = config["run_on"]
    try:
        cid, name, comps = _host(run_on)
    except RemoteJobError as e:
        raise EngineError(str(e)) from e
    engine = config.get("engine") or "duckdb"
    if engine == "postgres":
        if not (comps.get("postgres") or {}).get("installed"):
            raise EngineError(f"Host {name} has no PostgreSQL worker. Bootstrap the postgres component first.")
        return get_engine(remote_postgres.engine_name(name))
    duck = comps.get("duckdb")
    if not duck or not duck.get("installed"):
        raise EngineError(f"Host {name} has no DuckDB worker. Bootstrap the duckdb component first.")
    return RemoteDuckDB(cid, name, duck["database"], duck["path"], cancel)


# ---------------------------------------------------------------- audit

def audit(actor: str, run_on: dict[str, Any], task_type: str, job_run_id: int, task_key: str, ok: bool, error: str | None) -> None:
    """job.remote_run. A shell or Python task's command text is never recorded, and neither is its output."""
    try:
        conn = store.get_connection(run_on["host"])
    except NotFound:
        return
    details: dict[str, Any] = {"host": conn["name"], "task_type": task_type, "job_run_id": job_run_id, "task_key": task_key}
    if error and task_type not in ("shell", "python"):
        details["error"] = error[:200]
    record_audit(actor, "job.remote_run", "connection", run_on["host"], conn["name"], details, outcome="success" if ok else "failed")
