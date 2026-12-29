# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Control-plane store: environment definitions and settings, environment variables, per-environment role overrides,
the lifecycle audit trail and promotion records (SQLite, `control/control.sqlite` under app.paths.control_dir(), mode 600).

Every environment's API process and the proxy read this file; only the proxy writes it. Secret variable values are
encrypted with a key derived from the per-install secret (app/env/signing.py), so the file alone does not reveal them.
"""
import base64
import hashlib
import json
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from cryptography.fernet import Fernet, InvalidToken

from app import dbsig
from app.paths import DEFAULT_DATA_ROOT, HOME_DBT_DIR, HOME_DUCKDB_FILE, control_dir
from app.stores.settings import unseen


class StoreError(Exception):
    status = 400


class NotFound(StoreError):
    status = 404


class Conflict(StoreError):
    status = 409


class Invalid(StoreError):
    status = 422


SLUG_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
RESERVED_SLUGS = {"control", "logs", "envs", "api", "admin", "default", "environments", "environment", "promote", "account", "sign-in"}
COLORS = ("red", "amber", "green", "blue", "accent", "gray")
MAX_PORT_OFFSET = 9000
PORT_OFFSET_STEP = 1000
# The ports of the managed subprocesses before an environment's offset is added, as (first, last): every `app.paths.port` / `port_range` caller (AI gateway, MLflow, model
# serving, Feast, Unity Catalog, hosted apps, SkyPilot, managed PostgreSQL). An offset is unusable when one of them would land on a port the control plane listens on
# (offset 4000 puts the AI gateway on the proxy's default :8000).
MANAGED_PORTS = ((4000, 4000), (5010, 5010), (5100, 5199), (6566, 6566), (8085, 8085), (8600, 8699), (46600, 46600), (46900, 46900), (54329, 54329))


def offset_clash(offset: int, listening: Iterable[int]) -> int | None:
    """A port in `listening` that a managed subprocess of an environment with this offset would need, or None."""
    return next((p for p in listening for low, high in MANAGED_PORTS if low + offset <= p <= high + offset), None)


_BOOLS = ("protected", "read_only", "require_confirm", "deploy_freeze", "run_schedulers", "is_default")
_JSONS = ("settings_editors", "readonly_allow")
_PATCHABLE = ("name", "description", "color", "protected", "read_only", "require_confirm", "deploy_freeze", "settings_editors",
              "run_schedulers", "idle_stop_minutes", "dbt_target", "dbt_schema_suffix", "default_engine", "default_warehouse",
              "readonly_allow", "is_default")

_SCHEMA = """
create table if not exists environments (
  slug text primary key, name text not null unique, description text not null default '', color text not null default 'blue',
  protected integer not null default 0, read_only integer not null default 0, require_confirm integer not null default 0,
  deploy_freeze integer not null default 0, settings_editors text not null default '[]', run_schedulers integer not null default 1,
  idle_stop_minutes integer not null default 30, port_offset integer not null, instance_port integer not null,
  dbt_target text not null, dbt_schema_suffix text not null default '', default_engine text, default_warehouse text,
  readonly_allow text not null default '[]', is_default integer not null default 0, data_root text not null,
  duckdb_file text not null, dbt_dir text not null, created_at text not null, position integer not null);
create table if not exists env_variables (slug text not null, key text not null, value text not null, secret integer not null default 0,
  primary key (slug, key));
create table if not exists env_audit (id integer primary key autoincrement, ts text not null, actor text not null, action text not null,
  env text, details text, outcome text not null default 'success');
create index if not exists env_audit_ts on env_audit (ts desc);
create table if not exists promotions (id text primary key, ts text not null, actor text not null, source text not null, target text not null,
  kinds text not null, counts text not null, status text not null, dry_run integer not null, note text not null default '',
  results text not null, bundle_path text, rolled_back_at text);
"""

_lock = threading.Lock()
_ready: set[Path] = set()


def _path() -> Path:
    return control_dir() / "control.sqlite"


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    global _envs
    path = _path()
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        if path not in _ready:
            with _lock:
                if path not in _ready:
                    conn.execute("pragma journal_mode=wal")
                    conn.executescript(_SCHEMA)
                    path.chmod(0o600)
                    _ready.add(path)
        before = conn.total_changes
        yield conn
        conn.commit()
        if conn.total_changes != before:
            _envs = None  # this process changed the table: the next read starts from the file
    finally:
        conn.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _row(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    for k in _BOOLS:
        d[k] = bool(d[k])
    for k in _JSONS:
        d[k] = json.loads(d[k])
    return d


# ---------------------------------------------------------------- environments

# Every request the proxy forwards asks for the environment several times (which one, where its instance listens, its data folder): a read of the whole table, once per
# change of the file, serves them all. `_envs` is (file signature, read at, rows in list order); see app/dbsig.py for how a change is noticed.
_ENVS_MAX_AGE = 5.0
_envs: tuple[tuple[Any, ...], float, list[dict[str, Any]]] | None = None


def _table() -> list[dict[str, Any]]:
    global _envs
    sig, held = dbsig.signature(_path()), _envs
    if held is not None and held[0] == sig and time.monotonic() - held[1] < _ENVS_MAX_AGE:
        return held[2]
    with _db() as c:
        rows = [_row(r) for r in c.execute("select * from environments order by position, slug")]
    _envs = (sig, time.monotonic(), rows)
    return rows


def _copy(env: dict[str, Any]) -> dict[str, Any]:
    return {k: list(v) if isinstance(v, list) else v for k, v in env.items()}


def list_envs() -> list[dict[str, Any]]:
    return [_copy(e) for e in _table()]


def get_env(slug: str) -> dict[str, Any]:
    for e in _table():
        if e["slug"] == slug:
            return _copy(e)
    raise NotFound(f"environment not found: {slug}")


def find_env(slug: str) -> dict[str, Any] | None:
    try:
        return get_env(slug)
    except NotFound:
        return None


def default_env() -> dict[str, Any]:
    rows = _table()
    if not rows:
        raise NotFound("no environments are defined")
    return _copy(min(rows, key=lambda e: (not e["is_default"], e["position"], e["slug"])))


def validate_name(name: Any) -> str:
    if not isinstance(name, str) or not name.strip():
        raise Invalid("name cannot be empty")
    if len(name.strip()) > 60:
        raise Invalid("name is at most 60 characters")
    if any(unseen(ch) for ch in name):
        raise Invalid("name cannot contain control or invisible characters")
    return name.strip()


def _validate_color(color: Any) -> str:
    if color not in COLORS:
        raise Invalid(f"color must be one of {', '.join(COLORS)}")
    return color


def validate_slug(slug: str) -> str:
    if not SLUG_RE.match(slug):
        raise Invalid("slug must start with a letter and use 2 to 31 lowercase letters, digits or hyphens")
    if slug in RESERVED_SLUGS:
        raise Invalid(f"'{slug}' is reserved")
    return slug


def _validate_allow(values: Any) -> list[str]:
    if not isinstance(values, list) or any(not isinstance(v, str) or not v.startswith("/api/") for v in values):
        raise Invalid("read-only allow-list entries must be API path prefixes starting with /api/")
    return sorted(set(values))


def _validate_editors(values: Any) -> list[str]:
    if not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values):
        raise Invalid("settings editors must be a list of user names or group names")
    return sorted({v.strip() for v in values})


def _text_or_none(value: Any, what: str) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str) or len(value) > 120:
        raise Invalid(f"{what} must be a short text")
    return value.strip()


def _validate_dbt(target: Any, suffix: Any) -> tuple[str, str]:
    if not isinstance(target, str) or not re.match(r"^[A-Za-z][A-Za-z0-9_]{0,40}$", target):
        raise Invalid("dbt target must be a name made of letters, digits and underscores")
    if not isinstance(suffix, str) or (suffix and not re.match(r"^[A-Za-z0-9_]{1,40}$", suffix)):
        raise Invalid("dbt schema suffix may only contain letters, digits and underscores")
    return target, suffix


def next_instance_port(base: int) -> int:
    with _db() as c:
        used = {r[0] for r in c.execute("select instance_port from environments")}
    port = base + 1
    while port in used:
        port += 1
    return port


def next_port_offset(listening: Iterable[int] = ()) -> int:
    with _db() as c:
        used = {r[0] for r in c.execute("select port_offset from environments")}
    taken = tuple(listening)
    offset = 0
    while offset in used or offset_clash(offset, taken):
        offset += PORT_OFFSET_STEP
    if offset > MAX_PORT_OFFSET:
        raise Conflict("no free port offset is left; delete an unused environment first")
    return offset


def env_paths(slug: str) -> dict[str, str]:
    root = DEFAULT_DATA_ROOT / "envs" / slug
    return {"data_root": str(root), "duckdb_file": str(root / "warehouse.duckdb"), "dbt_dir": str(root / "dbt_project")}


def create_env(*, slug: str, name: str, instance_port: int, port_offset: int | None = None, description: str = "", color: str = "blue",
               protected: bool = False, require_confirm: bool | None = None, run_schedulers: bool = True, dbt_target: str | None = None,
               dbt_schema_suffix: str = "", is_default: bool = False, paths: dict[str, str] | None = None) -> dict[str, Any]:
    slug = validate_slug(slug)
    name = validate_name(name)
    color = _validate_color(color)
    target, suffix = _validate_dbt(dbt_target or slug.replace("-", "_"), dbt_schema_suffix)
    offset = next_port_offset() if port_offset is None else port_offset
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0 or offset > MAX_PORT_OFFSET or offset % PORT_OFFSET_STEP:
        raise Invalid(f"port offset must be a multiple of {PORT_OFFSET_STEP} between 0 and {MAX_PORT_OFFSET}")
    where = paths or env_paths(slug)
    with _db() as c:
        if c.execute("select 1 from environments where slug=? or name=?", (slug, name)).fetchone():
            raise Conflict(f"an environment named '{name}' or with slug '{slug}' already exists")
        if c.execute("select 1 from environments where port_offset=?", (offset,)).fetchone():
            raise Conflict(f"port offset {offset} is already used by another environment")
        position = (c.execute("select coalesce(max(position), 0) from environments").fetchone()[0]) + 1
        first = c.execute("select 1 from environments limit 1").fetchone() is None
        if is_default or first:
            c.execute("update environments set is_default=0")
        c.execute(
            "insert into environments (slug,name,description,color,protected,read_only,require_confirm,deploy_freeze,settings_editors,run_schedulers,"
            "idle_stop_minutes,port_offset,instance_port,dbt_target,dbt_schema_suffix,default_engine,default_warehouse,readonly_allow,is_default,"
            "data_root,duckdb_file,dbt_dir,created_at,position) values (?,?,?,?,?,0,?,0,'[]',?,30,?,?,?,?,null,null,'[]',?,?,?,?,?,?)",
            (slug, name, description.strip()[:400], color, int(protected), int(protected if require_confirm is None else require_confirm),
             int(run_schedulers), offset, instance_port, target, suffix, int(is_default or first), where["data_root"], where["duckdb_file"],
             where["dbt_dir"], _now(), position))
    return get_env(slug)


def update_env(slug: str, patch: dict[str, Any]) -> dict[str, Any]:
    if not patch:
        return get_env(slug)  # an empty edit changes nothing (it would otherwise build `update ... set  where`)
    current = get_env(slug)
    unknown = set(patch) - set(_PATCHABLE)
    if unknown:
        raise Invalid(f"cannot change: {', '.join(sorted(unknown))}")
    new = dict(current)
    for key, value in patch.items():
        if key == "name":
            value = validate_name(value)
        elif key == "color":
            value = _validate_color(value)
        elif key == "readonly_allow":
            value = _validate_allow(value)
        elif key == "settings_editors":
            value = _validate_editors(value)
        elif key in _BOOLS:
            if not isinstance(value, bool):
                raise Invalid(f"{key} must be true or false")
        elif key == "idle_stop_minutes":
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 10080:
                raise Invalid("idle stop minutes must be a whole number between 1 and 10080")
        elif key in ("default_engine", "default_warehouse"):
            value = _text_or_none(value, key)
        elif key == "description":
            value = str(value).strip()[:400]
        new[key] = value
    new["dbt_target"], new["dbt_schema_suffix"] = _validate_dbt(new["dbt_target"], new["dbt_schema_suffix"])
    with _db() as c:
        if "name" in patch and c.execute("select 1 from environments where name=? and slug<>?", (new["name"], slug)).fetchone():
            raise Conflict(f"an environment named '{new['name']}' already exists")
        if new["is_default"] and not current["is_default"]:
            c.execute("update environments set is_default=0")
        elif current["is_default"] and not new["is_default"]:
            raise Invalid("choose another environment as the default instead of unsetting this one")
        sets = [k for k in _PATCHABLE if k in patch]
        c.execute(f"update environments set {', '.join(f'{k}=?' for k in sets)} where slug=?",
                  [json.dumps(new[k]) if k in _JSONS else (int(new[k]) if k in _BOOLS else new[k]) for k in sets] + [slug])
    return get_env(slug)


def delete_env(slug: str) -> dict[str, Any]:
    env = get_env(slug)
    if env["is_default"]:
        raise Conflict("the default environment cannot be deleted; make another environment the default first")
    with _db() as c:
        c.execute("delete from env_variables where slug=?", (slug,))
        c.execute("delete from environments where slug=?", (slug,))
    return env


def bootstrap_dev(instance_base_port: int) -> dict[str, Any] | None:
    """First start: the pre-existing single workspace becomes the environment `dev`, in place (its data is never moved)."""
    if list_envs():
        return None
    return create_env(slug="dev", name="Development", description="The original workspace, kept where it always was.", color="blue",
                      port_offset=0, instance_port=instance_base_port + 1, run_schedulers=True, dbt_target="dev", is_default=True,
                      paths={"data_root": str(DEFAULT_DATA_ROOT), "duckdb_file": str(HOME_DUCKDB_FILE), "dbt_dir": str(HOME_DBT_DIR)})


# ---------------------------------------------------------------- variables

def _fernet() -> Fernet:
    from app.env import signing  # local: signing reads the control directory, this module only needs the key
    digest = hashlib.sha256(signing.install_secret().encode() + b"|env-variables").digest()
    return Fernet(base64.urlsafe_b64encode(digest))


_VAR_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_RESERVED_PREFIX = ("LAKEHOUSE_", "PATH", "HOME", "PYTHON")


def list_variables(slug: str, *, reveal: bool = False) -> list[dict[str, Any]]:
    get_env(slug)
    out: list[dict[str, Any]] = []
    with _db() as c:
        rows = c.execute("select key, value, secret from env_variables where slug=? order by key", (slug,)).fetchall()
    f = _fernet()
    for r in rows:
        secret = bool(r["secret"])
        value = r["value"]
        if secret:
            try:
                value = f.decrypt(value.encode()).decode() if reveal else ""
            except InvalidToken:
                value = ""
        out.append({"key": r["key"], "value": value if (reveal or not secret) else "", "secret": secret, "has_value": bool(r["value"])})
    return out


def set_variables(slug: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Replace the whole set. A secret whose `value` is None or missing keeps its stored value."""
    get_env(slug)
    seen: set[str] = set()
    existing = {r["key"]: r for r in list_variables(slug, reveal=True)}
    f = _fernet()
    rows: list[tuple[str, str, str, int]] = []
    for it in items:
        key = str(it.get("key", "")).strip()
        if not _VAR_KEY.match(key):
            raise Invalid(f"'{key}' is not a valid variable name (letters, digits and underscores, not starting with a digit)")
        if key.upper().startswith(_RESERVED_PREFIX):
            raise Invalid(f"'{key}' is reserved by the platform")
        if key in seen:
            raise Invalid(f"variable {key} is listed twice")
        seen.add(key)
        secret = bool(it.get("secret"))
        value = it.get("value")
        if value is None:
            old = existing.get(key)
            if old is None or not old["secret"]:
                raise Invalid(f"variable {key} needs a value")
            value = old["value"]
        if not isinstance(value, str):
            raise Invalid(f"value of {key} must be text")
        rows.append((slug, key, f.encrypt(value.encode()).decode() if secret else value, int(secret)))
    with _db() as c:
        c.execute("delete from env_variables where slug=?", (slug,))
        c.executemany("insert into env_variables (slug, key, value, secret) values (?,?,?,?)", rows)
    return list_variables(slug)


def variables_for_injection(slug: str) -> dict[str, str]:
    return {v["key"]: v["value"] for v in list_variables(slug, reveal=True)}


# ---------------------------------------------------------------- audit

def audit(actor: str, action: str, env: str | None, details: dict[str, Any] | None = None, outcome: str = "success") -> None:
    with _db() as c:
        c.execute("insert into env_audit (ts, actor, action, env, details, outcome) values (?,?,?,?,?,?)",
                  (_now(), actor, action, env, json.dumps(details or {}), outcome))


def list_audit(slug: str | None, limit: int) -> list[dict[str, Any]]:
    limit = max(1, min(limit, 1000))
    with _db() as c:
        if slug:
            rows = c.execute("select * from env_audit where env=? order by id desc limit ?", (slug, limit)).fetchall()
        else:
            rows = c.execute("select * from env_audit order by id desc limit ?", (limit,)).fetchall()
    return [{**dict(r), "details": json.loads(r["details"] or "{}")} for r in rows]


# ---------------------------------------------------------------- promotions

def create_promotion(*, actor: str, source: str, target: str, kinds: list[str], counts: dict[str, int], status: str, dry_run: bool, note: str,
                     results: list[dict[str, Any]], bundle: list[dict[str, Any]] | None) -> dict[str, Any]:
    pid = uuid.uuid4().hex[:12]
    bundle_path: str | None = None
    if bundle:
        folder = control_dir() / "promotions"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{pid}.json"
        path.write_text(json.dumps(bundle))
        path.chmod(0o600)
        bundle_path = str(path)
    with _db() as c:
        c.execute("insert into promotions (id, ts, actor, source, target, kinds, counts, status, dry_run, note, results, bundle_path) "
                  "values (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (pid, _now(), actor, source, target, json.dumps(kinds), json.dumps(counts), status, int(dry_run), note, json.dumps(results), bundle_path))
    return get_promotion(pid)


def _promotion(r: sqlite3.Row, *, full: bool) -> dict[str, Any]:
    d = {"id": r["id"], "ts": r["ts"], "actor": r["actor"], "source": r["source"], "target": r["target"], "kinds": json.loads(r["kinds"]),
         "counts": json.loads(r["counts"]), "status": r["status"], "dry_run": bool(r["dry_run"]), "note": r["note"],
         "rolled_back_at": r["rolled_back_at"], "rollback_available": bool(r["bundle_path"]) and not r["rolled_back_at"]}
    if full:
        d["results"] = json.loads(r["results"])
    return d


def get_promotion(pid: str) -> dict[str, Any]:
    with _db() as c:
        r = c.execute("select * from promotions where id=?", (pid,)).fetchone()
    if r is None:
        raise NotFound(f"promotion not found: {pid}")
    return _promotion(r, full=True)


def list_promotions(limit: int) -> list[dict[str, Any]]:
    with _db() as c:
        return [_promotion(r, full=False) for r in c.execute("select * from promotions order by ts desc, rowid desc limit ?", (max(1, min(limit, 500)),))]


def promotion_bundle(pid: str) -> list[dict[str, Any]]:
    with _db() as c:
        r = c.execute("select bundle_path from promotions where id=?", (pid,)).fetchone()
    if r is None or not r["bundle_path"] or not Path(r["bundle_path"]).is_file():
        raise NotFound("this promotion has no rollback bundle")
    return json.loads(Path(r["bundle_path"]).read_text())


def mark_rolled_back(pid: str) -> None:
    with _db() as c:
        c.execute("update promotions set rolled_back_at=? where id=?", (_now(), pid))


def now_ms() -> int:
    return int(time.time() * 1000)
