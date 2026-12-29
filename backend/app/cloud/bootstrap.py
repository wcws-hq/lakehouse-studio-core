# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Turn an SSH host into a Lakehouse worker: DuckDB + dbt, PostgreSQL and optionally Spark, installed user-local.

The shell scripts in app/cloud/scripts are uploaded over SFTP and run through Session.exec with streamed output.
Each component runs independently and idempotently; afterwards the installed components are verified and the result is
stored as the host's worker record (app.stores.cloud.save_worker). The PostgreSQL password is generated here, stored
encrypted next to the worker record and handed to the host only through a mode 600 file that the script deletes.
"""
import json
import logging
import secrets
import shlex
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path
from typing import Any

from app.cloud import ssh, vault
from app.engines import remote_postgres
from app.stores import cloud as store
from app.stores.settings import Conflict, Invalid, record_audit

log = logging.getLogger("uvicorn.error")

COMPONENTS = ("duckdb", "postgres", "spark")
SPARK_MODES = ("local", "standalone")
SCRIPTS = Path(__file__).resolve().parent / "scripts"
UPLOADS = ("prelude.sh", "duckdb.sh", "postgres.sh", "spark.sh", "verify.sh")
DEFAULT_PG_PORT = 5432
PG_ENV_PASSWORD = "{{ env_var('LAKEHOUSE_PG_PASSWORD') }}"
TIMEOUTS = {"duckdb": 1500, "postgres": 1200, "spark": 2400, "verify": 600}

store.interrupt_stale_runs()


@dataclass
class _Active:
    connection_id: str
    cancel: threading.Event = field(default_factory=threading.Event)


_guard = threading.Lock()
_active: dict[int, _Active] = {}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- public API

def start(connection_id: str, components: list[str], options: dict[str, Any], actor: str) -> int:
    conn = store.get_connection(connection_id)
    if conn["provider"] != "custom":
        raise ValueError("only SSH hosts can be bootstrapped; register the machine as a custom host first")
    wanted = [c for c in COMPONENTS if c in components]
    unknown = sorted(set(components) - set(COMPONENTS))
    if unknown:
        raise ValueError(f"unknown component(s): {', '.join(unknown)}. Choose from {', '.join(COMPONENTS)}")
    if not wanted:
        raise ValueError("choose at least one component to install")
    opts = _check_options(connection_id, wanted, options)
    with _guard:
        if any(a.connection_id == connection_id for a in _active.values()):
            raise Conflict("a bootstrap run is already active on this host")
        run_id = store.create_run(connection_id, wanted, actor)
        ctl = _Active(connection_id)
        _active[run_id] = ctl
    record_audit(actor, "host.bootstrap", "connection", connection_id, conn["name"], {"phase": "start", "run_id": run_id, "components": wanted, **opts})
    threading.Thread(target=_run, args=(run_id, connection_id, conn["name"], wanted, opts, actor, ctl), daemon=True, name=f"bootstrap-{run_id}").start()
    return run_id


def cancel(run_id: int) -> None:
    run = store.get_run(run_id)["run"]
    with _guard:
        ctl = _active.get(run_id)
    if ctl is None or run["status"] != "running":
        raise Conflict("this bootstrap run is not active")
    ctl.cancel.set()


def verify(connection_id: str, actor: str) -> dict[str, Any]:
    worker = store.get_worker(connection_id)
    installed = _installed(worker)
    if not installed:
        raise Invalid("this host has no worker components yet; run bootstrap first")
    with _guard:
        if any(a.connection_id == connection_id for a in _active.values()):
            raise Conflict("a bootstrap run is active on this host; wait for it to finish")
    assert worker is not None
    try:
        sess = ssh.session(connection_id)
        checks = _verify_checks(sess, connection_id, worker, installed, None)
    except ssh.SSHError as e:
        checks = [{"name": "ssh: connect", "ok": False, "detail": vault.redact(str(e), store.secret_values(connection_id))}]
    result = {"at": _now(), "ok": bool(checks) and all(c["ok"] for c in checks), "checks": checks}
    worker["last_verified"] = result
    store.save_worker(connection_id, worker)
    return result


def dbt_profiles(connection_id: str) -> list[dict[str, str]]:
    conn = store.get_connection(connection_id)
    comps = (store.get_worker(connection_id) or {}).get("components") or {}
    out: list[dict[str, str]] = []
    duck = comps.get("duckdb")
    if duck and duck.get("installed"):
        out.append({"id": "duckdb", "label": "DuckDB on the host", "yaml": profile_yaml("duckdb", {"duckdb": {
            "type": "duckdb", "path": duck["database"], "schema": "main", "threads": 4}}),
            "note": f"Run dbt on the host with the worker environment: {duck['venv']}/bin/dbt. The database file lives on the host."})
    pg = comps.get("postgres")
    if pg and pg.get("installed"):
        base = {"type": "postgres", "host": "127.0.0.1", "port": pg["port"], "user": pg["user"], "dbname": pg["database"], "schema": "analytics", "threads": 4}
        out.append({"id": "postgres_on_host", "label": "PostgreSQL, dbt running on the host",
                    "yaml": profile_yaml("postgres", {"postgres": {**base, "password": PG_ENV_PASSWORD}}),
                    "note": "Export LAKEHOUSE_PG_PASSWORD on the host before running dbt there. Lakehouse keeps the generated password encrypted and never shows it; "
                            "jobs that run on this host receive it automatically."})
        tunnel = next((t for t in ssh.tunnels(connection_id) if t.purpose == "engine" and t.remote_port == pg["port"]), None)
        cfg = conn["config"]
        local_port = tunnel.local_port if tunnel else pg["port"]
        if tunnel:
            note = (f"The Lakehouse engine tunnel is open: local port {tunnel.local_port} forwards to 127.0.0.1:{pg['port']} on the host. "
                    "That port changes when the tunnel is reopened. ")
        else:
            note = f"No Lakehouse tunnel is open, so this uses local port {pg['port']}. "
        note += (f"To forward the port yourself: ssh -N -L {local_port}:127.0.0.1:{pg['port']} -p {cfg.get('port', 22)} {cfg.get('username', 'user')}@{cfg.get('host', 'host')}. "
                 "Set LAKEHOUSE_PG_PASSWORD locally as well.")
        out.append({"id": "postgres_via_tunnel", "label": "PostgreSQL through an SSH tunnel",
                    "yaml": profile_yaml("postgres", {"postgres": {**base, "port": local_port, "password": PG_ENV_PASSWORD}}), "note": note})
    return out


def profile_yaml(target: str, outputs: dict[str, dict[str, Any]]) -> str:
    """A dbt profiles.yml for the project profile "lakehouse". Strings are written as JSON strings, which is valid YAML."""
    lines = ["lakehouse:", f"  target: {target}", "  outputs:"]
    for name, body in outputs.items():
        lines.append(f"    {name}:")
        lines += [f"      {k}: {v if isinstance(v, int) else json.dumps(v)}" for k, v in body.items()]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- input checks

def _check_options(connection_id: str, wanted: list[str], options: dict[str, Any]) -> dict[str, Any]:
    opts: dict[str, Any] = {}
    if "postgres" in wanted:
        port = options.get("postgres_port")
        if port is None:
            existing = ((store.get_worker(connection_id) or {}).get("components") or {}).get("postgres") or {}
            port = existing.get("port") or DEFAULT_PG_PORT
        if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
            raise ValueError("postgres_port must be a whole number between 1024 and 65535")
        opts["postgres_port"] = port
    if "spark" in wanted:
        mode = options.get("spark_mode") or "local"
        if mode not in SPARK_MODES:
            raise ValueError(f"spark_mode must be one of: {', '.join(SPARK_MODES)}")
        opts["spark_mode"] = mode
    return opts


def _installed(worker: dict[str, Any] | None) -> list[str]:
    comps = (worker or {}).get("components") or {}
    return [c for c in COMPONENTS if (comps.get(c) or {}).get("installed")]


def _pins() -> dict[str, str]:
    """Versions of the packages in this backend's environment, so hosts run the same dbt and DuckDB."""
    def ver(dist: str) -> str | None:
        try:
            return metadata.version(dist)
        except metadata.PackageNotFoundError:
            return None
    dbt_pins = " ".join(f"{d}=={v}" for d in ("dbt-core", "dbt-duckdb", "dbt-postgres", "duckdb") if (v := ver(d)))
    spark = ver("pyspark")
    spark_spec = "pyspark"
    if spark:
        major, minor = spark.split(".")[:2]
        spark_spec = f"pyspark~={major}.{minor}.0"
    return {"duckdb": dbt_pins or "dbt-core dbt-duckdb dbt-postgres duckdb", "spark": spark_spec}


# ---------------------------------------------------------------- run log

class _RunLog:
    """Appends redacted lines to the run log; `secret_maps` are scrubbed from every line."""

    def __init__(self, run_id: int, *secret_maps: dict[str, Any]):
        self.run_id = run_id
        self.maps = secret_maps

    def line(self, text: str) -> None:
        store.append_log(self.run_id, vault.redact(text, *self.maps) + "\n")


@dataclass
class _Outcome:
    ok: bool
    facts: dict[str, str]
    error: str | None
    cancelled: bool = False


# ---------------------------------------------------------------- remote execution

def remote_home(sess: ssh.Session) -> str:
    r = sess.run('printf %s "$HOME"')
    home = r.output.strip()
    if r.code != 0 or not home.startswith("/"):
        raise ssh.SSHError(f"Could not determine $HOME on the host (exit {r.code}): {r.output.strip()[:200]}", "channel")
    return home


def _upload_scripts(sess: ssh.Session, home: str) -> str:
    """Upload the scripts to $HOME/.lakehouse/bootstrap (a private directory) and return that directory."""
    directory = f"{home}/.lakehouse/bootstrap"
    r = sess.run(f"umask 077; mkdir -p {shlex.quote(directory)} && chmod 700 {shlex.quote(home + '/.lakehouse')} {shlex.quote(directory)}")
    if r.code != 0:
        raise ssh.SSHError(f"Could not create {directory} on the host: {r.output.strip()[:300]}", "channel")
    for name in UPLOADS:
        sess.put_bytes((SCRIPTS / name).read_bytes(), f"{directory}/{name}", 0o700)
    return directory


def _put_password(sess: ssh.Session, directory: str, password: str) -> str:
    path = f"{directory}/pg-{secrets.token_hex(6)}.pw"
    sess.put_bytes((password + "\n").encode(), path, 0o600)
    return path


def _run_script(sess: ssh.Session, directory: str, script: str, env: dict[str, str], run_log: _RunLog,
                cancel_event: threading.Event | None, timeout: int, component: str) -> _Outcome:
    facts: dict[str, str] = {}
    state: dict[str, str | None] = {"result": None, "error": None}

    def on_line(line: str) -> None:
        if line.startswith("@@FACT "):
            key, _, value = line[7:].partition("=")
            facts[key] = value
            return
        if line.startswith("RESULT "):
            state["result"] = line[7:].strip()
        elif line.startswith("ERROR "):
            state["error"] = line[6:].strip()
        run_log.line(line)

    r = sess.exec(f"bash {shlex.quote(f'{directory}/{script}')}", on_line=on_line, cancel=cancel_event, timeout=timeout, env=env)
    if r.code == 130:
        return _Outcome(False, facts, "Cancelled", cancelled=True)
    if r.code == 124:
        return _Outcome(False, facts, f"{component} did not finish within {timeout // 60} minutes and was stopped")
    if r.code == 0 and state["result"] == f"{component}=ok":
        return _Outcome(True, facts, None)
    return _Outcome(False, facts, state["error"] or f"{component} script exited with code {r.code} without reporting a result")


def _verify_checks(sess: ssh.Session, connection_id: str, worker: dict[str, Any], components: list[str], run_log: _RunLog | None) -> list[dict[str, Any]]:
    comps = worker["components"]
    home = remote_home(sess)
    directory = _upload_scripts(sess, home)
    env = {"LH_COMPONENTS": " ".join(components)}
    pwfile: str | None = None
    if "postgres" in components:
        password = store.worker_secrets(connection_id).get("postgres_password")
        if password:
            pwfile = _put_password(sess, directory, password)
            env["LH_PG_PWFILE"] = pwfile
        env["LH_PG_PORT"] = str(comps["postgres"]["port"])
    if "spark" in components:
        env["LH_SPARK_MODE"] = comps["spark"].get("mode", "local")
        env["LH_SPARK_MASTER"] = comps["spark"].get("master", "")
    checks: list[dict[str, Any]] = []
    maps = [store.worker_secrets(connection_id)]

    def on_line(line: str) -> None:
        if line.startswith("@@CHECK "):
            status, _, rest = line[8:].partition(" ")
            name, _, detail = rest.partition(" @@ ")
            checks.append({"name": name, "ok": status == "ok", "detail": vault.redact(detail, *maps)})
            if run_log:
                run_log.line(f"    check {'passed' if status == 'ok' else 'FAILED'}: {name}: {vault.redact(detail, *maps)}")
        elif run_log and line.startswith("==> "):
            run_log.line(line)

    try:
        r = sess.exec(f"bash {shlex.quote(directory + '/verify.sh')}", on_line=on_line, timeout=TIMEOUTS["verify"], env=env)
    finally:
        if pwfile:
            sess.run(f"rm -f {shlex.quote(pwfile)}")
    if r.code != 0 or not checks:
        checks.append({"name": "verification script", "ok": False, "detail": f"exit code {r.code}: {vault.redact(r.output.strip()[-300:], *maps)}"})
    return checks


# ---------------------------------------------------------------- the run

def _component_record(comp: str, facts: dict[str, str], host_name: str, extra: dict[str, Any]) -> dict[str, Any]:
    if comp == "duckdb":
        return {"installed": True, "version": facts.get("duckdb.version"), "path": facts.get("duckdb.python"), "database": facts.get("duckdb.database"),
                "venv": facts.get("duckdb.venv"), "dbt_path": facts.get("duckdb.dbt"), "dbt_version": facts.get("dbt.version"),
                "dbt_duckdb_version": facts.get("dbt_duckdb.version"), "python_version": facts.get("duckdb.python_version")}
    if comp == "postgres":
        return {"installed": True, "version": facts.get("postgres.version"), "path": facts.get("postgres.path"), "port": int(facts["postgres.port"]),
                "database": facts.get("postgres.database", "lakehouse"), "user": facts.get("postgres.user", "lakehouse"),
                "data_dir": facts.get("postgres.data"), "engine": remote_postgres.engine_name(host_name)}
    return {"installed": True, "version": facts.get("spark.version"), "path": facts.get("spark.path"), "mode": facts.get("spark.mode", extra.get("spark_mode")),
            "master": facts.get("spark.master"), "java_home": facts.get("spark.java_home")}


def _run(run_id: int, connection_id: str, host_name: str, components: list[str], opts: dict[str, Any], actor: str, ctl: _Active) -> None:
    run_log = _RunLog(run_id)
    status, error = "failed", None
    results: dict[str, str] = {}
    try:
        try:
            run_log.maps = (store.secret_values(connection_id), store.worker_secrets(connection_id))
            status, error, results = _bootstrap(run_id, connection_id, host_name, components, opts, run_log, ctl)
        except ssh.SSHError as e:
            error = f"SSH to the host failed ({e.code}): {vault.redact(str(e), *run_log.maps)}"
        except Exception as e:  # noqa: BLE001 - a background thread must record any failure on the run instead of dying silently
            log.exception("bootstrap run %s crashed", run_id)
            error = f"Internal error: {vault.redact(str(e), *run_log.maps)}"
        run_log.line("")
        run_log.line(f"Bootstrap {status}" + (f": {error}" if error else ""))
        store.finish_run(run_id, status, error)
    finally:
        with _guard:
            _active.pop(run_id, None)
        record_audit(actor, "host.bootstrap", "connection", connection_id, host_name,
                     {"phase": "finish", "run_id": run_id, "components": components, "results": results, **({"error": error} if error else {})},
                     outcome={"success": "success", "cancelled": "cancelled"}.get(status, "failed"))


def _bootstrap(run_id: int, connection_id: str, host_name: str, components: list[str], opts: dict[str, Any],
               run_log: _RunLog, ctl: _Active) -> tuple[str, str | None, dict[str, str]]:
    run_log.line(f"Connecting to {host_name}")
    sess = ssh.session(connection_id)
    home = remote_home(sess)
    directory = _upload_scripts(sess, home)
    run_log.line(f"Uploaded bootstrap scripts to {directory} (home {home})")
    pins = _pins()
    worker = store.get_worker(connection_id) or {"components": {}, "bootstrapped_at": None, "last_verified": None}
    secret_store = store.worker_secrets(connection_id)
    results: dict[str, str] = {}
    failures: list[str] = []
    cancelled = False
    for comp in components:
        run_log.line("")
        run_log.line(f"=== {comp} ===")
        env: dict[str, str] = {}
        pwfile: str | None = None
        password = ""
        if comp == "duckdb":
            env["LH_DUCKDB_PINS"] = pins["duckdb"]
        elif comp == "postgres":
            password = secret_store.get("postgres_password") or secrets.token_urlsafe(24)
            run_log.maps = (*run_log.maps, {"postgres_password": password})
            pwfile = _put_password(sess, directory, password)
            env.update({"LH_PG_PWFILE": pwfile, "LH_PG_PORT": str(opts["postgres_port"])})
        else:
            env.update({"LH_SPARK_MODE": opts["spark_mode"], "LH_PYSPARK_SPEC": pins["spark"]})
        try:
            out = _run_script(sess, directory, f"{comp}.sh", env, run_log, ctl.cancel, TIMEOUTS[comp], comp)
        finally:
            if pwfile:
                sess.run(f"rm -f {shlex.quote(pwfile)}")
        if out.cancelled:
            results[comp] = "cancelled"
            cancelled = True
            break
        if not out.ok:
            results[comp] = "failed"
            failures.append(f"{comp}: {out.error}")
            continue
        results[comp] = "ok"
        worker["components"][comp] = _component_record(comp, out.facts, host_name, opts)
        worker["bootstrapped_at"] = _now()
        if comp == "postgres":
            secret_store = {**secret_store, "postgres_password": password}
            store.save_worker(connection_id, worker, secret_store)
        else:
            store.save_worker(connection_id, worker)
    if any(results.get(c) == "ok" for c in components):
        remote_postgres.refresh(connection_id)
    if cancelled:
        return "cancelled", "Cancelled", results
    installed = _installed(worker)
    if installed and any(results.get(c) == "ok" for c in components):
        run_log.line("")
        run_log.line("=== verification ===")
        checks = _verify_checks(sess, connection_id, worker, installed, run_log)
        worker["last_verified"] = {"at": _now(), "ok": all(c["ok"] for c in checks), "checks": checks}
        store.save_worker(connection_id, worker)
        bad = [c["name"] for c in checks if not c["ok"]]
        if bad:
            failures.append(f"verification failed: {', '.join(bad)}")
    if failures:
        return "failed", "; ".join(failures), results
    return "success", None, results
