# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""PgBouncer, the connection endpoint of a managed PostgreSQL instance: one process per instance on `inst.ports.pooler`.

What the application owns here: the settings (kept in the store), the files PgBouncer reads (`pgbouncer.ini`, `userlist.txt`, `hba.conf`, certificate and key, all
0600 and written atomically, under `work_dir(inst, "pgbouncer")`), the process (own session, pid file, stopped with the application) and a supervisor thread.

Access control. PgBouncer runs with `auth_type = hba`. The rules come from the issued credentials (`credentials.active_entries`): one rule per allowed network
(or one for any address when the credential has no allow-list), limited to the credential's own database and, when TLS is required, to TLS connections
(`hostssl`), followed by a final reject. Passwords are checked with SCRAM-SHA-256 against the verifier PostgreSQL holds for the role, written to `userlist.txt`
(never a clear password, and no `auth_query`, which would need a PgBouncer login with a stored password). Any change of a credential rewrites both files and
sends RELOAD, so revoking, expiring, rotating and changing an allow-list take effect at once. The only other login is the local console user `lbconn_admin`,
whose random password lives in the vault and which only accepts connections from 127.0.0.1.

Exposure. PgBouncer listens on 127.0.0.1 unless an administrator turns `expose` on, and that is accepted only when `LAKEHOUSE_PG_PUBLIC_BIND` names an interface
address (read in `public_bind` and nowhere else), TLS is required and at least one active credential has an allow-list. When those stop holding, the endpoint falls
back to 127.0.0.1 by itself. While exposed, a credential without an allow-list may connect from this machine only.

Supervision. A stale process left by a crashed application is stopped before a new one starts (it cannot be adopted: its console password and file state belong to
the dead run). A process that exits is restarted with a doubling delay (`BACKOFF_BASE_SECONDS` up to `BACKOFF_MAX_SECONDS`) and abandoned after
`MAX_CONSECUTIVE_FAILURES`; the state then shows the reason until the endpoint is enabled again. The same thread renews certificates, ends sessions of expired
credentials, records last use from the log and caps the log size.
"""
import atexit
import ipaddress
import json
import logging
import os
import re
import signal
import socket
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row

from app import diagnostics, workers
from app.engines.scram import scram_verifier
from app.lakebase import activity, credentials, instances, store, tls, tools
from app.lakebase.errors import Conflict, LakebaseError, Unavailable
from app.subprocess_env import scrubbed

log = logging.getLogger("uvicorn.error")

PUBLIC_BIND_ENV = "LAKEHOUSE_PG_PUBLIC_BIND"
SETTINGS_KEY = "pooler"
ADMIN_SECRET = "pooler.admin"
ADMIN_USER = "lbconn_admin"
LOOPBACK = "127.0.0.1"
LOOPBACK_NETWORKS = ("127.0.0.1/32", "::1/128")
ANY_NETWORKS = ("0.0.0.0/0", "::/0")
POOL_MODES = ("transaction", "session")
TLS_MODES = ("require", "prefer", "allow")
LIMITS = {"default_pool_size": (1, 500), "max_client_conn": (10, 10_000), "server_idle_timeout": (30, 86_400), "client_idle_timeout": (0, 86_400), "query_timeout": (0, 3_600)}
DEFAULTS: dict[str, Any] = {"enabled": False, "pool_mode": "transaction", "default_pool_size": 20, "max_client_conn": 100, "server_idle_timeout": 600,
                            "client_idle_timeout": 0, "query_timeout": 0, "tls_mode": "require", "expose": False, "hostnames": []}
START_TIMEOUT_SECONDS = 10
STOP_TIMEOUT_SECONDS = 8
CONSOLE_TIMEOUT_SECONDS = 3
SUPERVISE_SECONDS = 2
MAINTENANCE_SECONDS = 30
KILL_CLIENT_MIN_VERSION = (1, 24)
BACKOFF_BASE_SECONDS = 1
BACKOFF_MAX_SECONDS = 60
MAX_CONSECUTIVE_FAILURES = 8
STABLE_SECONDS = 120
LOG_MAX_BYTES = 5 * 1024 * 1024
STDOUT_MAX_BYTES = 1024 * 1024
MAX_PREPARED_STATEMENTS = 200
UFW_NETWORK_LIMIT = 10
PID_FILE = "pgbouncer.pid"


class _Run:
    """What this process knows about one running PgBouncer."""

    def __init__(self, proc: subprocess.Popen[bytes], bind: str, port: int) -> None:
        self.proc = proc
        self.bind = bind
        self.port = port
        self.started = time.monotonic()
        self.failures = 0
        self.retry_at = 0.0
        self.error: str | None = None
        self.gave_up = False
        self.expired: set[str] = set()


_runs: dict[str, _Run] = {}
_locks: dict[str, threading.RLock] = {}
_guard = threading.Lock()
_stop_event = threading.Event()
_thread: threading.Thread | None = None


def _lock(inst: instances.Instance) -> threading.RLock:
    with _guard:
        return _locks.setdefault(inst.id, threading.RLock())


def _dir(inst: instances.Instance) -> Path:
    return instances.work_dir(inst, "pgbouncer")


def log_path(inst: instances.Instance) -> Path:
    return _dir(inst) / "pgbouncer.log"


# ------------------------------------------------------------------------------------------------------------------------------ settings

def public_bind() -> tuple[str | None, str | None]:
    """(address, problem) from `LAKEHOUSE_PG_PUBLIC_BIND`, the only place that variable is read. Unset gives (None, None): exposure is off."""
    raw = os.environ.get(PUBLIC_BIND_ENV, "").strip()
    if not raw:
        return None, None
    try:
        return str(ipaddress.ip_address(raw)), None
    except ValueError:
        return None, f"{PUBLIC_BIND_ENV} must be an IP address of a network interface (for example 0.0.0.0), not {raw!r}."


def settings(inst: instances.Instance) -> dict[str, Any]:
    return {**DEFAULTS, **store.kv_get(inst.id, SETTINGS_KEY, {})}


def _save(inst: instances.Instance, value: dict[str, Any]) -> None:
    store.kv_set(inst.id, SETTINGS_KEY, value)


def validated(current: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """`current` with `patch` applied after range checks; LakebaseError names the first bad value."""
    merged = {**current}
    for key, value in patch.items():
        if value is None:
            continue
        if key == "pool_mode" and value not in POOL_MODES:
            raise LakebaseError("The pooling mode is transaction or session.", code="invalid_setting")
        if key == "tls_mode" and value not in TLS_MODES:
            raise LakebaseError("TLS is require, prefer or allow.", code="invalid_setting")
        if key in LIMITS and not (isinstance(value, int) and not isinstance(value, bool) and LIMITS[key][0] <= value <= LIMITS[key][1]):
            raise LakebaseError(f"{key} must be a whole number from {LIMITS[key][0]} to {LIMITS[key][1]}.", code="invalid_setting")
        if key == "hostnames":
            value = tls.normalize_hostnames(list(value))
        merged[key] = value
    if merged["expose"] and merged["tls_mode"] != "require":
        raise Conflict("The endpoint is exposed, which needs TLS to be required. Turn exposure off first.", code="exposed")
    return merged


def exposure_blockers(inst: instances.Instance, current: dict[str, Any], entries: list[dict[str, Any]] | None = None) -> list[str]:
    """Why exposure cannot be on right now (empty when it can)."""
    out: list[str] = []
    address, problem = public_bind()
    if address is None:
        out.append(problem or f"The server's {PUBLIC_BIND_ENV} setting is not set, so this endpoint only ever listens on {LOOPBACK}.")
    if current["tls_mode"] != "require":
        out.append("TLS must be required.")
    try:
        active = credentials.active_entries(inst) if entries is None else entries
    except LakebaseError:
        active = []
    if not any(e["allowed"] for e in active):
        out.append("At least one active credential needs an allow-list of addresses.")
    return out


def effective_bind(inst: instances.Instance, current: dict[str, Any], entries: list[dict[str, Any]] | None = None) -> str:
    address, _ = public_bind()
    return address if current["expose"] and address and not exposure_blockers(inst, current, entries) else LOOPBACK


# ------------------------------------------------------------------------------------------------------------------------------ files

def _quote(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def render_hba(entries: list[dict[str, Any]], *, tls_required: bool, exposed: bool) -> str:
    """The access rules: console from this machine only, one rule per network of each credential in its own database, everything else rejected."""
    kind = "hostssl" if tls_required else "host"
    lines = [f"host pgbouncer {ADMIN_USER} 127.0.0.1/32 scram-sha-256", "host pgbouncer all 0.0.0.0/0 reject", "host pgbouncer all ::/0 reject"]
    for e in entries:
        networks = e["allowed"] or (LOOPBACK_NETWORKS if exposed else ANY_NETWORKS)
        lines += [f"{kind} {e['database']} {e['role']} {net} scram-sha-256" for net in networks]
    lines += ["host all all 0.0.0.0/0 reject", "host all all ::/0 reject"]
    return "\n".join(lines) + "\n"


def render_userlist(entries: list[dict[str, Any]], admin_verifier: str) -> str:
    return "".join(f"{_quote(name)} {_quote(verifier)}\n" for name, verifier in [(ADMIN_USER, admin_verifier), *[(e["role"], e["verifier"]) for e in entries]])


def render_ini(inst: instances.Instance, current: dict[str, Any], bind: str, entries: list[dict[str, Any]]) -> str:
    d = _dir(inst)
    p = tls.paths(inst)
    users = "".join(f"{e['role']} = max_user_connections={e['limit']}\n" for e in entries)
    return (f"[databases]\n* = host=127.0.0.1 port={inst.ports.postgres}\n\n[users]\n{users}\n[pgbouncer]\n"
            f"listen_addr = {bind}\nlisten_port = {inst.ports.pooler}\nunix_socket_dir =\n"
            f"auth_type = hba\nauth_hba_file = {d / 'hba.conf'}\nauth_file = {d / 'userlist.txt'}\nadmin_users = {ADMIN_USER}\n"
            f"pool_mode = {current['pool_mode']}\ndefault_pool_size = {current['default_pool_size']}\nmax_client_conn = {current['max_client_conn']}\n"
            f"server_idle_timeout = {current['server_idle_timeout']}\nclient_idle_timeout = {current['client_idle_timeout']}\nquery_timeout = {current['query_timeout']}\n"
            f"max_prepared_statements = {MAX_PREPARED_STATEMENTS}\nignore_startup_parameters = extra_float_digits\n"
            f"client_tls_sslmode = {current['tls_mode']}\nclient_tls_key_file = {p['key']}\nclient_tls_cert_file = {p['cert']}\nserver_tls_sslmode = disable\n"
            f"logfile = {log_path(inst)}\nlog_connections = 1\nlog_disconnections = 1\n")


def _write_if_changed(path: Path, text: str) -> bool:
    try:
        if path.read_text() == text:
            return False
    except OSError:
        pass
    tls.write_private(path, text.encode())
    return True


def _admin(inst: instances.Instance) -> tuple[str, str]:
    """(password, SCRAM verifier) of the console user, created once and sealed in the vault."""
    raw = store.secret_get(inst.id, ADMIN_SECRET)
    if raw:
        data = json.loads(raw)
        return data["password"], data["verifier"]
    password = credentials.generate_password()
    verifier = scram_verifier(password)
    store.secret_set(inst.id, ADMIN_SECRET, json.dumps({"password": password, "verifier": verifier}))
    return password, verifier


def _entries(inst: instances.Instance) -> list[dict[str, Any]] | None:
    """The credentials to serve now, or None while the server cannot be asked (the files then stay as they are)."""
    try:
        return credentials.active_entries(inst)
    except Unavailable:
        return None


def write_files(inst: instances.Instance) -> tuple[bool, bool]:
    """Bring ini, userlist and hba up to date. Returns (restart_needed, anything_changed). Keeps the access files when PostgreSQL cannot be asked."""
    current = settings(inst)
    entries = _entries(inst)
    d = _dir(inst)
    first = not (d / "userlist.txt").exists()
    served = entries if entries is not None else ([] if first else None)
    bind = effective_bind(inst, current, served)
    changed = tls.ensure(inst, current["hostnames"])
    if served is not None:
        exposed = bind != LOOPBACK
        changed |= _write_if_changed(d / "userlist.txt", render_userlist(served, _admin(inst)[1]))
        changed |= _write_if_changed(d / "hba.conf", render_hba(served, tls_required=current["tls_mode"] == "require", exposed=exposed))
    changed |= _write_if_changed(d / "pgbouncer.ini", render_ini(inst, current, bind, served or []))
    run = _runs.get(inst.id)
    return bool(run and run.bind != bind), changed


# ------------------------------------------------------------------------------------------------------------------------------ console

@contextmanager
def _console(inst: instances.Instance) -> Iterator[psycopg.Connection]:
    """A login to the PgBouncer console. TLS is on (the endpoint may demand it) but the certificate is not verified: SCRAM authenticates both sides, and the
    certificate may be mid-rotation when the console is what reloads it."""
    password, _ = _admin(inst)
    conn = psycopg.connect(host=LOOPBACK, port=inst.ports.pooler, dbname="pgbouncer", user=ADMIN_USER, password=password, connect_timeout=CONSOLE_TIMEOUT_SECONDS,
                           sslmode="require", autocommit=True, row_factory=dict_row, cursor_factory=psycopg.ClientCursor)
    try:
        yield conn
    finally:
        conn.close()


def stats(inst: instances.Instance) -> dict[str, Any]:
    """Pools, traffic counters and connected clients from the console, or `running: false`."""
    if not is_running(inst):
        return {"running": False, "pools": [], "stats": [], "clients": 0, "version": None}
    try:
        with _console(inst) as conn:
            pools = conn.execute("SHOW POOLS").fetchall()
            totals = conn.execute("SHOW STATS").fetchall()
            clients = conn.execute("SHOW CLIENTS").fetchall()
            version = conn.execute("SHOW VERSION").fetchone()
    except psycopg.Error as e:
        raise Unavailable(f"The pooler console did not answer: {str(e).strip()}", code="console_unavailable") from e
    keep = [r for r in pools if r["database"] != "pgbouncer"]
    shown = re.search(r"\d+(?:\.\d+)+", (version or {}).get("version") or "")  # the console answers "PgBouncer 1.26.1": the page labels it PgBouncer already
    return {"running": True, "pools": keep, "stats": [r for r in totals if r["database"] != "pgbouncer"], "clients": len([c for c in clients if c["database"] != "pgbouncer"]),
            "version": shown.group(0) if shown else None}


def reload(inst: instances.Instance) -> None:
    """Make PgBouncer re-read its files (RELOAD also reopens the log)."""
    try:
        with _console(inst) as conn:
            conn.execute("RELOAD")
    except psycopg.Error as e:
        raise Unavailable(f"The pooler did not accept the new settings: {str(e).strip()}", code="console_unavailable") from e


def supports_kill_client() -> bool:
    """PgBouncer can disconnect one client by force (`KILL_CLIENT`) from version 1.24; Ubuntu 24.04 packages 1.22."""
    version = tools.status("pgbouncer")["version"]
    return bool(version) and tuple(int(n) for n in version.split(".")[:2]) >= KILL_CLIENT_MIN_VERSION


def _notes() -> list[str]:
    if tools.status("pgbouncer")["found"] and not supports_kill_client():
        return ["This PgBouncer is older than 1.24 and cannot close a client by force. A credential that is revoked, expired or rotated loses database access at once, "
                "but a client that is already connected from an address that is no longer allowed stays connected until it disconnects."]
    return []


def kill_clients(inst: instances.Instance, roles: set[str] | None = None) -> int:
    """Disconnect clients connected as one of `roles` (or as any credential role that is no longer served when `roles` is None). Returns how many; 0 when
    PgBouncer is too old to do it (see `_notes`)."""
    if not is_running(inst) or not supports_kill_client():
        return 0
    served = {e["role"] for e in (_entries(inst) or [])}
    killed = 0
    with _console(inst) as conn:
        for c in conn.execute("SHOW CLIENTS").fetchall():
            user = c["user"]
            if (user in roles) if roles is not None else (user.startswith(credentials.ROLE_PREFIX) and user not in served):
                conn.execute(f"KILL_CLIENT {int(c['id'])}")
                killed += 1
    return killed


# ------------------------------------------------------------------------------------------------------------------------------ process

def _command_of(pid: int) -> str:
    try:
        return subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=CONSOLE_TIMEOUT_SECONDS).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _ours(inst: instances.Instance, pid: int) -> bool:
    return str(_dir(inst) / "pgbouncer.ini") in _command_of(pid)


def _signal_group(pid: int, sig: int) -> None:
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _kill_stale(inst: instances.Instance) -> None:
    """Stop the PgBouncer a previous run of the application left behind (recognised by its pid file and its command line)."""
    pid_file = _dir(inst) / PID_FILE
    try:
        pid = int(pid_file.read_text().strip())
    except (OSError, ValueError):
        pid = 0
    if pid and _ours(inst, pid):
        _signal_group(pid, signal.SIGTERM)
        deadline = time.monotonic() + STOP_TIMEOUT_SECONDS
        while time.monotonic() < deadline and _ours(inst, pid):
            time.sleep(0.1)
        if _ours(inst, pid):
            _signal_group(pid, signal.SIGKILL)
    pid_file.unlink(missing_ok=True)


def _port_free(bind: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((bind if bind != "0.0.0.0" else "", port))
        except OSError:
            return False
    return True


def _cap(path: Path, limit: int) -> None:
    try:
        if path.stat().st_size > limit:
            os.replace(path, path.with_name(path.name + ".1"))
    except OSError:
        pass


def is_running(inst: instances.Instance) -> bool:
    run = _runs.get(inst.id)
    return run is not None and run.proc.poll() is None


def _spawn(inst: instances.Instance) -> None:
    workers.require_primary("PgBouncer")
    binary = tools.find("pgbouncer")
    if binary is None:
        raise Unavailable(tools.missing_message("pgbouncer"), code="binary_missing")
    _kill_stale(inst)
    write_files(inst)
    bind = effective_bind(inst, settings(inst), _entries(inst))
    if not _port_free(bind, inst.ports.pooler):
        raise Conflict(f"Port {inst.ports.pooler} is already in use by another program.", code="port_in_use")
    d = _dir(inst)
    _cap(log_path(inst), LOG_MAX_BYTES)
    _cap(d / "pgbouncer.out", STDOUT_MAX_BYTES)
    with (d / "pgbouncer.out").open("ab") as out:
        proc = subprocess.Popen([binary, str(d / "pgbouncer.ini")], cwd=d, env=scrubbed({}), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    tls.write_private(d / PID_FILE, str(proc.pid).encode())
    run = _Run(proc, bind, inst.ports.pooler)
    _runs[inst.id] = run
    deadline = time.monotonic() + START_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            _runs.pop(inst.id, None)
            (d / PID_FILE).unlink(missing_ok=True)
            raise Unavailable(f"PgBouncer exited with code {proc.returncode}. {_tail(d / 'pgbouncer.out')}", code="start_failed")
        try:
            with _console(inst):
                return
        except psycopg.Error:
            time.sleep(0.2)
    _halt(inst)
    raise Unavailable(f"PgBouncer did not answer within {START_TIMEOUT_SECONDS} seconds. {_tail(log_path(inst))}", code="start_failed")


def _tail(path: Path, lines: int = 5) -> str:
    try:
        return " | ".join(path.read_text(errors="replace").strip().splitlines()[-lines:])
    except OSError:
        return ""


def _halt(inst: instances.Instance) -> None:
    run = _runs.pop(inst.id, None)
    if run is not None and run.proc.poll() is None:
        _signal_group(run.proc.pid, signal.SIGTERM)
        try:
            run.proc.wait(timeout=STOP_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            _signal_group(run.proc.pid, signal.SIGKILL)
            run.proc.wait(timeout=STOP_TIMEOUT_SECONDS)
    (_dir(inst) / PID_FILE).unlink(missing_ok=True)


def _ensure_threads() -> None:
    workers.require_primary("the PgBouncer supervisor")
    global _thread
    with _guard:
        if _thread is None or not _thread.is_alive():
            _stop_event.clear()
            _thread = threading.Thread(target=_supervise, name="lakebase-pooler", daemon=True)
            _thread.start()


def enable(inst: instances.Instance) -> dict[str, Any]:
    """Turn the endpoint on and start it (also restarts one that gave up). Calling it while it runs changes nothing."""
    instances.require_managed(inst, "The connection endpoint")
    with _lock(inst):
        if not is_running(inst):
            _runs.pop(inst.id, None)
            _spawn(inst)
        current = settings(inst)
        if not current["enabled"]:
            _save(inst, {**current, "enabled": True})
    _ensure_threads()
    return status(inst)


def disable(inst: instances.Instance) -> dict[str, Any]:
    """Stop the endpoint and keep it off after a restart of the application. Calling it twice is harmless."""
    instances.require_managed(inst, "The connection endpoint")
    with _lock(inst):
        current = settings(inst)
        _halt(inst)
        if current["enabled"]:
            _save(inst, {**current, "enabled": False})
    return status(inst)


def apply_settings(inst: instances.Instance, patch: dict[str, Any]) -> dict[str, Any]:
    """Validate and store new settings, then make a running endpoint use them (reload, or restart when the address changes)."""
    instances.require_managed(inst, "The connection endpoint")
    with _lock(inst):
        new = validated(settings(inst), patch)
        _save(inst, new)
        _refresh(inst)
    return status(inst)


def set_exposure(inst: instances.Instance, on: bool) -> dict[str, Any]:
    """Expose the endpoint on the interface of `LAKEHOUSE_PG_PUBLIC_BIND` or return it to 127.0.0.1. Refused while a condition for exposure is missing."""
    instances.require_managed(inst, "The connection endpoint")
    with _lock(inst):
        current = settings(inst)
        if on:
            blockers = exposure_blockers(inst, current)
            if blockers:
                raise Conflict("The endpoint cannot be exposed yet. " + " ".join(blockers), code="exposure_refused")
        if current["expose"] != on:
            _save(inst, {**current, "expose": on})
        _refresh(inst)
    return status(inst)


def _refresh(inst: instances.Instance) -> None:
    """Apply the current settings and credentials to a running endpoint: reload, or restart when its address changes. A stopped one writes its files on start."""
    if not is_running(inst):
        return
    restart, changed = write_files(inst)
    if restart:
        _halt(inst)
        _spawn(inst)
    elif changed:
        reload(inst)


def sync(inst: instances.Instance) -> None:
    """After a credential changed: rewrite the access files, reload, and disconnect clients whose credential is no longer served. A stopped endpoint is left alone."""
    with _lock(inst):
        if not is_running(inst):
            return
        _refresh(inst)
        kill_clients(inst)


def status(inst: instances.Instance) -> dict[str, Any]:
    """Everything the Connect page and the overview need about the endpoint."""
    current = settings(inst)
    tool = tools.status("pgbouncer")
    run = _runs.get(inst.id)
    running = is_running(inst)
    entries = _entries(inst)
    blockers = exposure_blockers(inst, current, entries)
    bind = run.bind if run and running else effective_bind(inst, current, entries)
    if not tool["found"]:
        state, detail = "unavailable", tools.missing_message("pgbouncer")
    elif running:
        state, detail = "running", f"Listening on {bind}:{inst.ports.pooler}."
    elif run is not None and run.gave_up:
        state, detail = "failed", run.error or "PgBouncer stopped and could not be restarted."
    elif current["enabled"]:
        state, detail = "starting", run.error if run and run.error else "Waiting to start."
    else:
        state, detail = "stopped", "The endpoint is off."
    address, problem = public_bind()
    networks = sorted({n for e in entries or [] for n in e["allowed"]})[:UFW_NETWORK_LIMIT]
    return {"state": state, "detail": detail, "enabled": current["enabled"], "pid": run.proc.pid if running and run else None, "bind": bind, "port": inst.ports.pooler,
            "tool": tool, "settings": current, "tls": tls.describe(inst),
            "restarts": run.failures if run else 0, "last_error": run.error if run else None, "notes": _notes(),
            "exposure": {"requested": current["expose"], "effective": bind != LOOPBACK, "public_bind": address, "public_bind_variable": PUBLIC_BIND_ENV, "problem": problem,
                         "blockers": blockers, "firewall": [f"sudo ufw allow from {n} to any port {inst.ports.pooler} proto tcp" for n in networks]
                         or [f"sudo ufw allow from <your-network> to any port {inst.ports.pooler} proto tcp"]}}


def summary(inst: instances.Instance) -> dict[str, Any]:
    """The small record the overview page reads."""
    s = status(inst)
    counted = credentials.counts(inst)
    return {"available": s["tool"]["found"] and inst.managed, "enabled": s["enabled"], "state": s["state"], "bind": s["bind"], "port": s["port"],
            "tls_required": s["settings"]["tls_mode"] == "require", "credentials": counted["active"], "detail": s["detail"]}


# ------------------------------------------------------------------------------------------------------------------------------ supervision

def _restart_later(inst: instances.Instance, run: _Run) -> None:
    """The process died: schedule a restart with a doubling delay, or give up after too many failures in a row."""
    now = time.monotonic()
    if run.retry_at == 0.0:  # first time this death is noticed
        if run.error is None:  # a failed restart puts the same run back with its error: only a new death is reported as one
            diagnostics.capture("background", "PgBouncer exited unexpectedly", source="sidecar:pgbouncer", group="sidecar:pgbouncer",
                                context={"instance": inst.id, "exit_code": run.proc.returncode, "restarts": run.failures})
        if now - run.started > STABLE_SECONDS:
            run.failures = 0
        if run.failures >= MAX_CONSECUTIVE_FAILURES:
            run.gave_up = True
            diagnostics.capture("background", "PgBouncer keeps stopping and was given up on", source="sidecar:pgbouncer", group="sidecar:pgbouncer",
                                context={"instance": inst.id, "restarts": run.failures})
            run.error = run.error or "PgBouncer keeps stopping. Check the log, then enable the endpoint again."
            return
        run.retry_at = now + min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * 2 ** run.failures)
    if now < run.retry_at:
        return
    failures = run.failures + 1
    try:
        with _lock(inst):
            _runs.pop(inst.id, None)
            _spawn(inst)
    except LakebaseError as e:
        diagnostics.capture("background", "PgBouncer could not be restarted", source="sidecar:pgbouncer", group="sidecar:pgbouncer", context={"instance": inst.id, "restarts": failures})
        run.failures, run.error, run.retry_at, run.started = failures, e.message, 0.0, now
        _runs[inst.id] = run
        return
    fresh = _runs.get(inst.id)
    if fresh is not None:
        fresh.failures = failures
        diagnostics.succeeded("sidecar:pgbouncer", "sidecar:pgbouncer")
    log.warning("Managed PostgreSQL: restarted PgBouncer of %s", inst.id)


def _maintain(inst: instances.Instance) -> None:
    with _lock(inst):
        if not is_running(inst):
            return
        renewed = tls.ensure(inst, settings(inst)["hostnames"])
        _refresh(inst)
        if renewed:
            reload(inst)
        kill_clients(inst)
        try:
            credentials.end_expired_sessions(inst)
            credentials.reconcile(inst)
        except LakebaseError:
            return
        credentials.record_use(inst, activity.last_logins(log_path(inst)))
        if log_path(inst).exists() and log_path(inst).stat().st_size > LOG_MAX_BYTES:
            _cap(log_path(inst), LOG_MAX_BYTES)
            reload(inst)


def _watch_expiry(inst: instances.Instance, run: _Run) -> None:
    """A credential whose time ran out must stop working on the spot, not at the next maintenance pass: drop it from the pooler's files and end its sessions."""
    expired = credentials.expired_roles(inst)
    fresh = expired - run.expired
    run.expired = expired
    if fresh:
        sync(inst)
        credentials.end_expired_sessions(inst)


def _supervise_once(inst_id: str, run: _Run, maintain: bool) -> None:
    inst = instances.get(inst_id)
    if run.proc.poll() is not None:
        if not run.gave_up and settings(inst)["enabled"]:
            _restart_later(inst, run)
        return
    _watch_expiry(inst, run)
    if maintain:
        _maintain(inst)


def _supervise() -> None:
    last_maintenance = 0.0
    while not _stop_event.wait(SUPERVISE_SECONDS):
        maintain = time.monotonic() - last_maintenance >= MAINTENANCE_SECONDS
        if maintain:
            last_maintenance = time.monotonic()
        for inst_id, run in list(_runs.items()):
            try:
                _supervise_once(inst_id, run, maintain)
            except Exception as e:  # noqa: BLE001 - one instance's failure must not stop the others being looked after
                diagnostics.capture("background", e, source="scheduler:lakebase-pooler", context={"instance": inst_id})
                log.exception("Managed PostgreSQL: pooler supervision of %s failed", inst_id)


def stop_all() -> None:
    """Stop every PgBouncer this process started (the application is shutting down). The settings keep `enabled`, so the next start brings them back."""
    _stop_event.set()
    for inst_id in list(_runs):
        run = _runs.get(inst_id)
        if run is not None and run.proc.poll() is None:
            _signal_group(run.proc.pid, signal.SIGTERM)
    for inst_id in list(_runs):
        run = _runs.pop(inst_id, None)
        if run is None:
            continue
        try:
            run.proc.wait(timeout=STOP_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            _signal_group(run.proc.pid, signal.SIGKILL)
        try:
            (instances.work_dir(inst_id, "pgbouncer") / PID_FILE).unlink(missing_ok=True)
        except OSError:
            pass


def _start_enabled() -> None:
    """Application start: bring back every endpoint that was on. A missing PgBouncer or a busy port is logged, never raised."""
    if not workers.is_primary():
        return
    for inst in instances.list_all():
        if inst.kind == "remote" or not inst.managed or not settings(inst)["enabled"]:
            continue
        try:
            enable(inst)
        except LakebaseError as e:
            diagnostics.capture("background", "PgBouncer was not started at application start", source="sidecar:pgbouncer", group="sidecar:pgbouncer", context={"instance": inst.id, "stage": "start"})
            log.warning("Managed PostgreSQL: PgBouncer of %s was not started: %s", inst.id, e.message)


def _drop(inst: instances.Instance) -> None:
    """A clone is being deleted."""
    with _lock(inst):
        _halt(inst)
        credentials.drop_all(inst)
        tls.forget(inst)
        store.kv_delete(inst.id, SETTINGS_KEY)
        store.secret_delete(inst.id, ADMIN_SECRET)


instances.on_startup(_start_enabled)
instances.on_shutdown(stop_all)
instances.on_drop(_drop)
atexit.register(stop_all)
