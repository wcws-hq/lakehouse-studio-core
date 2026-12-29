# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Copying one environment's state into another (control-plane side; may run while the source environment is running).

Three operations:

* `snapshot()` makes a consistent copy of a source environment for a new one.
* `provision_empty()` prepares a destination that starts from nothing.
* `copy_connections()` copies connection stores (LLM providers, cloud accounts, git credentials, ...) between two
  environments, replacing the matching rows in the destination only.

How consistency is reached on a live source
    SQLite files (*.sqlite, *.sqlite3 and *.db files that carry the SQLite header): the online backup API, never a file copy,
    so a database in WAL mode is read as one snapshot. The warehouse (DuckDB): the engine's cross-process advisory lock
    (flock on <data root>/duckdb.lock, see app/engines/duckdb_engine.py) is taken exclusively with a timeout. While it is
    held no statement and no dbt run has the file open, DuckDB has closed (checkpointed) it, and file + .wal are copied
    byte for byte. A copy keeps views, macros, sequences and settings exactly, which EXPORT DATABASE/ATTACH COPY would only
    approximate, and it needs no second DuckDB version on disk. Delta tables: `_delta_log` of every table is copied before
    its data files, so the log never names a file that was not copied. Everything else is copied as files; large
    immutable caches (Spark ivy jars, Unity Catalog jars) are hard-linked, which costs no space.

What is never copied: control/, envs/, logs/ (not environment state), lock/pid/socket/log files, SQLite sidecars,
    the managed PostgreSQL cluster (the new environment runs initdb itself), the Spark Derby metastore and warehouse and
    the Unity Catalog H2 metadata (both record absolute table locations of the source and are locked by their running
    server, so a copy would point the clone at the source's data), serverless clusters, sky homes and worker state (they
    belong to the source), and identity (auth.sqlite, auth_secret: users, credentials, SSO and sessions are shared by all
    environments). `snapshot()` reports every policy skip in its result.

Paths and runtime state: absolute paths that point into the source root are rewritten to the destination in the stores that
    hold them (Delta table registry, vector documents, git repository URLs and .git/config, ingestion pipelines, user
    authored content such as notebooks, queries and dashboards), in DuckDB view definitions (delta_scan('<path>')) and in the
    Unity Catalog classpath. Paths outside the source root (external locations) are left alone. Work that was in
    flight (running apps, serving endpoints, job runs, ingestion runs, warehouses, builds) is reset to stopped or marked
    interrupted, application ports and pids are cleared, so nothing in the clone refers to a process or a port of the source.

Secrets
    exclude_secrets=False copies everything, including the key files that decrypt the ciphertext stores (ai/secret.key,
    ai/master.key, cloud/secret.key, docintel/secret.key, git/secret.key, ingest/secret.key, notify/secret.key, notify/vapid_private.pem, secrets/secret.key), so the copy is a
    working duplicate. exclude_secrets=True leaves no credential behind: the cloud/, ai/ and secrets/ directories, destinations.sqlite,
    marketplace/profiles and every key file are not copied; ai providers' secrets, API virtual keys, MCP environment and auth
    secrets, hosted app environment values, ingestion source passwords/tokens/keys, alert webhook URLs, per-user notification
    destinations, push subscriptions and the mail server, git credentials (webhook secrets get fresh random values under a
    fresh git key), marketplace providers, MLflow gateway secrets and webhooks, external engine passwords, API tokens and
    job notification destinations are emptied. Identity itself is never copied (see above).

`copy_connections()` runs while the destination instance is STOPPED. Ciphertext is decrypted with the source's key and
    re-encrypted with the destination's key (created when missing), so rows already in the destination stay readable.
    Rows are matched by their identity (provider name, credential name, marketplace provider id, engine name, MCP server
    name); matching rows are replaced, other rows of the destination are kept. Cloud connections and notification
    destinations are file-level stores and replace the destination's copy wholesale.
"""
import fcntl
import json
import os
import re
import secrets as pysecrets
import shutil
import sqlite3
import stat
import time
import uuid
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Literal

import duckdb
from cryptography.fernet import Fernet

LOCK_TIMEOUT = float(os.environ.get("LAKEHOUSE_WAREHOUSE_LOCK_TIMEOUT", "120"))
WAREHOUSE_LOCK = "duckdb.lock"  # relative to the data root; must match app.engines.duckdb_engine.LOCK_PATH
TEMPLATE_DBT = Path(__file__).resolve().parent / "templates" / "dbt_project"
INTERRUPTED = "Interrupted by an environment clone"

Progress = Callable[[str], None]
UnboundViews = Literal["fail", "keep", "drop"]

CONNECTION_KINDS: list[dict[str, str]] = [
    {"id": "llm_providers", "label": "LLM providers",
     "description": "AI gateway provider connections with their API keys. Models, routes and virtual keys are not copied."},
    {"id": "cloud", "label": "Cloud accounts and SSH hosts",
     "description": "Every cloud connection, SSH host, pinned host key and worker record, with the vault key that decrypts them."},
    {"id": "git", "label": "Git credentials",
     "description": "Access tokens and SSH keys used by Git folders, and known hosts. Repositories are not copied."},
    {"id": "destinations", "label": "Notification destinations",
     "description": "Workspace destinations (Slack, email, webhooks) that alerts and jobs notify."},
    {"id": "mcp_servers", "label": "MCP servers",
     "description": "External MCP server registrations with their environment values and auth secrets."},
    {"id": "marketplace_providers", "label": "Delta Sharing providers",
     "description": "Marketplace providers with their sharing profiles and bearer tokens. Installed datasets are not copied."},
    {"id": "engines", "label": "External engine connections",
     "description": "Connection settings and passwords of engines pointed at an external server. Managed local engines are not copied."},
]


class CloneError(Exception):
    """A clone step failed; the message is meant for the user."""


# ---------------------------------------------------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------------------------------------------------

class _PathSwap:
    """Rewrites every spelling of the source root inside a string to the destination root, at path boundaries only."""

    def __init__(self, src_root: Path, dst_root: Path, also_roots: tuple[Path, ...] = ()) -> None:
        spellings = {s for r in (src_root, *also_roots) for s in (str(r), str(r.resolve()))}
        self.roots = sorted(spellings, key=len, reverse=True)
        self.dst = str(dst_root.resolve())
        self._re = re.compile("(?:" + "|".join(re.escape(r) for r in self.roots) + r")(?![A-Za-z0-9_.\-])")

    def __call__(self, text: str) -> str:
        return self._re.sub(lambda _m: self.dst, text)

    def mentions(self, text: str) -> bool:
        return any(r in text for r in self.roots)


@dataclass
class _Ctx:
    src_root: Path
    dst_root: Path
    exclude_secrets: bool
    port_shift: int
    swap: _PathSwap
    skip_prefixes: tuple[str, ...] = ()


@dataclass
class _Stats:
    files: int = 0
    bytes: int = 0
    sqlite: int = 0
    skipped: list[dict[str, str]] = field(default_factory=list)


# ---------------------------------------------------------------------------------------------------------------------
# SQLite helpers
# ---------------------------------------------------------------------------------------------------------------------

_SQLITE_SUFFIXES = (".sqlite", ".sqlite3", ".db")
_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")


def _is_sqlite(path: Path) -> bool:
    if path.suffix not in _SQLITE_SUFFIXES:
        return False
    try:
        with path.open("rb") as f:
            return f.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def _drop_sidecars(path: Path) -> None:
    for suffix in _SIDECAR_SUFFIXES:
        path.with_name(path.name + suffix).unlink(missing_ok=True)


def _backup_sqlite(src: Path, dst: Path) -> None:
    """Consistent copy of a live SQLite database through the online backup API (one step: the source is read at one point in time)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.unlink(missing_ok=True)
    _drop_sidecars(dst)
    last: Exception | None = None
    for attempt in range(8):
        try:
            try:
                source = sqlite3.connect(f"{src.as_uri()}?mode=ro", uri=True, timeout=30)
            except sqlite3.OperationalError:
                source = sqlite3.connect(src, timeout=30)
            with closing(source), closing(sqlite3.connect(dst)) as target:
                source.backup(target)
            mode = stat.S_IMODE(src.stat().st_mode)
            os.chmod(dst, mode | stat.S_IRUSR | stat.S_IWUSR)
            return
        except sqlite3.OperationalError as e:  # locked by a writer for longer than the busy timeout; try again
            last = e
            dst.unlink(missing_ok=True)
            _drop_sidecars(dst)
            time.sleep(0.5 * (attempt + 1))
    raise CloneError(f"could not read {src.name} consistently: {last}")


def _table_cols(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f'pragma table_info("{table}")')}


def _exec(conn: sqlite3.Connection, table: str, sql: str, params: tuple[Any, ...] = (), need: tuple[str, ...] = ()) -> None:
    """Run `sql` only when `table` exists and has every column in `need` (stores differ between versions)."""
    cols = _table_cols(conn, table)
    if cols and set(need) <= cols:
        conn.execute(sql, params)


def _rewrite_column(conn: sqlite3.Connection, table: str, column: str, swap: _PathSwap) -> None:
    if column not in _table_cols(conn, table):
        return
    where = " or ".join('instr("%s", ?) > 0' % column for _ in swap.roots)
    rows = conn.execute(f'select rowid, "{column}" from "{table}" where typeof("{column}") = \'text\' and ({where})', swap.roots).fetchall()
    for rowid, value in rows:
        conn.execute(f'update "{table}" set "{column}" = ? where rowid = ?', (swap(value), rowid))


def _rows(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
    conn.row_factory = sqlite3.Row
    return conn.execute(sql, params).fetchall()


def _upsert(conn: sqlite3.Connection, table: str, row: dict[str, Any], match: str) -> None:
    """Replace the row of `table` whose `match` column equals the row's value (keeping its primary key when it is not `match`), or insert it."""
    cols = _table_cols(conn, table)
    data = {k: v for k, v in row.items() if k in cols}
    existing = conn.execute(f'select rowid from "{table}" where "{match}" = ?', (data[match],)).fetchone()
    if existing is not None:
        sets = [k for k in data if k not in ("id", match)] if "id" in cols and match != "id" else [k for k in data if k != match]
        if sets:
            conn.execute(f'update "{table}" set ' + ", ".join(f'"{k}" = ?' for k in sets) + " where rowid = ?", (*[data[k] for k in sets], existing[0]))
        return
    if "id" in data and match != "id" and conn.execute(f'select 1 from "{table}" where id = ?', (data["id"],)).fetchone():
        data["id"] = uuid.uuid4().hex[:12]  # same id, different identity: the destination keeps its own row
    conn.execute(f'insert into "{table}" (' + ", ".join(f'"{k}"' for k in data) + ") values (" + ",".join("?" * len(data)) + ")", tuple(data.values()))


def _ensure_table(dst: sqlite3.Connection, src: sqlite3.Connection, table: str) -> None:
    """Create `table` in the destination from the source's own DDL when the destination store has never run."""
    if _table_cols(dst, table):
        return
    row = src.execute("select sql from sqlite_master where type = 'table' and name = ?", (table,)).fetchone()
    if row is None:
        raise CloneError(f"the source has no {table} table")
    dst.execute(row[0])


# ---------------------------------------------------------------------------------------------------------------------
# Keys (Fernet) shared by the ciphertext stores
# ---------------------------------------------------------------------------------------------------------------------

def _load_key(path: Path) -> Fernet | None:
    try:
        return Fernet(path.read_bytes().strip())
    except FileNotFoundError:
        return None


def _write_key(path: Path) -> Fernet:
    path.parent.mkdir(parents=True, exist_ok=True)
    key = Fernet.generate_key()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    return Fernet(key)


def _ensure_key(path: Path) -> Fernet:
    return _load_key(path) or _write_key(path)


def _reseal(value: str | None, src: Fernet | None, dst: Fernet, prefix: str = "") -> str | None:
    """Re-encrypt one stored token (optionally behind a marker prefix). Empty and unprefixed values are returned as they are."""
    if not value or not value.startswith(prefix):
        return value
    token = value[len(prefix):]
    if not token:
        return value
    if src is None:
        raise CloneError("the source has encrypted values but its key file is missing")
    return prefix + dst.encrypt(src.decrypt(token.encode())).decode()


# ---------------------------------------------------------------------------------------------------------------------
# Store hooks: what to reset, rewrite and empty in each copied SQLite database (keyed by path relative to the root)
# ---------------------------------------------------------------------------------------------------------------------

# Columns holding user-authored text that can mention the source root (file paths, volume paths, read_csv('...')).
_CONTENT_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "workspace.sqlite": (("nodes", "content"), ("versions", "content")),
    "queries.sqlite": (("queries", "statement"),),
    "query_assets.sqlite": (("versions", "statement"), ("visualizations", "config")),
    "dashboards.sqlite": (("dashboards", "draft"), ("dashboards", "published")),
    "jobs.sqlite": (("jobs", "tasks"), ("jobs", "parameters"), ("task_runs", "config")),
    "prep.sqlite": (("flows", "graph"),),
    "vyx.sqlite": (("spaces", "instructions"), ("spaces", "example_sqls"), ("spaces", "sql_expressions"), ("spaces", "join_specs"), ("benchmarks", "sql"),
                   ("bench_results", "expected_sql"), ("bench_results", "generated_sql")),
    "agents/agents.sqlite": (("skill_versions", "python_code"), ("skill_versions", "instructions")),
    "lake/lake.sqlite": (("delta_tables", "path"),),
    "vector/vector.sqlite": (("documents", "stored_path"),),
    "git/git.sqlite": (("repos", "url"),),
}


def _hook_apps(c: sqlite3.Connection, x: _Ctx) -> None:
    c.execute("update apps set status = 'stopped', port = null, pid = null, owner_pid = null, started_at = null")
    _exec(c, "apps", "update apps set exit_code = null", need=("exit_code",))
    _exec(c, "app_deployments", "update app_deployments set status = 'failed', finished_at = ?, error = ? where finished_at is null",
          (int(time.time() * 1000), INTERRUPTED), ("status", "finished_at", "error"))
    if x.exclude_secrets:
        _exec(c, "app_env", "update app_env set value = ''")


def _hook_ml(c: sqlite3.Connection, x: _Ctx) -> None:
    c.execute("update endpoints set desired_state = 'stopped'")
    if x.port_shift:
        c.execute("update endpoints set port = -port")  # two steps: a one-step shift can collide with a port that has not moved yet
        c.execute("update endpoints set port = -port + ?", (x.port_shift,))
    c.execute("update jobs set status = 'failed', error = ?, finished_at = ? where status = 'running'", (INTERRUPTED, int(time.time() * 1000)))
    if x.exclude_secrets:
        _exec(c, "acl", "delete from acl where kind = 'secret'")  # the access lists of secrets that are not copied


def _hook_compute(c: sqlite3.Connection, x: _Ctx) -> None:
    c.execute("update warehouses set state = 'Stopped', last_error = null")
    for name, raw in c.execute("select name, config from engine_config").fetchall():
        cfg = json.loads(raw)
        if cfg.get("managed"):  # a managed cluster is initialised by the new environment, with its own port and password
            c.execute("delete from engine_config where name = ?", (name,))
        elif x.exclude_secrets and cfg.get("password"):
            c.execute("update engine_config set config = ? where name = ?", (json.dumps({**cfg, "password": ""}), name))


def _hook_jobs(c: sqlite3.Connection, x: _Ctx) -> None:
    now = int(time.time() * 1000)
    c.execute("update job_runs set status = 'failed', end_time = ?, error = ? where status in ('pending', 'running')", (now, INTERRUPTED))
    c.execute("update task_runs set status = 'failed', end_time = ?, error = ? where status = 'running'", (now, INTERRUPTED))
    c.execute("update task_runs set status = 'skipped' where status = 'pending' and run_id in (select id from job_runs where error = ?)", (INTERRUPTED,))
    c.execute("update dbt_runs set status = 'error', end_time = ?, returncode = -1 where status in ('pending', 'running')", (now,))
    if x.exclude_secrets:
        _exec(c, "job_destinations", "delete from job_destinations")
        if "notifications" in _table_cols(c, "jobs"):
            for job_id, raw in c.execute("select id, notifications from jobs").fetchall():
                cfg = json.loads(raw) if raw else {}
                if cfg.get("destinations"):
                    c.execute("update jobs set notifications = ? where id = ?", (json.dumps({**cfg, "destinations": []}), job_id))


def _hook_alerts(c: sqlite3.Connection, x: _Ctx) -> None:
    if x.exclude_secrets:
        _exec(c, "destinations", "delete from destinations")
        _exec(c, "workspace_links", "delete from workspace_links")


def _hook_ingest(c: sqlite3.Connection, x: _Ctx) -> None:
    c.execute("update runs set status = 'failed', finished_at = ?, error = ? where status = 'running'", (int(time.time() * 1000), INTERRUPTED))
    for column in ("source", "target"):
        _rewrite_column(c, "pipelines", column, x.swap)
    if x.exclude_secrets:
        from app.ingest.models import mask_secrets  # the single definition of where each source kind keeps its secrets

        for pid, kind, raw in c.execute("select id, kind, source from pipelines").fetchall():
            masked, present = mask_secrets(kind, json.loads(raw))
            if present:
                c.execute("update pipelines set source = ? where id = ?", (json.dumps(masked), pid))


def _hook_vector(c: sqlite3.Connection, x: _Ctx) -> None:
    c.execute("update indexes set status = 'error', error = ?, progress_done = null, progress_total = null where status = 'building'", (INTERRUPTED,))
    c.execute("update documents set status = 'error', error = ? where status = 'building'", (INTERRUPTED,))
    _exec(c, "indexes", "update indexes set worker = null", need=("worker",))
    _exec(c, "documents", "update documents set worker = null", need=("worker",))


def _hook_agents(c: sqlite3.Connection, x: _Ctx) -> None:
    c.execute("update runs set status = 'error', error = ? where status = 'running'", (INTERRUPTED,))
    c.execute("update eval_runs set status = 'error', error = ?, finished_at = ? where status = 'running'",
              (INTERRUPTED, time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())))
    _exec(c, "runs", "update runs set worker = null", need=("worker",))
    _exec(c, "eval_runs", "update eval_runs set worker = null", need=("worker",))


def _hook_vyx(c: sqlite3.Connection, x: _Ctx) -> None:
    c.execute("update bench_runs set status = 'failed' where status = 'running'")


def _hook_serverless(c: sqlite3.Connection, x: _Ctx) -> None:
    """Pools are templates and stay; clusters, billing segments, events, runs and sky ports describe the source's live compute."""
    for table in ("segments", "runs", "events", "clusters", "sky_envs"):
        _exec(c, table, f'delete from "{table}"')


def _hook_git(c: sqlite3.Connection, x: _Ctx) -> None:
    if not x.exclude_secrets:
        return
    c.execute("delete from credentials")
    c.execute("update repos set credential_id = null")
    fresh = _write_key(x.dst_root / "git" / "secret.key")  # the source key is not copied; webhooks get new secrets under a new key
    for (repo_id,) in c.execute("select id from repos").fetchall():
        sealed = fresh.encrypt(json.dumps({"secret": pysecrets.token_urlsafe(32)}, separators=(",", ":")).encode()).decode()
        c.execute("update repos set webhook_secret = ? where id = ?", (sealed, repo_id))


def _hook_notify(c: sqlite3.Connection, x: _Ctx) -> None:
    if x.exclude_secrets:
        _exec(c, "destinations", "delete from destinations")
        _exec(c, "push_subscriptions", "delete from push_subscriptions")
        _exec(c, "config", "delete from config where key = 'mail_server'")


def _hook_ai(c: sqlite3.Connection, x: _Ctx) -> None:
    if x.exclude_secrets:
        c.execute("update providers set secrets = ''")
        _exec(c, "virtual_keys", "delete from virtual_keys")


def _hook_mcp(c: sqlite3.Connection, x: _Ctx) -> None:
    if x.exclude_secrets:
        c.execute("update servers set env = '', auth_secret = ''")


def _hook_marketplace(c: sqlite3.Connection, x: _Ctx) -> None:
    if x.exclude_secrets:
        c.execute("delete from providers")
        _exec(c, "installed", "update installed set provider_id = null", need=("provider_id",))


def _hook_settings(c: sqlite3.Connection, x: _Ctx) -> None:
    if x.exclude_secrets:
        _exec(c, "tokens", "delete from tokens")


def _hook_mlflow(c: sqlite3.Connection, x: _Ctx) -> None:
    if not x.exclude_secrets:
        return
    _exec(c, "webhooks", "delete from webhooks")
    _exec(c, "endpoint_model_mappings", "delete from endpoint_model_mappings where model_definition_id in (select model_definition_id from model_definitions where secret_id is not null)")
    _exec(c, "model_definitions", "delete from model_definitions where secret_id is not null")
    _exec(c, "secrets", "delete from secrets")


def _hook_ops(c: sqlite3.Connection, x: _Ctx) -> None:
    _exec(c, "webhook_attempts", "delete from webhook_attempts")  # a clone never re-sends the source's queue and starts with an empty delivery log
    _exec(c, "webhook_deliveries", "delete from webhook_deliveries")
    _exec(c, "usage_daily", "delete from usage_daily")  # a clone starts a fresh usage ledger (quota limits in kv are kept)
    _exec(c, "quota_notices", "delete from quota_notices")
    _exec(c, "kv", "delete from kv where key in ('audit_forward', 'audit_forward_secret', 'audit_verify')")  # a clone never forwards into the source's audit sink and re-verifies its own chain
    if x.exclude_secrets:
        _exec(c, "webhook_subscriptions", "delete from webhook_subscriptions")  # the signing secrets are sealed with ops/secret.key, which is not copied
        _exec(c, "kv", "delete from kv where key = 'backup_schedule'")  # holds the sealed passphrase of scheduled backups


def _hook_docintel(c: sqlite3.Connection, x: _Ctx) -> None:
    # Runs, evaluations and batches that were in flight are recovered by the new environment's own start-up (they carry the source's worker id).
    if x.exclude_secrets:  # documents encrypted with the key that is not copied cannot be read: they become purged, as after a retention purge, and keep their results
        _exec(c, "parses", "delete from parses where encrypted = 1")
        _exec(c, "documents", "update documents set status = 'purged', blob_path = null, parse_hash = null where encrypted = 1 and status != 'purged'")


_HOOKS: dict[str, Callable[[sqlite3.Connection, _Ctx], None]] = {
    "apps.sqlite": _hook_apps, "ml.sqlite": _hook_ml, "compute.sqlite": _hook_compute, "jobs.sqlite": _hook_jobs,
    "alerts.sqlite": _hook_alerts, "ingest.sqlite": _hook_ingest, "vector/vector.sqlite": _hook_vector,
    "agents/agents.sqlite": _hook_agents, "vyx.sqlite": _hook_vyx, "serverless/serverless.sqlite": _hook_serverless,
    "git/git.sqlite": _hook_git, "notify/notify.sqlite": _hook_notify, "ai.sqlite": _hook_ai, "mcp/mcp.sqlite": _hook_mcp,
    "marketplace.sqlite": _hook_marketplace, "settings.sqlite": _hook_settings, "ml/mlflow.db": _hook_mlflow,
    "ops/ops.sqlite": _hook_ops, "docintel/docintel.sqlite": _hook_docintel,
}


def _sanitize(path: Path, rel: str, x: _Ctx) -> None:
    hook = _HOOKS.get(rel)
    columns = _CONTENT_COLUMNS.get(rel, ())
    if hook is None and not columns:
        return
    with closing(sqlite3.connect(path, timeout=30)) as c:
        c.execute("pragma foreign_keys = off")  # resets edit rows in isolation; referential cleanup is spelled out in each hook
        for table, column in columns:
            _rewrite_column(c, table, column, x.swap)
        if hook is not None:
            hook(c, x)
        c.commit()
        c.execute("vacuum")  # rewritten and emptied values must not survive in free pages of the file


def _check_sqlite(path: Path) -> None:
    with closing(sqlite3.connect(path)) as c:
        result = c.execute("pragma integrity_check").fetchone()[0]
        c.execute("pragma wal_checkpoint(truncate)")
    if result != "ok":
        raise CloneError(f"the copy of {path.name} failed its integrity check: {result}")


# ---------------------------------------------------------------------------------------------------------------------
# What is copied, hard-linked, rewritten or skipped
# ---------------------------------------------------------------------------------------------------------------------

_NOISE_NAMES = {"__pycache__", ".DS_Store"}
_NOISE_SUFFIXES = (".lock", ".pid", ".sock", ".lck", ".log") + _SIDECAR_SUFFIXES
_NOT_STATE_TOP = {"control", "envs", "logs"}


def prefix_matches(rel: str, prefix: str) -> bool:
    """True when `rel` is `prefix` or lies below it; a `*` segment of `prefix` stands for any one name."""
    r, p = rel.split("/"), prefix.split("/")
    return len(r) >= len(p) and all(a == "*" or a == b for a, b in zip(p, r))


# path (relative, '/'-joined) -> reason; matches the path itself and everything below it
_ALWAYS_SKIP: dict[str, str] = {
    "postgres": "managed PostgreSQL cluster: the new environment runs initdb itself",
    "auth.sqlite": "identity is shared by all environments",
    "auth_secret": "identity is shared by all environments",
    "spark/metastore": "the Derby metastore records the source's absolute table locations and is locked by a running Spark session",
    "spark/warehouse": "Spark managed tables are only reachable through the metastore, which is not copied",
    "lake/uc/server": "Unity Catalog H2 metadata records the source's absolute table locations",
    "lake/uc/managed": "Unity Catalog managed storage is only reachable through its metadata, which is not copied",
    "lake/uc/tables": "Unity Catalog external tables are only reachable through its metadata, which is not copied",
    "serverless/local": "serverless worker processes belong to the source",
    "serverless/sky": "SkyPilot clusters and their credential homes belong to the source",
    "serverless/artifacts": "serverless run artifacts belong to the source's run history, which is not copied",
    "serverless/bundles": "serverless task bundles belong to the source's run history, which is not copied",
    "ml/pids": "process records of the source",
    "lake/chdb/status": "chDB server status file of the source process",
    "agents/skill-tmp": "scratch space",
    "git/worktrees": "job checkouts of the source",
    "git/askpass.sh": "regenerated on use",
    "lakebase/clones": "restored PostgreSQL clusters of Managed PostgreSQL are live database files: restore them from a managed PostgreSQL backup",
    "lakebase/*/backrest": "the pgBackRest repository of a managed PostgreSQL instance is Managed PostgreSQL's own backup store",
    "lakebase/*/pgbouncer": "pooler configuration, access file and TLS key of a managed PostgreSQL instance are regenerated from its store and vault",
    "lakebase/*/postgrest": "Data API configuration of a managed PostgreSQL instance is regenerated",
}

_SECRET_SKIP: dict[str, str] = {
    "cloud": "cloud credential store and its vault key",
    "ai": "AI gateway master key, provider key and generated gateway configuration",
    "destinations.sqlite": "notification destination URLs carry credentials",
    "compute/secret.key": "engine password vault key",
    "marketplace/profiles": "Delta Sharing profiles carry bearer tokens",
    "git/secret.key": "git credential vault key",
    "ingest/secret.key": "ingestion pipeline vault key",
    "notify/secret.key": "notification vault key",
    "notify/vapid_private.pem": "web push signing key",
    "ops/secret.key": "operations vault key (outbound webhook signing secrets, backup passphrases)",
    "docintel/secret.key": "Document Intelligence key that encrypts stored documents and parsed text",
    "secrets": "secrets manager database (environment and user scope) and its vault key; workspace-scoped secrets live in control/ and are shared",
}

_LINK_PREFIXES = ("spark/ivy", "lake/uc/dist/cache", "lake/uc/dist/coursier.jar")
_MAX_TEXT_REWRITE = 8 * 1024 * 1024


def _needs_text_rewrite(parts: tuple[str, ...]) -> bool:
    suffix = Path(parts[-1]).suffix
    if parts == ("lake", "uc", "dist", "classpath.txt"):
        return True
    if parts[:2] == ("ingest", "pipelines"):
        return suffix in (".json", ".yaml", ".yml", ".toml")
    if parts[:2] == ("git", "repos") and parts[3:] == (".git", "config"):
        return True
    return parts[:2] == ("ml", "feast_repo") and suffix in (".yaml", ".yml")


class _Walker:
    def __init__(self, x: _Ctx, special: set[str], stats: _Stats) -> None:
        self.x = x
        self.special = special
        self.stats = stats

    def skip_reason(self, parts: tuple[str, ...], path: str, is_dir: bool) -> tuple[str, bool] | None:
        """(reason, report) when the entry is not copied."""
        name = parts[-1]
        if path in self.special:
            return "handled separately", False
        if name in _NOISE_NAMES or name.endswith(_NOISE_SUFFIXES) or (name == "worktrees" and len(parts) > 1 and parts[-2] == ".git"):
            return "runtime file", False
        rel = "/".join(parts)
        if len(parts) == 1 and name in _NOT_STATE_TOP:
            return "not environment state", True
        for table in (_ALWAYS_SKIP, _SECRET_SKIP if self.x.exclude_secrets else {}, dict.fromkeys(self.x.skip_prefixes, "left out on request")):
            for prefix, reason in table.items():
                if prefix_matches(rel, prefix):
                    return reason, True
        return None

    def copy_dir(self, src: Path, dst: Path, parts: tuple[str, ...]) -> None:
        dst.mkdir(parents=True, exist_ok=True)
        try:
            entries = sorted(os.scandir(src), key=lambda e: (e.name != "_delta_log", e.name))  # a Delta log first: it never names an uncopied file
        except FileNotFoundError:
            return
        for entry in entries:
            child = parts + (entry.name,)
            reason = self.skip_reason(child, entry.path, entry.is_dir(follow_symlinks=False))
            if reason is not None:
                if reason[1]:
                    self.stats.skipped.append({"path": "/".join(child), "reason": reason[0]})
                continue
            try:
                self.copy_entry(entry, dst / entry.name, child)
            except FileNotFoundError:
                continue  # removed while the source was running
        try:
            os.chmod(dst, stat.S_IMODE(src.stat().st_mode) | stat.S_IRWXU)
        except FileNotFoundError:
            pass

    def copy_entry(self, entry: os.DirEntry[str], dst: Path, parts: tuple[str, ...]) -> None:
        src = Path(entry.path)
        if entry.is_symlink():
            target = os.readlink(src)
            dst.unlink(missing_ok=True)
            os.symlink(self.x.swap(target), dst)
            return
        if entry.is_dir(follow_symlinks=False):
            self.copy_dir(src, dst, parts)
            return
        rel = "/".join(parts)
        size = entry.stat(follow_symlinks=False).st_size
        if _is_sqlite(src):
            _backup_sqlite(src, dst)
            _sanitize(dst, rel, self.x)
            _check_sqlite(dst)
            self.stats.sqlite += 1
        elif _needs_text_rewrite(parts) and size <= _MAX_TEXT_REWRITE:
            self.copy_text(src, dst)
        elif any(rel == p or rel.startswith(p + "/") for p in _LINK_PREFIXES):
            _link_or_copy(src, dst)
        else:
            shutil.copy2(src, dst, follow_symlinks=False)
        self.stats.files += 1
        self.stats.bytes += size

    def copy_text(self, src: Path, dst: Path) -> None:
        try:
            text = src.read_text()
        except UnicodeDecodeError:
            shutil.copy2(src, dst)
            return
        dst.write_text(self.x.swap(text))
        shutil.copystat(src, dst)


def _link_or_copy(src: Path, dst: Path) -> None:
    """Immutable cache files are shared by hard link (no space, no copy time); a different filesystem falls back to a copy."""
    dst.unlink(missing_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


# ---------------------------------------------------------------------------------------------------------------------
# Warehouse (DuckDB)
# ---------------------------------------------------------------------------------------------------------------------

@contextmanager
def _warehouse_lock(lock_path: Path, timeout: float) -> Iterator[None]:
    """The engine's exclusive warehouse lock (flock on duckdb.lock), taken from another process."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise CloneError(f"The warehouse is busy (a statement or a dbt run holds it). Waited {timeout:.0f}s; try again when it finishes.") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _copy_warehouse(src: Path, lock_path: Path, dst: Path, swap: _PathSwap, unbound: UnboundViews = "fail") -> tuple[int, list[str]]:
    """Copy file + WAL under the exclusive lock, then point views over files in the source root (delta_scan('...')) at the destination. Returns (views rewritten, views dropped)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    src_wal, dst_wal, part = src.with_name(src.name + ".wal"), dst.with_name(dst.name + ".wal"), dst.with_name(dst.name + ".part")
    with _warehouse_lock(lock_path, LOCK_TIMEOUT):
        shutil.copy2(src, part)
        dst_wal.unlink(missing_ok=True)
        if src_wal.exists():
            shutil.copy2(src_wal, dst_wal)
    part.replace(dst)
    return _repoint_views(dst, swap, unbound)


def repoint_views(duckdb_file: Path, from_root: Path, to_root: Path) -> int:
    """Point the views of a DuckDB file that name `from_root` at `to_root` (which must already hold the data they read). Returns views rewritten."""
    return _repoint_views(duckdb_file, _PathSwap(from_root, to_root))[0]


def revoke_share_tokens(root: Path) -> int:
    """Revoke every Delta Sharing token held in `root` (the destination must not be running). A recipient's profile names the environment it came from, but the token
    is only a hash in `sharing.sqlite`, so a copy of that store would serve the shared tables to the same recipients unless this is done. Returns tokens revoked."""
    db = root / "sharing.sqlite"
    if not db.is_file():
        return 0
    with closing(sqlite3.connect(db, timeout=30)) as c:
        if "revoked_at" not in _table_cols(c, "tokens"):
            return 0
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
        revoked = c.execute("update tokens set revoked_at = ? where revoked_at is null", (stamp,)).rowcount
        if _table_cols(c, "activations"):  # a link nobody opened would otherwise keep its sealed token in the copy
            c.execute("update activations set superseded_at = ?, sealed = '' where used_at is null and superseded_at is null", (stamp,))
        c.commit()
    return revoked


def _repoint_views(duckdb_file: Path, swap: _PathSwap, unbound: UnboundViews = "fail") -> tuple[int, list[str]]:
    """Rewrite the views of a DuckDB file that name the source root (delta_scan('...')) through `swap`. DuckDB binds a view when it is created, so a
    view whose new location holds no data cannot be re-created: `unbound` says what happens then. "fail" is an error, "keep" keeps its definition as it
    was (it still names the source root), "drop" removes the view (the copy must not read another environment's files). Returns (views rewritten, views dropped)."""
    rewritten, dropped = 0, []
    with closing(duckdb.connect(str(duckdb_file))) as con:
        for schema, name, sql in con.execute("select schema_name, view_name, sql from duckdb_views() where not internal").fetchall():
            new = swap(sql) if sql else sql
            if new == sql:
                continue
            try:
                con.execute(re.sub(r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?VIEW", "CREATE OR REPLACE VIEW", new, count=1, flags=re.IGNORECASE))
            except duckdb.Error as e:
                if unbound == "fail":
                    raise CloneError(f"the view {schema}.{name} cannot be pointed at the copy, which holds none of the data it reads: {str(e).splitlines()[0]}") from e
                if unbound == "drop":
                    con.execute(f'drop view if exists "{schema.replace(chr(34), chr(34) * 2)}"."{name.replace(chr(34), chr(34) * 2)}"')
                    dropped.append(f"{schema}.{name}")
                continue
            rewritten += 1
        con.execute("checkpoint")
    return rewritten, dropped


# ---------------------------------------------------------------------------------------------------------------------
# dbt project
# ---------------------------------------------------------------------------------------------------------------------

_DBT_SKIP_TOP = {"target", "logs", "dbt_packages", "profiles.yml", ".user.yml"}


def _copy_dbt(src: Path, dst: Path) -> int:
    count = 0
    for root, dirs, files in os.walk(src):
        rel = Path(root).relative_to(src)
        dirs[:] = sorted(d for d in dirs if d not in _NOISE_NAMES and not (rel == Path(".") and d in _DBT_SKIP_TOP))
        (dst / rel).mkdir(parents=True, exist_ok=True)
        for name in sorted(files):
            if name in _NOISE_NAMES or (rel == Path(".") and name in _DBT_SKIP_TOP):
                continue
            shutil.copy2(Path(root) / name, dst / rel / name)
            count += 1
    return count


def provision_dbt(dst: Path) -> None:
    """Start a dbt project from the template unless one is there already."""
    if not (dst / "dbt_project.yml").exists():
        shutil.copytree(TEMPLATE_DBT, dst, dirs_exist_ok=True)


# ---------------------------------------------------------------------------------------------------------------------
# Public: snapshot / provision_empty
# ---------------------------------------------------------------------------------------------------------------------

def snapshot(src_root: Path, src_duckdb: Path, src_dbt: Path, dst_root: Path, dst_duckdb: Path, dst_dbt: Path, *,
             exclude_secrets: bool, progress: Progress | None = None, port_shift: int = 0, skip_prefixes: tuple[str, ...] = (),
             also_roots: tuple[Path, ...] = (), dst_logical: Path | None = None, unbound_views: UnboundViews = "fail") -> dict[str, Any]:
    """Copy a (possibly running) source environment into a new destination. See the module docstring for what is copied and how.

    `port_shift` is destination port offset minus source port offset: persisted serving-endpoint ports are moved into the
    destination's range. `skip_prefixes` are paths relative to the root (`lake/delta`) that are left out as well. `also_roots` are further
    spellings of the source root that are rewritten too (a restore from a backup rewrites the staging root the backup recorded), and
    `dst_logical` is the root the copy will live at when it is not `dst_root` (a restore stages next to the live root and moves in): rewritten
    paths name it (DuckDB views are first pointed at `dst_root`, which they must be able to read, and repointed after the move with `repoint_views`).
    `unbound_views` says what happens to a view whose data the copy does not hold (a backup, or a restore of one made without Delta data): "fail", "keep" its
    definition as it was, or "drop" it. Returns {files, bytes, sqlite_databases, warehouse, views_repointed, views_dropped, dbt_files, secrets_excluded, skipped: [{path, reason}]}.
    """
    src_root, dst_root = src_root.resolve(), dst_root.resolve()
    src_duckdb, src_dbt = src_duckdb.resolve(), src_dbt.resolve()
    dst_duckdb, dst_dbt = dst_duckdb.resolve(), dst_dbt.resolve()
    if src_root == dst_root:
        raise CloneError("the destination must be a different directory than the source")
    if not src_root.is_dir():
        raise CloneError(f"the source data directory {src_root} does not exist")
    if src_duckdb.is_file() and src_duckdb.stem != dst_duckdb.stem:
        # DuckDB names a database after its file, and dbt views refer to tables as <name>.<schema>.<table>
        raise CloneError(f"the warehouse file must keep its name: {src_duckdb.name} cannot be copied to {dst_duckdb.name}")
    say = progress or (lambda _m: None)
    x = _Ctx(src_root, dst_root, exclude_secrets, port_shift, _PathSwap(src_root, dst_logical or dst_root, also_roots), tuple(skip_prefixes))
    stats = _Stats()
    special = {str(src_duckdb), str(src_duckdb) + ".wal", str(src_duckdb) + ".tmp", str(src_dbt), str(dst_root)}

    say("Copying stores and files")
    dst_root.mkdir(parents=True, exist_ok=True)
    _Walker(x, special, stats).copy_dir(src_root, dst_root, ())

    views, dropped = 0, []
    has_warehouse = src_duckdb.is_file()
    if has_warehouse:
        say("Copying the warehouse")
        views, dropped = _copy_warehouse(src_duckdb, src_root / WAREHOUSE_LOCK, dst_duckdb, _PathSwap(src_root, dst_root, also_roots), unbound_views)
    dbt_files = 0
    say("Copying the dbt project")
    if src_dbt.is_dir():
        dbt_files = _copy_dbt(src_dbt, dst_dbt)
    provision_dbt(dst_dbt)
    say("Done")
    return {"files": stats.files, "bytes": stats.bytes, "sqlite_databases": stats.sqlite, "warehouse": has_warehouse,
            "views_repointed": views, "views_dropped": dropped, "dbt_files": dbt_files, "secrets_excluded": exclude_secrets, "skipped": stats.skipped}


def not_captured(root: Path, exclude_secrets: bool, skip_prefixes: tuple[str, ...] = ()) -> list[str]:
    """Paths (relative to `root`, each with everything below it) that a snapshot made with these options does not carry: a restore leaves them as they are. A `*` segment
    is replaced by the names that exist in `root`."""
    out: list[str] = []
    for prefix in (*_NOT_STATE_TOP, *_ALWAYS_SKIP, *(_SECRET_SKIP if exclude_secrets else ()), *skip_prefixes):
        if "*" in prefix:
            out.extend(m.relative_to(root).as_posix() for m in root.glob(prefix))
        else:
            out.append(prefix)
    return out


def provision_empty(dst_root: Path, dst_duckdb: Path, dst_dbt: Path) -> None:
    """An empty but valid destination: its data directory, the dbt skeleton and the folder of the warehouse file. No DuckDB file: the engine creates it."""
    dst_root.mkdir(parents=True, exist_ok=True)
    dst_duckdb.parent.mkdir(parents=True, exist_ok=True)
    provision_dbt(dst_dbt)


# ---------------------------------------------------------------------------------------------------------------------
# Public: copy_connections
# ---------------------------------------------------------------------------------------------------------------------

def _open_src(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=30)


def _replace_file_store(src: Path, dst: Path) -> None:
    """Replace a whole SQLite store of the (stopped) destination with a consistent copy of the source's."""
    tmp = dst.with_name(dst.name + ".copy")
    _backup_sqlite(src, tmp)
    _drop_sidecars(dst)
    tmp.replace(dst)


def _copy_llm_providers(src_root: Path, dst_root: Path) -> bool:
    src_db = src_root / "ai.sqlite"
    if not src_db.is_file():
        return False
    with closing(_open_src(src_db)) as s:
        rows = _rows(s, "select * from providers")
        if rows:
            src_key, dst_key = _load_key(src_root / "ai" / "secret.key"), _ensure_key(dst_root / "ai" / "secret.key")
            dst_root.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(dst_root / "ai.sqlite", timeout=30)) as d:
                _ensure_table(d, s, "providers")
                for row in rows:
                    data = dict(row)
                    data["secrets"] = _reseal(data["secrets"], src_key, dst_key, "enc:v1:")
                    _upsert(d, "providers", data, "name")
                d.commit()
    return True


def _copy_cloud(src_root: Path, dst_root: Path) -> bool:
    src_db = src_root / "cloud" / "cloud.sqlite"
    if not src_db.is_file():
        return False
    folder = dst_root / "cloud"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    folder.chmod(0o700)
    _replace_file_store(src_db, folder / "cloud.sqlite")
    key = src_root / "cloud" / "secret.key"
    if key.is_file():
        shutil.copy2(key, folder / "secret.key")
        (folder / "secret.key").chmod(0o600)
    with closing(sqlite3.connect(folder / "cloud.sqlite")) as c:
        _exec(c, "bootstrap_runs", "update bootstrap_runs set status = 'failed', ended_at = ?, error = ? where status = 'running'",
              (time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()), INTERRUPTED))
        c.commit()
    return True


def _copy_git(src_root: Path, dst_root: Path) -> bool:
    src_db = src_root / "git" / "git.sqlite"
    if not src_db.is_file():
        return False
    folder = dst_root / "git"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(_open_src(src_db)) as s:
        rows = _rows(s, "select * from credentials")
        if rows:
            src_key, dst_key = _load_key(src_root / "git" / "secret.key"), _ensure_key(folder / "secret.key")
            with closing(sqlite3.connect(folder / "git.sqlite", timeout=30)) as d:
                _ensure_table(d, s, "credentials")
                for row in rows:
                    data = dict(row)
                    data["secret"] = _reseal(data["secret"], src_key, dst_key)
                    _upsert(d, "credentials", data, "name")
                d.commit()
    known = src_root / "git" / "known_hosts"
    if known.is_file():
        mine = folder / "known_hosts"
        lines = mine.read_text().splitlines() if mine.is_file() else []
        lines += [ln for ln in known.read_text().splitlines() if ln and ln not in lines]
        mine.write_text("\n".join(lines) + "\n")
        mine.chmod(0o600)
    return True


def _copy_destinations(src_root: Path, dst_root: Path) -> bool:
    src_db = src_root / "destinations.sqlite"
    if not src_db.is_file():
        return False
    dst_root.mkdir(parents=True, exist_ok=True)
    _replace_file_store(src_db, dst_root / "destinations.sqlite")
    with closing(sqlite3.connect(dst_root / "destinations.sqlite", timeout=30)) as d:  # URLs are sealed with the notify vault key of their own environment
        rows = d.execute("select id, url from destinations where url like 'enc:v1:%'").fetchall()
        if rows:
            src_key, dst_key = _load_key(src_root / "notify" / "secret.key"), _ensure_key(dst_root / "notify" / "secret.key")
            for did, url in rows:
                d.execute("update destinations set url = ? where id = ?", (_reseal(url, src_key, dst_key, "enc:v1:"), did))
            d.commit()
    return True


def _copy_mcp_servers(src_root: Path, dst_root: Path) -> bool:
    src_db = src_root / "mcp" / "mcp.sqlite"
    if not src_db.is_file():
        return False
    with closing(_open_src(src_db)) as s:
        rows = _rows(s, "select * from servers")
        if rows:
            src_key, dst_key = _load_key(src_root / "ai" / "secret.key"), _ensure_key(dst_root / "ai" / "secret.key")  # MCP secrets are sealed with the AI key
            (dst_root / "mcp").mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(dst_root / "mcp" / "mcp.sqlite", timeout=30)) as d:
                _ensure_table(d, s, "servers")
                for row in rows:
                    data = dict(row)
                    for column in ("env", "auth_secret"):
                        data[column] = _reseal(data[column], src_key, dst_key, "enc:v1:")
                    _upsert(d, "servers", data, "name")
                d.commit()
    return True


def _copy_marketplace_providers(src_root: Path, dst_root: Path) -> bool:
    src_db = src_root / "marketplace.sqlite"
    if not src_db.is_file():
        return False
    with closing(_open_src(src_db)) as s:
        providers = _rows(s, "select * from providers")
        if providers:
            dst_root.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(dst_root / "marketplace.sqlite", timeout=30)) as d:
                _ensure_table(d, s, "providers")
                for row in providers:
                    _upsert(d, "providers", dict(row), "id")
                d.commit()
    if not providers:
        return True
    profiles = dst_root / "marketplace" / "profiles"
    profiles.mkdir(parents=True, exist_ok=True, mode=0o700)
    for row in providers:
        profile = src_root / "marketplace" / "profiles" / f"{row['id']}.json"
        if profile.is_file():
            shutil.copy2(profile, profiles / profile.name)
            (profiles / profile.name).chmod(0o600)
    return True


def _copy_engines(src_root: Path, dst_root: Path) -> bool:
    src_db = src_root / "compute.sqlite"
    if not src_db.is_file():
        return False
    with closing(_open_src(src_db)) as s:
        rows = [r for r in _rows(s, "select * from engine_config") if json.loads(r["config"]).get("managed") is False]
        if rows:
            dst_root.mkdir(parents=True, exist_ok=True)
            src_key, dst_key = _load_key(src_root / "compute" / "secret.key"), _ensure_key(dst_root / "compute" / "secret.key")  # passwords are sealed per environment
            with closing(sqlite3.connect(dst_root / "compute.sqlite", timeout=30)) as d:
                _ensure_table(d, s, "engine_config")
                for row in rows:
                    data = dict(row)
                    cfg = json.loads(data["config"])
                    if cfg.get("password"):
                        cfg["password"] = _reseal(cfg["password"], src_key, dst_key, "enc:v1:")
                    data["config"] = json.dumps(cfg)
                    _upsert(d, "engine_config", data, "name")
                d.commit()
    return True


_COPIERS: dict[str, Callable[[Path, Path], bool]] = {
    "llm_providers": _copy_llm_providers, "cloud": _copy_cloud, "git": _copy_git, "destinations": _copy_destinations,
    "mcp_servers": _copy_mcp_servers, "marketplace_providers": _copy_marketplace_providers, "engines": _copy_engines,
}


def copy_connections(src_root: Path, dst_root: Path, kinds: list[str]) -> list[str]:
    """Copy the connection stores `kinds` from one environment to another; the destination instance must be stopped.

    Returns the kinds copied, in the order given; a kind whose store does not exist in the source is left out.
    """
    unknown = [k for k in kinds if k not in _COPIERS]
    if unknown:
        raise CloneError(f"unknown connection kind: {', '.join(unknown)}")
    src_root, dst_root = src_root.resolve(), dst_root.resolve()
    if src_root == dst_root:
        raise CloneError("the source and the destination are the same environment")
    dst_root.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for kind in dict.fromkeys(kinds):
        if _COPIERS[kind](src_root, dst_root):
            copied.append(kind)
    return copied
