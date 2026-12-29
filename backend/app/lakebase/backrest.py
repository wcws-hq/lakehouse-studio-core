# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""pgBackRest for the managed instances: archiving, backups, health and the scheduler. Restores live in `restore.py`.

One stanza per instance (`lakebase-<instance id>`) with its own files under `work_dir(inst, "backrest")`:

    pgbackrest.conf   paths, repository location, retention, the instance's port and user. Never a secret.
    repo/             the default repository (local disk). Another path or a cloud bucket can be chosen in the settings.
    log/ lock/ spool/ pgBackRest's own log, lock and spool directories (so instances never share a lock)
    keys/             key files for repository types that need a file (Google service account, SFTP private key), mode 0600, written from the vault

How pgBackRest reaches the server. The managed cluster listens on TCP 127.0.0.1 and has no unix socket (`unix_socket_directories=` in the engine). pgBackRest
connects through libpq, and libpq honours `PGHOST`, so every call that needs the database (stanza-create, check, backup) runs with `PGHOST=127.0.0.1`,
`PGUSER` and `PGPASSWORD` of the instance's admin role in its environment, and the configuration carries `pg1-port` and `pg1-user` only. No socket directory
is opened and the password is never written to a file. `archive-push` and `archive-get` (run by the server) do not connect to the database at all.

Secrets (the repository passphrase, S3, Azure keys, the SFTP key passphrase) live in the vault. They reach pgBackRest only as `PGBACKREST_REPO1_*`
environment variables built for each call and, for the archive command that runs inside the server, through the postmaster environment
(`confd.register_env_provider`). A changed secret reaches a running server after its next restart (`restart_required` in the status says so).

Server settings (`archive_mode`, `archive_command`, `archive_timeout`) are the `backrest` block of `lakebase.conf` (see `confd.py`); `wal_level` is in the `wal` block that
`walconf.py` owns, because logical replication needs a say in it too.
`archive_mode` needs a restart, so enabling archiving is an explicit step the person confirms.

The backup history, check results and the scheduler state are kept in the Managed PostgreSQL SQLite file. One operation at a time per instance (a lock file held
for the length of a backup, a restore, a verify or an expire, so a second request answers 409 instead of queueing).
"""
import fcntl
import hashlib
import json
import logging
import os
import re
import shlex
import subprocess
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from app import diagnostics, retry, workers
from app.lakebase import confd, instances, store, tools, walconf
from app.lakebase import sql as lbsql
from app.lakebase.errors import Conflict, LakebaseError, NotFound, Unavailable
from app.notify import service as notify

log = logging.getLogger("uvicorn.error")

SECTION = "backrest"
SETTINGS_KEY = "backrest"
STANZA_KEY = "backrest.stanza"  # {identity, encrypted, at}: the repository the stanza was created in
STATE_KEY = "backrest.schedule_state"
WATCH_KEY = "backrest.archive_watch"  # {since}: when WAL archiving was first seen failing
ALERT_KEY = "backrest.archive_alert"  # {at}: the failure has been notified
COMMIT_KEY = "backrest.last_commit"  # {wal, commit_at}: the newest commit found in the archive, kept for the newest segment it was read from
WAL_SCAN_LIMIT = 32  # segments read back from the newest one when looking for a commit
WAL_GET_TIMEOUT = 120
WALDUMP_TIMEOUT = 120
REPO_SIZE_KEY = "backrest.repo_size"  # {at, bytes}

BACKUP_TYPES = ("full", "diff", "incr")
TRIGGERS = ("manual", "scheduled", "pre-restore")
REPO_TYPES = ("posix", "s3", "azure", "gcs", "sftp")
TOOL = "pgbackrest"

DEFAULT_ARCHIVE_TIMEOUT_SECONDS = 60
MIN_ARCHIVE_TIMEOUT_SECONDS, MAX_ARCHIVE_TIMEOUT_SECONDS = 10, 3600
RETENTION_LIMITS = {"full": (1, 99), "diff": (0, 99), "archive": (1, 99)}
DEFAULT_RETENTION = {"full": 2, "diff": 6, "archive": 2}
MIN_PASSPHRASE = 12
MAX_PASSPHRASE = 256
SECRET_MAX = 8192  # a Google service account file or an SFTP private key is a few KB

# Seconds. One constant per subprocess; none of them can hang a request or a thread for ever.
STANZA_TIMEOUT = 120
CHECK_TIMEOUT = 180
INFO_TIMEOUT = 60
EXPIRE_TIMEOUT = 900
VERIFY_TIMEOUT = 3600
BACKUP_TIMEOUT = 6 * 3600
RESTORE_TIMEOUT = 6 * 3600
PGBACKREST_ARCHIVE_TIMEOUT_SECONDS = 60  # how long `check` and `backup` wait for a WAL segment to reach the archive

ARCHIVE_FAIL_GRACE_SECONDS = 300  # WAL archiving failing for this long is reported unhealthy and notified once
TICK_SECONDS = 30.0
SCHEDULER_THREAD = "lakebase-backups"
STATS_TTL_SECONDS = 20.0
REPO_SIZE_TTL_SECONDS = 300.0
OUTPUT_LIMIT = 4000  # characters of pgBackRest output kept in a stored result
ERROR_LIMIT = 800
HISTORY_MAX_PAGE = 200

# Failed backups are retried through the shared policy (see app/retry.py). Any error is retried: pgBackRest's messages are not worth classifying.
RETRY = retry.RetryPolicy(max_attempts=3, initial_delay_seconds=60, backoff_multiplier=2, max_delay_seconds=600, jitter=True, retry_on="all")

# secret name -> the environment variable pgBackRest reads it from
SECRET_ENV = {
    "cipher": "PGBACKREST_REPO1_CIPHER_PASS",
    "s3_key": "PGBACKREST_REPO1_S3_KEY",
    "s3_key_secret": "PGBACKREST_REPO1_S3_KEY_SECRET",
    "s3_token": "PGBACKREST_REPO1_S3_TOKEN",
    "azure_key": "PGBACKREST_REPO1_AZURE_KEY",
    "sftp_passphrase": "PGBACKREST_REPO1_SFTP_PRIVATE_KEY_PASSPHRASE",
}
# secret name -> (file name under keys/, pgBackRest option that holds the path)
SECRET_FILES = {"gcs_key": ("gcs-service-account.json", "repo1-gcs-key"), "sftp_private_key": ("sftp-private-key", "repo1-sftp-private-key-file")}
REPO_SECRETS = {"posix": (), "s3": ("s3_key", "s3_key_secret", "s3_token"), "azure": ("azure_key",), "gcs": ("gcs_key",), "sftp": ("sftp_private_key", "sftp_passphrase")}
REQUIRED_SECRETS = {"posix": (), "s3": ("s3_key", "s3_key_secret"), "azure": ("azure_key",), "gcs": ("gcs_key",), "sftp": ("sftp_private_key",)}
REPO_FIELDS = {
    "posix": ("path",),
    "s3": ("bucket", "endpoint", "region", "path", "uri_style", "verify_tls"),
    "azure": ("account", "container", "endpoint", "path", "uri_style", "verify_tls"),
    "gcs": ("bucket", "endpoint", "path", "verify_tls"),
    "sftp": ("host", "port", "user", "path", "host_fingerprint"),
}
REQUIRED_FIELDS = {"posix": (), "s3": ("bucket", "endpoint", "region"), "azure": ("account", "container"), "gcs": ("bucket",), "sftp": ("host", "user", "path")}
VERIFIED = {"posix": True}
UNVERIFIED_REASON = ("Lakehouse Studio generates this configuration and runs pgBackRest against it, but it has only been tested against a repository on local disk. "
                     "Run Check after enabling archiving: it connects to the repository and reports what pgBackRest says.")

HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
BUCKET = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,62}$")
ACCOUNT = re.compile(r"^[a-z0-9]{3,24}$")
USER = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,63}$")
REGION = re.compile(r"^[a-z0-9-]{2,32}$")
FINGERPRINT = re.compile(r"^[A-Fa-f0-9]{32,128}$")
TIME_OF_DAY = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
LABEL = re.compile(r"^\d{8}-\d{6}F(_\d{8}-\d{6}[DI])?$")

SCHEMA = """
create table if not exists backup_runs (
  id integer primary key autoincrement, instance text not null, type text not null, trigger text not null, status text not null,
  started_at text not null, finished_at text, size_bytes integer, error text, attempts integer not null default 0, label text,
  request_key text, actor text not null, attempt_log text not null default '[]');
create index if not exists backup_runs_instance on backup_runs (instance, id desc);
create unique index if not exists backup_runs_key on backup_runs (instance, request_key) where request_key is not null;
create table if not exists backup_ops (
  id integer primary key autoincrement, instance text not null, kind text not null, status text not null, started_at text not null,
  finished_at text, output text not null default '', actor text not null);
create index if not exists backup_ops_instance on backup_ops (instance, id desc);
"""

_lock = threading.Lock()
_start_lock = threading.Lock()  # a run is looked up by its request key, the operation lock taken and the row inserted as one step
_cancel = threading.Event()
_scheduler: threading.Thread | None = None
_recovery_env: dict[str, dict[str, str]] = {}  # clone id -> the source repository's secrets while the clone replays WAL from it
_applied_env: dict[str, str] = {}  # instance id -> fingerprint of the secrets the running postmaster was started with
_stats_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}


class BackrestError(LakebaseError):
    """pgBackRest ran and failed. The message is its own error text with secrets removed."""

    def __init__(self, message: str, code: str = "backrest_failed"):
        super().__init__(message, status=409, code=code)


def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(moment: datetime | None) -> str | None:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds") if moment else None


def parse_iso(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def db() -> Any:
    return store.connect(SCHEMA)


# ------------------------------------------------------------------------------------------------------------------------------- settings

def default_settings() -> dict[str, Any]:
    return {"repo": {"type": "posix"}, "encrypted": False, "retention": dict(DEFAULT_RETENTION), "archive_timeout_seconds": DEFAULT_ARCHIVE_TIMEOUT_SECONDS,
            "schedule": {"enabled": False, "time_utc": "02:00", "full_weekday": 6, "diff_daily": True, "incr_every_hours": 0}}


def settings(inst: instances.Instance) -> dict[str, Any]:
    """The stored settings merged over the defaults. No secrets."""
    base = default_settings()
    saved = store.kv_get(inst.id, SETTINGS_KEY, {})
    for key, value in saved.items():
        base[key] = {**base[key], **value} if isinstance(base.get(key), dict) else value
    return base


def stanza(inst: instances.Instance) -> str:
    return f"lakebase-{inst.id}"


def paths(inst: instances.Instance) -> dict[str, Path]:
    root = instances.work_dir(inst, "backrest")
    return {"root": root, "conf": root / "pgbackrest.conf", "log": root / "log", "lock": root / "lock", "spool": root / "spool", "keys": root / "keys",
            "default_repo": root / "repo", "run_lock": root / "run.lock"}


def repo_location(inst: instances.Instance, repo: dict[str, Any]) -> str:
    """Where the repository is, for people: a path, or `s3://bucket/path`."""
    kind = repo["type"]
    if kind == "posix":
        return repo.get("path") or str(paths(inst)["default_repo"])
    if kind == "sftp":
        return f"sftp://{repo.get('user')}@{repo.get('host')}:{repo.get('port') or 22}{repo.get('path')}"
    return f"{kind}://{repo.get('bucket') or repo.get('container')}{repo.get('path') or '/'}"


def identity(inst: instances.Instance, repo: dict[str, Any]) -> str:
    """What names a repository (not its credentials): the stanza can only be created once per identity."""
    keep = {k: v for k, v in sorted(repo.items()) if k != "verify_tls"}
    keep["location"] = repo_location(inst, repo)
    return hashlib.sha256(json.dumps(keep, sort_keys=True).encode()).hexdigest()[:16]


def repo_view(inst: instances.Instance, repo: dict[str, Any]) -> dict[str, Any]:
    """The repository settings as the API shows them: where it is and whether Lakehouse Studio has tested this repository type."""
    verified = VERIFIED.get(repo["type"], False)
    return {**repo, "location": repo_location(inst, repo), "verified": verified, "verification": None if verified else UNVERIFIED_REASON}


def _require_text(value: Any, field: str, pattern: re.Pattern[str], what: str) -> str:
    if not isinstance(value, str) or not pattern.match(value.strip()):
        raise LakebaseError(f"{what} is not valid.", code="invalid_repo")
    return value.strip()


def _repo_path(value: Any) -> str:
    """An absolute path without `..`, or "" when none was given (a local repository then uses its default, the others `/lakebase`)."""
    text = (value or "").strip() if isinstance(value, str) else ""
    if not text:
        return ""
    if not text.startswith("/") or "\n" in text or "\x00" in text or ".." in Path(text).parts or len(text) > 1024:
        raise LakebaseError("The repository path must be an absolute path without '..'.", code="invalid_repo")
    return text.rstrip("/") or "/"


def normalize_repo(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate the repository fields of its type and drop the rest."""
    kind = raw.get("type")
    if kind not in REPO_TYPES:
        raise LakebaseError(f"The repository type must be one of {', '.join(REPO_TYPES)}.", code="invalid_repo")
    out: dict[str, Any] = {"type": kind}
    for field in REPO_FIELDS[kind]:
        value = raw.get(field)
        if field == "path":
            out["path"] = _repo_path(value)
        elif value in (None, ""):
            if field in REQUIRED_FIELDS[kind]:
                raise LakebaseError(f"Fill in {field.replace('_', ' ')} for a {kind} repository.", code="invalid_repo")
        elif field in ("bucket", "container"):
            out[field] = _require_text(value, field, BUCKET, field)
        elif field == "account":
            out[field] = _require_text(value, field, ACCOUNT, "The storage account name")
        elif field in ("endpoint", "host"):
            out[field] = _require_text(value, field, HOST, field)
        elif field == "region":
            out[field] = _require_text(value, field, REGION, "The region")
        elif field == "user":
            out[field] = _require_text(value, field, USER, "The user")
        elif field == "host_fingerprint":
            out[field] = _require_text(value, field, FINGERPRINT, "The host key fingerprint")
        elif field == "uri_style":
            if value not in ("host", "path"):
                raise LakebaseError("The URI style must be host or path.", code="invalid_repo")
            out[field] = value
        elif field == "verify_tls":
            if not isinstance(value, bool):
                raise LakebaseError("verify_tls must be true or false.", code="invalid_repo")
            out[field] = value
        elif field == "port":
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
                raise LakebaseError("The port must be a number between 1 and 65535.", code="invalid_repo")
            out[field] = value
    if kind in ("s3", "azure", "gcs", "sftp") and not out.get("path"):
        out["path"] = "/lakebase"
    return out


def validate_retention(raw: dict[str, Any]) -> dict[str, int]:
    out = {}
    for key, (lo, hi) in RETENTION_LIMITS.items():
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
            raise LakebaseError(f"Keep between {lo} and {hi} for {key}.", code="invalid_retention")
        out[key] = value
    return out


def validate_schedule(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw.get("time_utc"), str) or not TIME_OF_DAY.match(raw["time_utc"]):
        raise LakebaseError("The time of day must be HH:MM in UTC.", code="invalid_schedule")
    weekday, hours = raw.get("full_weekday"), raw.get("incr_every_hours")
    if isinstance(weekday, bool) or not isinstance(weekday, int) or not 0 <= weekday <= 6:
        raise LakebaseError("The full backup weekday must be 0 (Monday) to 6 (Sunday).", code="invalid_schedule")
    if isinstance(hours, bool) or not isinstance(hours, int) or not 0 <= hours <= 24:
        raise LakebaseError("Incremental backups every N hours: N is 0 (off) to 24.", code="invalid_schedule")
    return {"enabled": bool(raw.get("enabled")), "time_utc": raw["time_utc"], "full_weekday": weekday, "diff_daily": bool(raw.get("diff_daily")), "incr_every_hours": hours}


def validate_secret(name: str, value: str) -> str:
    if name == "cipher":
        if not MIN_PASSPHRASE <= len(value) <= MAX_PASSPHRASE:
            raise LakebaseError(f"The passphrase needs {MIN_PASSPHRASE} to {MAX_PASSPHRASE} characters.", code="invalid_secret")
    elif not value or len(value) > SECRET_MAX or "\x00" in value:
        raise LakebaseError(f"The value for {name.replace('_', ' ')} is empty or too long.", code="invalid_secret")
    if name in SECRET_ENV and "\n" in value:
        raise LakebaseError(f"The value for {name.replace('_', ' ')} cannot contain a line break.", code="invalid_secret")
    return value


def secret_status(inst: instances.Instance, st: dict[str, Any]) -> dict[str, bool]:
    """Which secrets of the chosen repository are stored (never their values)."""
    names = REPO_SECRETS[st["repo"]["type"]] + (("cipher",) if st["encrypted"] else ())
    return {n: store.secret_get(inst.id, f"backrest.{n}") is not None for n in names}


def secrets_missing(inst: instances.Instance, st: dict[str, Any]) -> list[str]:
    have = secret_status(inst, st)
    need = REQUIRED_SECRETS[st["repo"]["type"]] + (("cipher",) if st["encrypted"] else ())
    return [n for n in need if not have.get(n)]


# ------------------------------------------------------------------------------------------------------------------------------- files

def _atomic_write(path: Path, text: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def render_conf(inst: instances.Instance, st: dict[str, Any]) -> str:
    """The text of pgbackrest.conf. Everything in it is public: paths, bucket names, counts and the port. Secrets come from the environment."""
    p, repo, ret = paths(inst), st["repo"], st["retention"]
    cfg = lbsql.admin_config(inst)
    lines = ["[global]", f"log-path={p['log']}", f"lock-path={p['lock']}", f"spool-path={p['spool']}", "log-level-console=warn", "log-level-file=info",
             "start-fast=y", f"archive-timeout={PGBACKREST_ARCHIVE_TIMEOUT_SECONDS}", "repo1-retention-full-type=count", f"repo1-retention-full={ret['full']}",
             f"repo1-retention-diff={ret['diff']}", f"repo1-retention-archive={ret['archive']}", "repo1-retention-archive-type=full", f"repo1-type={repo['type']}"]
    kind = repo["type"]
    if kind == "posix":
        lines.append(f"repo1-path={repo.get('path') or p['default_repo']}")
    else:
        lines.append(f"repo1-path={repo['path']}")
    if kind == "s3":
        lines += [f"repo1-s3-bucket={repo['bucket']}", f"repo1-s3-endpoint={repo['endpoint']}", f"repo1-s3-region={repo['region']}",
                  f"repo1-s3-uri-style={repo.get('uri_style', 'host')}"]
    elif kind == "azure":
        lines += [f"repo1-azure-account={repo['account']}", f"repo1-azure-container={repo['container']}", f"repo1-azure-uri-style={repo.get('uri_style', 'host')}"]
        if repo.get("endpoint"):
            lines.append(f"repo1-azure-endpoint={repo['endpoint']}")
    elif kind == "gcs":
        lines += [f"repo1-gcs-bucket={repo['bucket']}", "repo1-gcs-key-type=service", f"repo1-gcs-key={p['keys'] / SECRET_FILES['gcs_key'][0]}"]
        if repo.get("endpoint"):
            lines.append(f"repo1-gcs-endpoint={repo['endpoint']}")
    elif kind == "sftp":
        lines += [f"repo1-sftp-host={repo['host']}", f"repo1-sftp-host-port={repo.get('port', 22)}", f"repo1-sftp-host-user={repo['user']}",
                  f"repo1-sftp-private-key-file={p['keys'] / SECRET_FILES['sftp_private_key'][0]}"]
        if repo.get("host_fingerprint"):
            lines += ["repo1-sftp-host-key-check-type=fingerprint", f"repo1-sftp-host-fingerprint={repo['host_fingerprint']}"]
        else:
            lines.append("repo1-sftp-host-key-check-type=strict")
    if kind in ("s3", "azure", "gcs") and repo.get("verify_tls") is False:
        lines.append("repo1-storage-verify-tls=n")
    if st["encrypted"]:
        lines.append("repo1-cipher-type=aes-256-cbc")
    lines += ["", f"[{stanza(inst)}]", f"pg1-path={os.path.realpath(inst.cluster_dir)}", f"pg1-port={cfg['port']}", f"pg1-user={cfg['user']}", ""]
    return "\n".join(lines)


def write_conf(inst: instances.Instance, st: dict[str, Any]) -> bool:
    """Create the directories and (re)write pgbackrest.conf and the key files. Returns True when the configuration file changed."""
    p = paths(inst)
    for key in ("log", "lock", "spool", "keys"):
        p[key].mkdir(parents=True, exist_ok=True)
    repo = st["repo"]
    if repo["type"] == "posix":
        Path(repo.get("path") or p["default_repo"]).mkdir(parents=True, exist_ok=True)
    text = render_conf(inst, st)
    changed = not p["conf"].exists() or p["conf"].read_text() != text
    if changed:
        _atomic_write(p["conf"], text)
    materialise_keys(inst, st)
    return changed


def materialise_keys(inst: instances.Instance, st: dict[str, Any]) -> None:
    """Write the key files of the chosen repository type from the vault (0600). Files of other types are removed."""
    keys = paths(inst)["keys"]
    keys.mkdir(parents=True, exist_ok=True)
    wanted = {name for name in SECRET_FILES if name in REPO_SECRETS[st["repo"]["type"]]}
    for name, (filename, _opt) in SECRET_FILES.items():
        target = keys / filename
        value = store.secret_get(inst.id, f"backrest.{name}") if name in wanted else None
        if value is None:
            target.unlink(missing_ok=True)
        elif not target.exists() or target.read_text() != value:
            _atomic_write(target, value if value.endswith("\n") else value + "\n")


def secret_env(inst: instances.Instance) -> dict[str, str]:
    """The `PGBACKREST_REPO1_*` environment for the repository of `inst`, from the vault."""
    st = settings(inst)
    env = {}
    allowed = REPO_SECRETS[st["repo"]["type"]] + (("cipher",) if st["encrypted"] else ())
    for name, var in SECRET_ENV.items():
        if name in allowed:
            value = store.secret_get(inst.id, f"backrest.{name}")
            if value:
                env[var] = value
    return env


def _clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith(("PGBACKREST_", "PGHOST", "PGUSER", "PGPASSWORD", "PGPORT", "PGDATABASE", "PGSERVICE", "PGPASSFILE"))}


def call_env(inst: instances.Instance, *, database: bool = True) -> dict[str, str]:
    """The environment of one pgBackRest call: the repository secrets and, when it connects to the database, libpq's host, user and password."""
    env = {**_clean_env(), **secret_env(inst)}
    if database:
        cfg = lbsql.admin_config(inst)
        env.update({"PGHOST": "127.0.0.1", "PGUSER": cfg["user"], "PGPASSWORD": cfg["password"], "PGCONNECT_TIMEOUT": "10"})
    return env


def _provider(instance_id: str) -> dict[str, str]:
    """The postmaster's environment: secrets for the archive command, plus the source repository's secrets while a clone replays WAL from it."""
    env = dict(_recovery_env.get(instance_id, {}))
    try:
        inst = instances.get(instance_id)
        if inst.kind == "remote" or store.kv_get(inst.id, STANZA_KEY) is None:
            return env
        materialise_keys(inst, settings(inst))
        own = secret_env(inst)
    except (LakebaseError, store.SecretUnreadable):
        log.exception("Managed PostgreSQL backups: could not read the repository secrets of %s", instance_id)
        return env
    _applied_env[instance_id] = _fingerprint(own)
    return {**own, **env}


def _fingerprint(env: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(env, sort_keys=True).encode()).hexdigest()


confd.register_env_provider(_provider)


def recovery_env(source: instances.Instance, clone_id: str) -> None:
    """Let the postmaster of `clone_id` use the secrets of `source`'s repository (its restore command reads WAL from there). Cleared with `end_recovery_env`."""
    _recovery_env[clone_id] = secret_env(source)


def end_recovery_env(clone_id: str) -> None:
    _recovery_env.pop(clone_id, None)


def restart_required_for_secrets(inst: instances.Instance) -> bool:
    """True when the running server was started with other repository secrets than the vault holds now."""
    applied = _applied_env.get(inst.id)
    return applied is not None and applied != _fingerprint(secret_env(inst))


# ------------------------------------------------------------------------------------------------------------------------------- running pgBackRest

def binary() -> str:
    found = tools.find(TOOL)
    if not found:
        raise Unavailable(tools.missing_message(TOOL), code="tool_missing")
    return found


def scrub(text: str, inst: instances.Instance | None = None, extra: dict[str, str] | None = None) -> str:
    """Remove the values of every secret that could have been echoed by pgBackRest from `text`."""
    secrets_list = list((extra or {}).values())
    if inst is not None:
        try:
            secrets_list += list(secret_env(inst).values())
        except store.SecretUnreadable:
            pass
    for value in secrets_list:
        if value and len(value) >= 4:
            text = text.replace(value, "***")
    return text


def _error_text(output: str) -> str:
    """The part of pgBackRest's output that explains a failure: from the first ERROR line, without the timestamps."""
    lines = output.splitlines()
    start = next((i for i, line in enumerate(lines) if " ERROR: " in line), 0)
    cleaned = [re.sub(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+ P\d+\s+(ERROR|WARN|INFO): ", "", line).strip() for line in lines[start:] if line.strip()]
    return " ".join(cleaned)[:ERROR_LIMIT] or "pgBackRest failed without a message."


def run(inst: instances.Instance, args: list[str], *, timeout: int, database: bool = True, env: dict[str, str] | None = None,
        conf: Path | None = None, stanza_name: str | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run `pgbackrest --config=... --stanza=... <args>` for `inst`. Raises BackrestError (message from pgBackRest, secrets removed) unless `check` is False."""
    command = [binary(), f"--config={conf or paths(inst)['conf']}", f"--stanza={stanza_name or stanza(inst)}", *args]
    try:
        out = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=timeout, env=env or call_env(inst, database=database))
    except subprocess.TimeoutExpired as e:
        raise BackrestError(f"pgBackRest took longer than {timeout // 60} minutes and was stopped.", code="backrest_timeout") from e
    except OSError as e:
        raise Unavailable(f"pgBackRest could not be started: {e}", code="tool_missing") from e
    if check and out.returncode != 0:
        raise BackrestError(scrub(_error_text((out.stdout or "") + "\n" + (out.stderr or "")), inst))
    return out


def output_of(out: subprocess.CompletedProcess[str], inst: instances.Instance) -> str:
    return scrub(((out.stdout or "") + (out.stderr or "")).strip(), inst)[-OUTPUT_LIMIT:]


# ------------------------------------------------------------------------------------------------------------------------------- operation lock

@contextmanager
def operation(inst: instances.Instance, what: str) -> Iterator[None]:
    """Hold the instance's operation lock (non-blocking). Raises Conflict(409) while another backup, restore, verify or expire holds it."""
    fd = acquire(inst, what)
    try:
        yield
    finally:
        release(fd)


def acquire(inst: instances.Instance, what: str) -> int:
    path = paths(inst)["run_lock"]
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise Conflict(f"Another backup operation is running on {inst.label}. Wait for it to finish before starting {what}.", code="backup_running") from None
    return fd


def release(fd: int) -> None:
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def operation_running(inst: instances.Instance) -> bool:
    fd = os.open(paths(inst)["run_lock"], os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        os.close(fd)
    return False


# ------------------------------------------------------------------------------------------------------------------------------- guards

def guard(inst: instances.Instance, *, tool: bool = True) -> None:
    """A managed local instance, and pgBackRest installed."""
    instances.require_managed(inst, "Backups and recovery")
    if tool:
        binary()


def stanza_ready(inst: instances.Instance) -> bool:
    """True when the stanza exists in the repository the settings point at."""
    created = store.kv_get(inst.id, STANZA_KEY)
    return bool(created) and created["identity"] == identity(inst, settings(inst)["repo"])


def require_ready(inst: instances.Instance) -> None:
    guard(inst)
    if not stanza_ready(inst):
        raise Conflict("Backups are not set up yet. Enable WAL archiving first (Backups tab, Set up).", code="archiving_not_enabled")
    lbsql.require_running(inst)


def server_setting(inst: instances.Instance, name: str) -> str | None:
    with lbsql.connect(inst, "postgres") as conn:
        row = conn.execute("select setting from pg_settings where name = %s", (name,)).fetchone()
    return row["setting"] if row else None


def archive_section(inst: instances.Instance, st: dict[str, Any]) -> dict[str, Any]:
    cmd = " ".join(shlex.quote(a) for a in (binary(), f"--config={paths(inst)['conf']}", f"--stanza={stanza(inst)}", "archive-push")) + " %p"
    return {"archive_mode": True, "archive_command": cmd, "archive_timeout": st["archive_timeout_seconds"]}


def sync_server_settings(inst: instances.Instance) -> bool:
    """Write the `backrest` block of lakebase.conf from the settings (when the stanza exists) and the `wal` block that holds `wal_level` (see `walconf.py`). True when a file changed."""
    if store.kv_get(inst.id, STANZA_KEY) is None:
        return False
    changed = confd.write_section(inst.cluster_dir, SECTION, archive_section(inst, settings(inst)))
    return walconf.sync(inst, archiving=True) or changed


# ------------------------------------------------------------------------------------------------------------------------------- settings changes

@dataclass
class SettingsPatch:
    repo: dict[str, Any] | None = None
    encrypted: bool | None = None
    retention: dict[str, Any] | None = None
    schedule: dict[str, Any] | None = None
    archive_timeout_seconds: int | None = None
    secrets: dict[str, str] | None = None


def save_settings(inst: instances.Instance, patch: SettingsPatch, actor: str) -> dict[str, Any]:
    """Validate and store new settings, regenerate pgbackrest.conf and the server block. Repeating the same request changes nothing (`changed: false`).

    When the archive is already enabled and the repository location changed, the stanza is created in the new repository first; if that fails every
    change (settings, secrets, files) is put back and the error is returned."""
    guard(inst, tool=False)
    before = settings(inst)
    after = json.loads(json.dumps(before))
    if patch.repo is not None:
        after["repo"] = normalize_repo(patch.repo)
    if patch.encrypted is not None:
        after["encrypted"] = patch.encrypted
    if patch.retention is not None:
        after["retention"] = validate_retention(patch.retention)
    if patch.schedule is not None:
        after["schedule"] = validate_schedule(patch.schedule)
    if patch.archive_timeout_seconds is not None:
        if not MIN_ARCHIVE_TIMEOUT_SECONDS <= patch.archive_timeout_seconds <= MAX_ARCHIVE_TIMEOUT_SECONDS:
            raise LakebaseError(f"The archive timeout is {MIN_ARCHIVE_TIMEOUT_SECONDS} to {MAX_ARCHIVE_TIMEOUT_SECONDS} seconds.", code="invalid_timeout")
        after["archive_timeout_seconds"] = patch.archive_timeout_seconds
    allowed = REPO_SECRETS[after["repo"]["type"]] + (("cipher",) if after["encrypted"] else ())
    new_secrets = {}
    for name, value in (patch.secrets or {}).items():
        if value == "":
            continue
        if name not in allowed:
            raise LakebaseError(f"{name.replace('_', ' ').capitalize()} does not apply to the chosen repository.", code="invalid_secret")
        validated = validate_secret(name, value)
        if store.secret_get(inst.id, f"backrest.{name}") != validated:
            new_secrets[name] = validated
    created = store.kv_get(inst.id, STANZA_KEY)
    new_identity = identity(inst, after["repo"])
    if created and created["identity"] == new_identity and created["encrypted"] != after["encrypted"]:
        raise LakebaseError("Encryption cannot be switched on or off for a repository that already has backups. Choose a new repository path to start a "
                            "fresh one.", status=409, code="encryption_locked")
    previous = {n: store.secret_get(inst.id, f"backrest.{n}") for n in set(new_secrets) | set(SECRET_ENV) | set(SECRET_FILES)}
    for name, value in new_secrets.items():
        store.secret_set(inst.id, f"backrest.{name}", value)
    missing = secrets_missing(inst, after)
    if missing and created:
        _restore_secrets(inst, previous)
        raise LakebaseError("Fill in " + ", ".join(m.replace("_", " ") for m in missing) + " for this repository.", code="secret_required")
    try:
        store.kv_set(inst.id, SETTINGS_KEY, after)
        conf_changed = write_conf(inst, after)
        if created:
            _apply_repository(inst, after, new_identity, created)
    except LakebaseError:
        store.kv_set(inst.id, SETTINGS_KEY, before)
        _restore_secrets(inst, previous)
        write_conf(inst, before)
        raise
    if before["schedule"] != after["schedule"]:
        reset_schedule_state(inst, after["schedule"], now())
    return {"changed": bool(new_secrets) or after != before or conf_changed,
            "restart_required": bool(new_secrets) and bool(created) and restart_required_for_secrets(inst)}


def _restore_secrets(inst: instances.Instance, previous: dict[str, str | None]) -> None:
    for name, value in previous.items():
        if value is None:
            store.secret_delete(inst.id, f"backrest.{name}")
        else:
            store.secret_set(inst.id, f"backrest.{name}", value)


def _apply_repository(inst: instances.Instance, st: dict[str, Any], new_identity: str, created: dict[str, Any]) -> None:
    """Archiving is on: bring the server and the repository in line with the new settings."""
    if created["identity"] != new_identity:
        run(inst, ["stanza-create"], timeout=STANZA_TIMEOUT)
        store.kv_set(inst.id, STANZA_KEY, {"identity": new_identity, "encrypted": st["encrypted"], "at": store.now()})
        store.kv_delete(inst.id, COMMIT_KEY)
    if sync_server_settings(inst) and inst.engine.health()["status"] == "ready":
        inst.engine.reload()


# ------------------------------------------------------------------------------------------------------------------------------- archiving

def enable_archiving(inst: instances.Instance, *, restart: bool) -> dict[str, Any]:
    """Turn WAL archiving on: write the server settings, restart when `archive_mode` was off (only with `restart=True`), create the stanza and check it.
    Safe to repeat: every step is idempotent and a second call answers `changed: false`."""
    guard(inst)
    lbsql.require_running(inst)
    st = settings(inst)
    missing = secrets_missing(inst, st)
    if missing:
        raise LakebaseError("Fill in " + ", ".join(m.replace("_", " ") for m in missing) + " before enabling archiving.", code="secret_required")
    mode = server_setting(inst, "archive_mode")
    needs_restart = mode != "on" or server_setting(inst, "wal_level") == "minimal"
    if needs_restart and not restart:
        raise Conflict("Turning on WAL archiving restarts this instance: connections are dropped and it is unavailable for a few seconds. "
                       "Repeat the request with restart set to confirm.", code="restart_required")
    write_conf(inst, st)
    changed = False
    with operation(inst, "enabling archiving"):
        if not stanza_ready(inst):
            run(inst, ["stanza-create"], timeout=STANZA_TIMEOUT)
        previous = store.kv_get(inst.id, STANZA_KEY)
        new = {"identity": identity(inst, st["repo"]), "encrypted": st["encrypted"], "at": previous["at"] if previous else store.now()}
        if previous != new:
            store.kv_set(inst.id, STANZA_KEY, new)
            changed = True
        if confd.write_section(inst.cluster_dir, SECTION, archive_section(inst, st)):
            changed = True
        if walconf.sync(inst, archiving=True):
            changed = True
        if needs_restart:
            inst.engine.restart()
            changed = True
        elif changed:
            inst.engine.reload()
        run(inst, ["check"], timeout=CHECK_TIMEOUT)
    return {"changed": changed, "restarted": needs_restart}



# ------------------------------------------------------------------------------------------------------------------------------- info

def _epoch(value: Any) -> str | None:
    return iso(datetime.fromtimestamp(value, timezone.utc)) if isinstance(value, (int, float)) else None


def info(inst: instances.Instance) -> dict[str, Any]:
    """`pgbackrest info` as {backups: [...], wal: {min, max}, status, cipher}. A repository without a stanza answers an empty list and its status."""
    out = run(inst, ["info", "--output=json"], timeout=INFO_TIMEOUT, database=False, check=False)
    try:
        stanzas = json.loads(out.stdout or "[]")
    except ValueError as e:
        raise BackrestError(scrub(_error_text(out.stdout + out.stderr), inst)) from e
    if out.returncode != 0 and not stanzas:
        raise BackrestError(scrub(_error_text(out.stdout + out.stderr), inst))
    entry = next((s for s in stanzas if s.get("name") == stanza(inst)), None)
    if entry is None:
        return {"backups": [], "wal": {"min": None, "max": None}, "status": {"code": 3, "message": "missing stanza data"}, "cipher": "none"}
    backups = []
    for b in entry.get("backup", []):
        ref = b.get("reference") or []
        backups.append({
            "label": b["label"], "type": b["type"], "started_at": _epoch(b["timestamp"]["start"]), "finished_at": _epoch(b["timestamp"]["stop"]),
            "size_bytes": b["info"]["size"], "repo_size_bytes": b["info"]["repository"]["size"], "delta_bytes": b["info"]["delta"],
            "wal_start": b["archive"]["start"], "wal_stop": b["archive"]["stop"], "reference": ref, "prior": b.get("prior"), "error": bool(b.get("error")),
            "lsn_start": b.get("lsn", {}).get("start"), "lsn_stop": b.get("lsn", {}).get("stop")})
    archive = (entry.get("archive") or [{}])[-1]
    return {"backups": backups, "wal": {"min": archive.get("min"), "max": archive.get("max")}, "status": entry.get("status", {}), "cipher": entry.get("cipher", "none")}


def repo_bytes(inst: instances.Instance, listing: dict[str, Any] | None = None) -> int | None:
    """Space the repository uses: measured on disk for a local repository (cached for a few minutes), the sum of the backup sizes for the others."""
    repo = settings(inst)["repo"]
    if repo["type"] != "posix":
        return sum(b["repo_size_bytes"] for b in listing["backups"]) if listing else None
    cached = store.kv_get(inst.id, REPO_SIZE_KEY)
    if cached and time.time() - cached["at"] < REPO_SIZE_TTL_SECONDS:
        return cached["bytes"]
    total = 0
    for root, _dirs, files in os.walk(repo.get("path") or paths(inst)["default_repo"]):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                continue
    store.kv_set(inst.id, REPO_SIZE_KEY, {"at": time.time(), "bytes": total})
    return total


# ------------------------------------------------------------------------------------------------------------------------------- WAL archive health

def _lsn(text: str) -> int:
    hi, lo = text.split("/")
    return (int(hi, 16) << 32) + int(lo, 16)


def _walfile_end(name: str, segment: int) -> int | None:
    """The LSN where the segment named `name` (24 hex digits, optional suffix) ends."""
    m = re.match(r"^[0-9A-F]{8}([0-9A-F]{8})([0-9A-F]{8})", name)
    if not m:
        return None
    return (int(m[1], 16) * (0x100000000 // segment) + int(m[2], 16) + 1) * segment


def archiver(inst: instances.Instance, *, fresh: bool = False) -> dict[str, Any] | None:
    """pg_stat_archiver and the WAL position of a running instance (cached a few seconds); None when it is not running."""
    cached = _stats_cache.get(inst.id)
    if cached and not fresh and time.monotonic() - cached[0] < STATS_TTL_SECONDS:
        return cached[1]
    result = None
    if inst.engine.health()["status"] == "ready":
        try:
            with lbsql.connect(inst, "postgres", timeout_ms=5000) as conn:
                row = conn.execute(
                    "select a.archived_count, a.last_archived_wal, a.last_archived_time, a.failed_count, a.last_failed_wal, a.last_failed_time, "
                    "(case when pg_is_in_recovery() then pg_last_wal_replay_lsn() else pg_current_wal_lsn() end)::text as lsn, "
                    "(select setting::bigint from pg_settings where name = 'wal_segment_size') as segment, "
                    "(select setting from pg_settings where name = 'archive_mode') as archive_mode "
                    "from pg_stat_archiver a").fetchone()
        except LakebaseError:
            row = None
        if row:
            archived_at, failed_at = row["last_archived_time"], row["last_failed_time"]
            end = _walfile_end(row["last_archived_wal"], row["segment"]) if row["last_archived_wal"] else None
            lag = max(0, _lsn(row["lsn"]) - end) if end is not None and row["lsn"] else None
            result = {"archived_count": row["archived_count"], "failed_count": row["failed_count"], "last_archived_wal": row["last_archived_wal"],
                      "last_archived_at": iso(archived_at), "last_failed_at": iso(failed_at), "last_failed_wal": row["last_failed_wal"],
                      "wal_lag_bytes": lag, "wal_lag_seconds": round((now() - archived_at).total_seconds()) if archived_at else None,
                      "failing": bool(failed_at) and (archived_at is None or failed_at > archived_at), "archive_mode": row["archive_mode"]}
    _stats_cache[inst.id] = (time.monotonic(), result)
    return result


def observe_archive(inst: instances.Instance, *, fresh: bool = False) -> dict[str, Any] | None:
    """Archiver figures plus `failing_for_seconds` (how long a failure has been seen, tracked in the store) and `alert` (failing for longer than the grace)."""
    stats = archiver(inst, fresh=fresh)
    if stats is None:
        return None
    watch = store.kv_get(inst.id, WATCH_KEY)
    if stats["failing"]:
        if not watch:
            watch = {"since": store.now()}
            store.kv_set(inst.id, WATCH_KEY, watch)
        stats["failing_for_seconds"] = round((now() - parse_iso(watch["since"])).total_seconds())
    else:
        if watch:
            store.kv_delete(inst.id, WATCH_KEY)
        stats["failing_for_seconds"] = 0
    stats["alert"] = stats["failing"] and stats["failing_for_seconds"] >= ARCHIVE_FAIL_GRACE_SECONDS
    return stats


WAL_NAME = re.compile(r"^[0-9A-F]{24}")
# `desc: COMMIT 2026-10-17 12:00:00.123456 UTC`, `desc: ABORT ...`, `desc: COMMIT PREPARED 746: ...`: the records PostgreSQL compares a time target with
_END_OF_TRANSACTION = re.compile(r"desc: (?:COMMIT|ABORT)(?: PREPARED \d+:)? (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{6}) (?:UTC|GMT)")
_commit_lock = threading.Lock()


def _segment_before(name: str, segment_bytes: int) -> str | None:
    """The name of the WAL segment that comes before `name` on the same timeline, or None for the first one."""
    timeline, log, seg = int(name[:8], 16), int(name[8:16], 16), int(name[16:24], 16)
    if seg > 0:
        seg -= 1
    elif log > 0:
        log, seg = log - 1, 0x100000000 // segment_bytes - 1
    else:
        return None
    return f"{timeline:08X}{log:08X}{seg:08X}"


def _newest_end_of_transaction(waldump: str, segment: Path) -> datetime | None:
    """The newest commit or abort time recorded in one WAL segment file (`pg_waldump`, transaction records only), or None when it holds none. The program
    exits non-zero at the end of a partly filled segment after printing every record, so its output is read whatever the exit code."""
    try:
        out = subprocess.run([waldump, "-r", "Transaction", str(segment)], capture_output=True, text=True, errors="replace", timeout=WALDUMP_TIMEOUT,
                             env={**_clean_env(), "TZ": "UTC"})  # it prints times in the zone of the process: UTC is the one that needs no abbreviation table
    except subprocess.TimeoutExpired as e:
        raise BackrestError(f"pg_waldump took longer than {WALDUMP_TIMEOUT} seconds reading the archived WAL and was stopped.", code="waldump_timeout") from e
    except OSError as e:
        raise Unavailable(f"pg_waldump could not be started: {e}", code="tool_missing") from e
    stamps = _END_OF_TRANSACTION.findall(out.stdout or "")
    return max((datetime.strptime(s, "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=timezone.utc) for s in stamps), default=None)


def _scan_archive_for_commit(inst: instances.Instance, newest: str, oldest: str | None) -> datetime | None:
    """Walk the archived segments from `newest` backwards (at most WAL_SCAN_LIMIT, never past `oldest`) and return the time of the latest commit or abort
    in them. Each segment is fetched with `pgbackrest archive-get`, so a compressed or encrypted repository needs nothing special."""
    waldump = inst.engine.binary("pg_waldump")
    if not waldump:
        raise Unavailable("pg_waldump was not found, so the newest time a restore can reach cannot be worked out. It comes with the PostgreSQL server package "
                          "(for example brew install postgresql@17).", code="tool_missing")
    name: str | None = newest
    with tempfile.TemporaryDirectory(prefix="lh-wal-") as tmp:
        for _ in range(WAL_SCAN_LIMIT):
            if name is None:
                return None
            target = Path(tmp) / name
            out = run(inst, ["archive-get", name, str(target)], timeout=WAL_GET_TIMEOUT, database=False, check=False)
            if out.returncode == 1 or not target.exists():  # exit 1 is "not in the archive": before the first segment, or a gap
                return None
            if out.returncode != 0:
                raise BackrestError(scrub(_error_text((out.stdout or "") + "\n" + (out.stderr or "")), inst))
            found = _newest_end_of_transaction(waldump, target)
            if found:
                return found
            if oldest is not None and name <= oldest[:24]:
                return None
            name = _segment_before(name, target.stat().st_size)
            target.unlink()
    return None


def last_commit_in_archive(inst: instances.Instance, listing: dict[str, Any]) -> datetime | None:
    """When the newest commit (or abort) that reached the archive happened. Read from the WAL once per newest segment and remembered; None when the archive
    holds no transaction yet. A time target must lie before this moment: PostgreSQL stops recovery at the first commit after the target, and WAL that ends first
    cannot be recovered to it."""
    newest = (listing["wal"]["max"] or "")[:24]
    if not WAL_NAME.match(newest):
        return None
    with _commit_lock:
        saved = store.kv_get(inst.id, COMMIT_KEY)
        if saved and saved["wal"] == newest:
            return parse_iso(saved["commit_at"])
        found = _scan_archive_for_commit(inst, newest, listing["wal"]["min"])
        store.kv_set(inst.id, COMMIT_KEY, {"wal": newest, "commit_at": found.isoformat(timespec="microseconds") if found else None})
        return found


def restore_window(inst: instances.Instance, listing: dict[str, Any] | None = None) -> dict[str, Any]:
    """The range a point-in-time restore can target: from the end of the oldest good backup to just before the last change in the archived WAL (`latest`, with
    `latest_note` saying why there is none). A time after that has no later commit for recovery to stop at; 'the latest archived data' covers it."""
    listing = listing or info(inst)
    good = [b for b in listing["backups"] if not b["error"] and b["finished_at"]]
    earliest = min((b["finished_at"] for b in good), default=None)
    latest: str | None = None
    note: str | None = None
    if good:
        try:
            commit = last_commit_in_archive(inst, listing)
        except LakebaseError as e:
            commit, note = None, e.message
        else:
            if commit is None:
                note = "No WAL holding a change has reached the archive yet."
        if commit is not None:
            latest = (commit.replace(microsecond=commit.microsecond // 1000 * 1000) - timedelta(milliseconds=1)).isoformat(timespec="milliseconds")
    return {"earliest": earliest, "latest": latest, "latest_note": note, "backups": [b["label"] for b in good]}


# ------------------------------------------------------------------------------------------------------------------------------- history

def _row(row: Any) -> dict[str, Any]:
    out = dict(row)
    out["attempt_log"] = json.loads(out["attempt_log"])
    out.pop("request_key", None)
    started, finished = parse_iso(out["started_at"]), parse_iso(out["finished_at"])
    out["duration_seconds"] = round((finished - started).total_seconds()) if started and finished else None
    return out


def history(inst: instances.Instance, *, limit: int, offset: int, status: str | None = None, after: tuple[str, list[Any]] | None = None) -> dict[str, Any]:
    """`after` is a keyset resume clause from `pagination.sql_after(["id"], pager)` (empty on a first page): it narrows the page query only, `total` still counts every
    row the status matches."""
    limit = max(1, min(limit, HISTORY_MAX_PAGE))
    where, params = "instance = ?", [inst.id]
    if status:
        where += " and status = ?"
        params.append(status)
    page_where, page_params = (f"{where} and {after[0]}", [*params, *after[1]]) if after and after[0] else (where, params)
    with closing(db()) as c:
        total = c.execute(f"select count(*) from backup_runs where {where}", params).fetchone()[0]  # noqa: S608 - `where` is built from constants above
        rows = c.execute(f"select * from backup_runs where {page_where} order by id desc limit ? offset ?", [*page_params, limit, max(0, offset)]).fetchall()  # noqa: S608
    return {"items": [_row(r) for r in rows], "total": total, "limit": limit, "offset": max(0, offset)}


def get_run(inst: instances.Instance, run_id: int) -> dict[str, Any]:
    with closing(db()) as c:
        row = c.execute("select * from backup_runs where id = ? and instance = ?", (run_id, inst.id)).fetchone()
    if not row:
        raise NotFound("No such backup run.")
    return _row(row)


def running_run(inst: instances.Instance) -> dict[str, Any] | None:
    with closing(db()) as c:
        row = c.execute("select * from backup_runs where instance = ? and status = 'running' order by id desc limit 1", (inst.id,)).fetchone()
    return _row(row) if row else None


def last_runs(inst: instances.Instance) -> dict[str, dict[str, Any] | None]:
    with closing(db()) as c:
        ok = c.execute("select * from backup_runs where instance = ? and status = 'ok' order by id desc limit 1", (inst.id,)).fetchone()
        failed = c.execute("select * from backup_runs where instance = ? and status = 'failed' order by id desc limit 1", (inst.id,)).fetchone()
    return {"ok": _row(ok) if ok else None, "failed": _row(failed) if failed else None}


def _update(run_id: int, **fields: Any) -> None:
    if "attempt_log" in fields:
        fields["attempt_log"] = json.dumps(fields["attempt_log"])
    sets = ", ".join(f"{k} = ?" for k in fields)
    with closing(db()) as c, c:
        c.execute(f"update backup_runs set {sets} where id = ?", [*fields.values(), run_id])  # noqa: S608 - column names come from keyword arguments in this file


def insert_run(inst: instances.Instance, kind: str, trigger: str, actor: str, request_key: str | None) -> dict[str, Any]:
    with closing(db()) as c, c:
        cur = c.execute("insert into backup_runs (instance, type, trigger, status, started_at, actor, request_key) values (?,?,?,?,?,?,?)",
                        (inst.id, kind, trigger, "running", store.now(), actor, request_key))
    return get_run(inst, cur.lastrowid)  # type: ignore[arg-type]


def run_for_key(inst: instances.Instance, request_key: str) -> dict[str, Any] | None:
    with closing(db()) as c:
        row = c.execute("select * from backup_runs where instance = ? and request_key = ?", (inst.id, request_key)).fetchone()
    return _row(row) if row else None


# ------------------------------------------------------------------------------------------------------------------------------- backups

def _owner(actor: str) -> str | None:
    return None if actor == "system" else actor


def start_backup(inst: instances.Instance, kind: str, *, trigger: str, actor: str, request_key: str | None = None) -> tuple[dict[str, Any], bool]:
    """Begin a backup in the background. Returns (run, created). The same `request_key` answers the first run again (created False); a backup or restore
    already running answers 409."""
    if kind not in BACKUP_TYPES:
        raise LakebaseError(f"The backup type must be one of {', '.join(BACKUP_TYPES)}.", code="invalid_type")
    if request_key and (existing := run_for_key(inst, request_key)):
        return existing, False
    require_ready(inst)
    with _start_lock:
        # Checked again under the lock: a request with the same key that got here first holds the operation lock until its backup ends, so the
        # second one must answer that run, not 409 backup_running.
        if request_key and (existing := run_for_key(inst, request_key)):
            return existing, False
        fd = acquire(inst, "a backup")
        try:
            row = insert_run(inst, kind, trigger, actor, request_key)
            threading.Thread(target=_backup_thread, args=(inst, row["id"], kind, fd, actor), name=f"lakebase-backup-{inst.id}", daemon=True).start()
        except BaseException:
            release(fd)
            raise
    return row, True


def _backup_thread(inst: instances.Instance, run_id: int, kind: str, fd: int, actor: str) -> None:
    try:
        execute_backup(inst, run_id, kind, actor)
    except Exception as e:  # noqa: BLE001 - the history row must end up finished whatever happened
        diagnostics.capture("background", e, source="backup.run", group=f"instance:{inst.id}", context={"instance": inst.id, "run_id": run_id, "kind": kind})
        log.exception("Managed PostgreSQL backup of %s crashed", inst.id)
        _update(run_id, status="failed", finished_at=store.now(), error="The backup stopped unexpectedly. See the server log.")
    finally:
        release(fd)


def execute_backup(inst: instances.Instance, run_id: int, kind: str, actor: str) -> dict[str, Any]:
    """Run the backup with retries (the caller holds the operation lock) and finish the history row. Returns the finished run."""
    attempts: list[dict[str, Any]] = []
    number = 0
    delay_ms = 0
    while True:
        number += 1
        record = retry.attempt_record(number, retry.now_ms(), delay_ms)
        _update(run_id, attempts=number, attempt_log=[*attempts, record])
        try:
            run(inst, ["backup", f"--type={kind}"], timeout=BACKUP_TIMEOUT)
        except LakebaseError as e:
            error = e.message
            decision = retry.decide(RETRY, number, error)
            attempts.append(retry.finish_attempt(record, "failed", error, decision))
            if decision.retry and retry.wait(_cancel, decision.delay):
                delay_ms = int(decision.delay * 1000)
                continue
            _update(run_id, status="failed", finished_at=store.now(), error=error, attempt_log=attempts)
            diagnostics.capture("background", "Backup failed after its retries", source="backup.run", group=f"instance:{inst.id}",
                                context={"instance": inst.id, "run_id": run_id, "kind": kind, "attempts": number})
            _notify(inst, actor, failed=True, kind=kind, error=error)
            return get_run(inst, run_id)
        attempts.append(retry.finish_attempt(record, "success"))
        try:
            newest = max(info(inst)["backups"], key=lambda b: b["finished_at"] or "", default=None)
        except LakebaseError:
            newest = None  # the backup itself succeeded; its label is missing from the history row only
        _update(run_id, status="ok", finished_at=store.now(), label=newest["label"] if newest else None, type=newest["type"] if newest else kind,
                size_bytes=newest["repo_size_bytes"] if newest else None, error=None, attempt_log=attempts)
        diagnostics.succeeded("backup.run", f"instance:{inst.id}")
        store.kv_delete(inst.id, REPO_SIZE_KEY)
        _notify(inst, actor, failed=False, kind=kind, label=newest["label"] if newest else None)
        return get_run(inst, run_id)


def _notify(inst: instances.Instance, actor: str, *, failed: bool, kind: str, error: str | None = None, label: str | None = None) -> None:
    if failed:
        notify.emit("lakebase.backup.failed", {"owner": _owner(actor), "kind": "failure", "title": f"Backup of {inst.label} failed",
                                                "body": f"The {kind} backup failed after its retries: {error}", "url": "/compute/postgres/backups", "instance": inst.id})
    else:
        notify.emit("lakebase.backup.finished", {"owner": _owner(actor), "kind": "success", "title": f"Backup of {inst.label} finished",
                                                  "body": f"The {kind} backup {label or ''} finished.".replace("  ", " "), "url": "/compute/postgres/backups", "instance": inst.id})


def recover_interrupted() -> None:
    """At start-up: a run left `running` by a process that died is failed (the operation lock is free, so nothing is really running)."""
    if not workers.is_primary():
        return
    with closing(db()) as c:
        rows = c.execute("select id, instance from backup_runs where status = 'running'").fetchall()
    for row in rows:
        try:
            inst = instances.get(row["instance"])
        except LakebaseError:
            _update(row["id"], status="failed", finished_at=store.now(), error="The instance no longer exists.")
            continue
        if not operation_running(inst):
            _update(row["id"], status="failed", finished_at=store.now(), error="The application stopped while this backup was running.")


# ------------------------------------------------------------------------------------------------------------------------------- check, verify, expire

def record_operation(inst: instances.Instance, kind: str, actor: str, work: Any) -> dict[str, Any]:
    """Run `work()` (returns the output text), store the result row and return it. A failure is stored as a failed row and raised."""
    with closing(db()) as c, c:
        cur = c.execute("insert into backup_ops (instance, kind, status, started_at, actor) values (?,?,?,?,?)", (inst.id, kind, "running", store.now(), actor))
    op_id = cur.lastrowid
    try:
        output = work()
    except LakebaseError as e:
        _finish_operation(op_id, "failed", e.message)
        raise
    _finish_operation(op_id, "ok", output)
    return get_operation(inst, op_id)


def _finish_operation(op_id: int, status: str, output: str) -> None:
    with closing(db()) as c, c:
        c.execute("update backup_ops set status = ?, finished_at = ?, output = ? where id = ?", (status, store.now(), output[-OUTPUT_LIMIT:], op_id))


def get_operation(inst: instances.Instance, op_id: int) -> dict[str, Any]:
    with closing(db()) as c:
        row = c.execute("select * from backup_ops where id = ? and instance = ?", (op_id, inst.id)).fetchone()
    if not row:
        raise NotFound("No such result.")
    return dict(row)


def operations(inst: instances.Instance, *, limit: int, offset: int, after: tuple[str, list[Any]] | None = None) -> dict[str, Any]:
    """`after`: as for `history`, from `pagination.sql_after(["id"], pager)`."""
    limit = max(1, min(limit, HISTORY_MAX_PAGE))
    where, params = ("instance = ? and " + after[0], [inst.id, *after[1]]) if after and after[0] else ("instance = ?", [inst.id])
    with closing(db()) as c:
        total = c.execute("select count(*) from backup_ops where instance = ?", (inst.id,)).fetchone()[0]
        rows = c.execute(f"select * from backup_ops where {where} order by id desc limit ? offset ?", [*params, limit, max(0, offset)]).fetchall()  # noqa: S608 - `where` is built from constants above
    return {"items": [dict(r) for r in rows], "total": total, "limit": limit, "offset": max(0, offset)}


def check(inst: instances.Instance, actor: str) -> dict[str, Any]:
    """`pgbackrest check`: forces a WAL switch and confirms the segment reaches the archive and the repository answers."""
    require_ready(inst)
    return record_operation(inst, "check", actor, lambda: output_of(run(inst, ["check"], timeout=CHECK_TIMEOUT), inst) or "Archiving and the repository are working.")


def verify(inst: instances.Instance, actor: str) -> dict[str, Any]:
    """`pgbackrest verify`: reads the repository and checks backup and WAL files against their checksums."""
    require_ready(inst)

    def work() -> str:
        with operation(inst, "a verify"):
            out = run(inst, ["verify", "--output=text"], timeout=VERIFY_TIMEOUT, database=False, check=False)
            text = output_of(out, inst)
            if out.returncode != 0:
                raise BackrestError(scrub(_error_text((out.stdout or "") + (out.stderr or "")), inst) or text)
            return text or "The repository passed verification."
    return record_operation(inst, "verify", actor, work)


def expire(inst: instances.Instance, actor: str, *, full: int | None = None, diff: int | None = None, confirmed: bool = False) -> dict[str, Any]:
    """`pgbackrest expire`. Without arguments it applies the stored retention policy. A stricter limit than the policy deletes more backups: `confirmed` is required."""
    require_ready(inst)
    args = ["expire"]
    override = {}
    for name, value in (("full", full), ("diff", diff)):
        if value is not None:
            lo, hi = RETENTION_LIMITS[name]
            if not lo <= value <= hi:
                raise LakebaseError(f"Keep between {lo} and {hi} for {name}.", code="invalid_retention")
            override[name] = value
            args.append(f"--repo1-retention-{name}={value}")
    if override and not confirmed:
        raise LakebaseError("This removes more backups than your retention policy keeps. Repeat the request with confirm set.", code="confirmation_required")

    def work() -> str:
        with operation(inst, "an expire"):
            out = run(inst, args, timeout=EXPIRE_TIMEOUT, database=False)
        store.kv_delete(inst.id, REPO_SIZE_KEY)
        return output_of(out, inst) or "Nothing to expire."
    return record_operation(inst, "expire", actor, work)


# ------------------------------------------------------------------------------------------------------------------------------- scheduler

def _slot_clock(sch: dict[str, Any], moment: datetime) -> datetime:
    hour, minute = (int(x) for x in sch["time_utc"].split(":"))
    return moment.replace(hour=hour, minute=minute, second=0, microsecond=0)


def latest_slots(sch: dict[str, Any], moment: datetime) -> dict[str, datetime | None]:
    """The most recent scheduled moment of each backup type at or before `moment` (None for a type that is off)."""
    today = _slot_clock(sch, moment)
    full = today - timedelta(days=(moment.weekday() - sch["full_weekday"]) % 7)
    if full > moment:
        full -= timedelta(days=7)
    diff = (today if today <= moment else today - timedelta(days=1)) if sch["diff_daily"] else None
    step = timedelta(hours=sch["incr_every_hours"]) if sch["incr_every_hours"] else None
    incr = today + ((moment - today) // step) * step if step else None
    return {"full": full, "diff": diff, "incr": incr}


def reset_schedule_state(inst: instances.Instance, sch: dict[str, Any], moment: datetime) -> None:
    """Mark every slot up to `moment` as handled, so a newly saved schedule waits for its next slot instead of firing at once."""
    store.kv_set(inst.id, STATE_KEY, {k: iso(v) for k, v in latest_slots(sch, moment).items() if v})


def due_type(sch: dict[str, Any], state: dict[str, str], moment: datetime) -> tuple[str | None, dict[str, str]]:
    """(backup type to run now or None, the slots to mark handled). Several slots can be due after downtime: the strongest type runs once. A slot that falls on
    the same moment as a stronger type's slot is covered by it."""
    slots = latest_slots(sch, moment)
    due, handled = None, dict(state)
    for kind in BACKUP_TYPES:
        slot = slots[kind]
        if slot is None:
            continue
        stronger = [slots[k] for k in BACKUP_TYPES[:BACKUP_TYPES.index(kind)]]
        if slot in stronger:
            handled[kind] = iso(slot)  # type: ignore[assignment]
            continue
        seen = parse_iso(state.get(kind))
        if seen is None or slot > seen:
            handled[kind] = iso(slot)  # type: ignore[assignment]
            due = due or kind
    return due, handled


def next_run(sch: dict[str, Any], state: dict[str, str], moment: datetime) -> datetime | None:
    """When the next backup is due: now when a slot was missed, otherwise the earliest coming slot."""
    if not sch["enabled"]:
        return None
    if due_type(sch, state, moment)[0]:
        return moment
    slots = latest_slots(sch, moment)
    step = {"full": timedelta(days=7), "diff": timedelta(days=1), "incr": timedelta(hours=sch["incr_every_hours"] or 1)}
    upcoming = [slot + step[k] for k, slot in slots.items() if slot is not None]
    return min(upcoming) if upcoming else None


def _tick(moment: datetime | None = None) -> None:
    """One pass of the scheduler over every managed instance: watch the WAL archive and start the backup that is due. `moment` is for tests."""
    moment = moment or now()
    for inst in instances.list_all():
        if inst.kind == "remote" or not inst.managed:
            continue
        try:
            _tick_instance(inst, moment)
        except Exception:  # noqa: BLE001 - one instance must not stop the others
            log.exception("Managed PostgreSQL backup scheduler: %s", inst.id)


def _tick_instance(inst: instances.Instance, moment: datetime) -> None:
    if not stanza_ready(inst) or inst.engine.health()["status"] != "ready":
        return
    stats = observe_archive(inst, fresh=True)
    alert = store.kv_get(inst.id, ALERT_KEY)
    if stats and stats["alert"] and not alert:
        store.kv_set(inst.id, ALERT_KEY, {"at": store.now()})
        notify.emit("lakebase.backup.failed", {"owner": None, "kind": "failure", "title": f"WAL archiving of {inst.label} is failing",
                                               "body": "The server cannot copy its WAL segments to the backup repository, so point-in-time recovery stops at the "
                                                       "last archived segment and WAL piles up on disk. Check the repository.", "url": "/compute/postgres/backups",
                                               "instance": inst.id})
    elif stats and not stats["failing"] and alert:
        store.kv_delete(inst.id, ALERT_KEY)
    sch = settings(inst)["schedule"]
    if not sch["enabled"]:
        return
    state = store.kv_get(inst.id, STATE_KEY)
    if state is None:
        reset_schedule_state(inst, sch, moment)
        return
    kind, handled = due_type(sch, state, moment)
    if kind is None:
        if handled != state:
            store.kv_set(inst.id, STATE_KEY, handled)
        return
    try:
        start_backup(inst, kind, trigger="scheduled", actor="system")
    except Conflict:
        return  # busy: the slot stays due and the next tick tries again
    store.kv_set(inst.id, STATE_KEY, handled)


def _sync_servers() -> None:
    """After a start: bring pgbackrest.conf, the key files and the `backrest` block of every instance in line with the stored settings (paths can change when
    the data directory moved), and tell a running server to re-read them."""
    for inst in instances.list_all():
        if inst.kind == "remote" or not inst.managed or store.kv_get(inst.id, STANZA_KEY) is None:
            continue
        try:
            write_conf(inst, settings(inst))
            if sync_server_settings(inst) and inst.engine.health()["status"] == "ready":
                inst.engine.reload()
        except Exception:  # noqa: BLE001 - one instance must not stop the others
            log.exception("Managed PostgreSQL backups: could not refresh the settings of %s", inst.id)


def _loop() -> None:
    _sync_servers()
    while not _cancel.wait(TICK_SECONDS):
        try:
            _tick()
        except Exception as e:  # noqa: BLE001 - the scheduler must outlive any single failure
            diagnostics.capture("background", e, source="scheduler:lakebase-backups")
            log.exception("Managed PostgreSQL backup scheduler")


def start_scheduler() -> None:
    """Start the daemon thread (idempotent): finish rows left running by a dead process, rewrite the server blocks, then tick every TICK_SECONDS."""
    if not workers.is_primary():
        return
    global _scheduler
    with _lock:
        if _scheduler is not None and _scheduler.is_alive():
            return
        _cancel.clear()
        recover_interrupted()
        _scheduler = threading.Thread(target=_loop, name=SCHEDULER_THREAD, daemon=True)
        _scheduler.start()


def stop_scheduler() -> None:
    _cancel.set()
    thread = _scheduler
    if thread is not None and thread.is_alive():
        thread.join(timeout=5)


def drop_instance(inst: instances.Instance) -> None:
    """A clone is being deleted: forget its history. Its repository files go with its work directory."""
    with closing(db()) as c, c:
        c.execute("delete from backup_runs where instance = ?", (inst.id,))
        c.execute("delete from backup_ops where instance = ?", (inst.id,))
    _stats_cache.pop(inst.id, None)
    _applied_env.pop(inst.id, None)
    _recovery_env.pop(inst.id, None)


instances.on_startup(start_scheduler)
instances.on_shutdown(stop_scheduler)
instances.on_drop(drop_instance)


# ------------------------------------------------------------------------------------------------------------------------------- status and health

def tool_state() -> dict[str, Any]:
    return tools.status(TOOL)


def schedule_view(inst: instances.Instance, st: dict[str, Any]) -> dict[str, Any]:
    state = store.kv_get(inst.id, STATE_KEY) or {}
    nxt = next_run(st["schedule"], state, now())
    return {**st["schedule"], "next_run_at": iso(nxt)}


def summary(inst: instances.Instance) -> dict[str, Any]:
    """A small, cheap answer for the overview page: never starts pgBackRest."""
    if inst.kind == "remote" or not inst.managed:
        return {"available": False, "enabled": False, "archiving": False, "detail": "Backups need the managed local cluster.", "last_ok_at": None,
                "age_hours": None, "wal_lag_bytes": None, "repo_bytes": None, "next_run_at": None}
    found = tools.find(TOOL) is not None
    ready = stanza_ready(inst)
    last = last_runs(inst)["ok"] if ready else None
    stats = archiver(inst) if ready else None
    state = store.kv_get(inst.id, STATE_KEY) or {}
    nxt = next_run(settings(inst)["schedule"], state, now()) if ready else None
    cached = store.kv_get(inst.id, REPO_SIZE_KEY)
    last_ok = last["finished_at"] if last else None
    detail = ("pgBackRest is not installed." if not found else "WAL archiving is not enabled." if not ready else
              "The instance is stopped." if inst.engine.health()["status"] != "ready" else "WAL archiving is failing." if stats and stats["failing"] else "Backups are set up.")
    return {"available": found, "enabled": ready, "archiving": bool(ready and stats and stats["archive_mode"] == "on" and not stats["failing"]),
            "last_ok_at": last_ok, "age_hours": age_hours(last_ok), "wal_lag_bytes": stats["wal_lag_bytes"] if stats else None,
            "repo_bytes": cached["bytes"] if cached and cached.get("bytes") else None, "next_run_at": iso(nxt), "detail": detail}


def age_hours(at: str | None) -> float | None:
    moment = parse_iso(at)
    return round((now() - moment).total_seconds() / 3600, 2) if moment else None


def _healthy_window_hours(sch: dict[str, Any]) -> float:
    """How old the last good backup may be before the instance is unhealthy: twice the shortest cadence of the schedule."""
    cadence = [168.0]
    if sch["diff_daily"]:
        cadence.append(24.0)
    if sch["incr_every_hours"]:
        cadence.append(float(sch["incr_every_hours"]))
    return 2 * min(cadence)


def health() -> dict[str, Any]:
    """For the operations page: one entry per managed instance with archiving set up, the worst backup age and the number of failing instances."""
    entries = []
    for inst in instances.list_all():
        if inst.kind == "remote" or not inst.managed:
            continue
        try:
            if not stanza_ready(inst):
                continue
            entries.append(_health_entry(inst))
        except Exception:  # noqa: BLE001 - one instance's trouble must not hide the others
            log.exception("Managed PostgreSQL backup health: %s", inst.id)
    ages = [e["age_hours"] for e in entries if e["enabled"] and e["age_hours"] is not None]
    return {"instances": entries, "age_hours": max(ages) if ages else None, "failing": sum(1 for e in entries if not e["healthy"])}


def _health_entry(inst: instances.Instance) -> dict[str, Any]:
    st = settings(inst)
    last = last_runs(inst)
    last_ok = last["ok"]["finished_at"] if last["ok"] else None
    failed = last["failed"]
    stats = observe_archive(inst)
    state = store.kv_get(inst.id, STATE_KEY) or {}
    nxt = next_run(st["schedule"], state, now())
    age = age_hours(last_ok)
    archive_failing = bool(stats and stats["alert"])
    failed_after_ok = bool(failed and (not last_ok or failed["finished_at"] > last_ok))
    healthy = not archive_failing and not failed_after_ok
    if st["schedule"]["enabled"] and healthy:
        window = _healthy_window_hours(st["schedule"])
        reference = age if age is not None else age_hours(store.kv_get(inst.id, STANZA_KEY)["at"])
        healthy = reference is not None and reference <= window
    cached = store.kv_get(inst.id, REPO_SIZE_KEY)
    return {"id": inst.id, "enabled": st["schedule"]["enabled"], "last_ok_at": last_ok, "age_hours": age, "last_failed_at": failed["finished_at"] if failed else None,
            "last_error": failed["error"] if failed else None, "next_run_at": iso(nxt), "wal_lag_bytes": stats["wal_lag_bytes"] if stats else None,
            "wal_lag_seconds": stats["wal_lag_seconds"] if stats else None, "archive_failing": archive_failing,
            "repo_bytes": cached["bytes"] if cached and cached.get("bytes") else None, "healthy": healthy}
