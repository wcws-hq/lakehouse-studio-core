# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Cloud connections, SSH hosts, host keys, worker state and bootstrap runs (SQLite, backend/data/cloud/cloud.sqlite, mode 600).

A connection is either a cloud account (aws, gcp, azure, digitalocean, hetzner, linode, vultr) or a host reachable over
SSH (provider "custom"). Everything secret (API keys, service-account JSON, SSH private keys, passwords) is stored in the
`secrets` column encrypted by app.cloud.vault; non-secret settings are in `config`. This module never returns decrypted
secrets unless the function name says so (`secret_values`).
"""
import json
import re
import secrets as pysecrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from app import secrets_manager
from app.cloud import vault
from app.stores.settings import Conflict, Invalid, NotFound

DB_PATH = vault.DATA_DIR / "cloud.sqlite"

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
PROVIDER_IDS = ("aws", "gcp", "azure", "digitalocean", "hetzner", "linode", "vultr", "custom")

_SCHEMA = """
create table if not exists connections (
  id text primary key, name text not null unique, provider text not null,
  config text not null default '{}', secrets text not null default '',
  status text not null default 'unverified', identity text, status_detail text, validated_at text,
  source text,
  host_state text, host_state_detail text, host_latency_ms integer, host_checked_at text,
  created_by text not null, created_at text not null, updated_at text not null);
create table if not exists host_keys (
  connection_id text not null references connections(id) on delete cascade, role text not null,
  key_type text not null, fingerprint text not null, public_key text not null, mode text not null,
  pinned_at text not null, pinned_by text not null, primary key (connection_id, role));
create table if not exists workers (
  connection_id text primary key references connections(id) on delete cascade,
  data text not null default '{}', secrets text not null default '', updated_at text not null);
create table if not exists bootstrap_runs (
  id integer primary key autoincrement, connection_id text not null references connections(id) on delete cascade,
  components text not null, status text not null, started_at text not null, ended_at text, error text,
  actor text not null, log text not null default '');
create index if not exists bootstrap_runs_host on bootstrap_runs (connection_id, id desc);
"""

_lock = threading.Lock()
_ready = False


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    global _ready
    vault.ensure_dir()
    c = sqlite3.connect(DB_PATH, timeout=15)
    c.row_factory = sqlite3.Row
    try:
        if not _ready:
            with _lock:
                if not _ready:
                    c.execute("pragma journal_mode=wal")
                    c.executescript(_SCHEMA)
                    c.commit()
                    DB_PATH.chmod(0o600)
                    _ready = True
        c.execute("pragma foreign_keys=on")
        yield c
        c.commit()
    finally:
        c.close()


def _conn(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["config"] = json.loads(d["config"])
    d["source"] = json.loads(d["source"]) if d["source"] else None
    raw = vault.decrypt(d["secrets"])
    d["secrets"] = {k: {**v, "reference": raw[k]} if secrets_manager.REF.fullmatch(raw[k]) else {**v, "reference": None} for k, v in vault.public_view(raw).items()}
    return d


# ---------------------------------------------------------------- connections

def check_name(name: str) -> str:
    name = (name or "").strip()
    if not NAME_RE.match(name):
        raise Invalid("name must be 1-63 characters: letters, digits, '.', '_' or '-', starting with a letter or digit")
    return name


def list_connections(provider: str | None = None) -> list[dict[str, Any]]:
    with _db() as c:
        q = "select * from connections" + (" where provider=?" if provider else "") + " order by name collate nocase"
        return [_conn(r) for r in c.execute(q, (provider,) if provider else ())]


def get_connection(cid: str) -> dict[str, Any]:
    with _db() as c:
        r = c.execute("select * from connections where id=?", (cid,)).fetchone()
    if not r:
        raise NotFound("connection not found")
    return _conn(r)


def find_by_name(name: str) -> dict[str, Any] | None:
    with _db() as c:
        r = c.execute("select * from connections where name=? collate nocase", (name,)).fetchone()
    return _conn(r) if r else None


def secret_values(cid: str, stored: bool = False) -> dict[str, Any]:
    """Decrypted secrets for one connection. Callers must never log or return these. A value that is a `{{secrets/...}}` reference is resolved
    here, as the person who saved the connection (secrets_manager.resolve_for_owner), so every runtime caller gets the real value; `stored=True`
    returns the references as saved, for code that writes the secrets back."""
    with _db() as c:
        r = c.execute("select name, secrets, created_by from connections where id=?", (cid,)).fetchone()
    if not r:
        raise NotFound("connection not found")
    values = vault.decrypt(r["secrets"])
    if stored:
        return values
    try:
        return secrets_manager.resolve_for_owner(values, r["created_by"], f"Cloud connection {r['name']}")
    except secrets_manager.ResolutionError as e:
        raise Invalid(str(e)) from None


def create_connection(name: str, provider: str, config: dict[str, Any], secrets: dict[str, Any], created_by: str,
                      status: str = "unverified", identity: str | None = None, detail: str | None = None,
                      source: dict[str, Any] | None = None) -> dict[str, Any]:
    if provider not in PROVIDER_IDS:
        raise Invalid(f"unknown provider: {provider}")
    name = check_name(name)
    cid = "c_" + pysecrets.token_hex(4)
    now = _now()
    with _db() as c:
        if c.execute("select 1 from connections where name=? collate nocase", (name,)).fetchone():
            raise Conflict(f"a connection named '{name}' already exists")
        c.execute("insert into connections (id,name,provider,config,secrets,status,identity,status_detail,validated_at,source,created_by,created_at,updated_at)"
                  " values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (cid, name, provider, json.dumps(config), vault.encrypt(secrets), status, identity, detail,
                   now if status != "unverified" else None, json.dumps(source) if source else None, created_by, now, now))
    return get_connection(cid)


def update_connection(cid: str, name: str | None, config: dict[str, Any], secrets: dict[str, Any]) -> dict[str, Any]:
    """Replace config and secrets wholesale (the caller merges kept secrets first)."""
    cur = get_connection(cid)
    new_name = check_name(name) if name is not None else cur["name"]
    with _db() as c:
        if new_name.lower() != cur["name"].lower() and c.execute("select 1 from connections where name=? collate nocase", (new_name,)).fetchone():
            raise Conflict(f"a connection named '{new_name}' already exists")
        c.execute("update connections set name=?, config=?, secrets=?, updated_at=? where id=?",
                  (new_name, json.dumps(config), vault.encrypt(secrets), _now(), cid))
    return get_connection(cid)


def set_validation(cid: str, status: str, identity: str | None, detail: str | None) -> dict[str, Any]:
    with _db() as c:
        c.execute("update connections set status=?, identity=?, status_detail=?, validated_at=?, updated_at=? where id=?",
                  (status, identity, detail, _now(), _now(), cid))
    return get_connection(cid)


def set_host_state(cid: str, state: str, detail: str | None, latency_ms: int | None) -> None:
    with _db() as c:
        c.execute("update connections set host_state=?, host_state_detail=?, host_latency_ms=?, host_checked_at=? where id=?",
                  (state, detail, latency_ms, _now(), cid))


def set_config_value(cid: str, key: str, value: Any) -> None:
    """Change one non-secret config key (used to fill in a launched instance's address once the cloud reports it)."""
    with _db() as c:
        r = c.execute("select config from connections where id=?", (cid,)).fetchone()
        if not r:
            raise NotFound("connection not found")
        cfg = json.loads(r["config"])
        cfg[key] = value
        c.execute("update connections set config=?, updated_at=? where id=?", (json.dumps(cfg), _now(), cid))


def hosts_for_instance(provider_connection_id: str, instance_id: str) -> list[dict[str, Any]]:
    return [h for h in list_connections("custom")
            if h["source"] and h["source"].get("connection_id") == provider_connection_id and h["source"].get("instance_id") == instance_id]


def delete_connection(cid: str) -> None:
    with _db() as c:
        if not c.execute("select 1 from connections where id=?", (cid,)).fetchone():
            raise NotFound("connection not found")
        c.execute("delete from connections where id=?", (cid,))


# ---------------------------------------------------------------- host keys

def get_host_key(cid: str, role: str = "target") -> dict[str, Any] | None:
    with _db() as c:
        r = c.execute("select * from host_keys where connection_id=? and role=?", (cid, role)).fetchone()
    return dict(r) if r else None


def pin_host_key(cid: str, role: str, key_type: str, fingerprint: str, public_key: str, mode: str, actor: str) -> dict[str, Any]:
    with _db() as c:
        c.execute("insert into host_keys (connection_id,role,key_type,fingerprint,public_key,mode,pinned_at,pinned_by) values (?,?,?,?,?,?,?,?) "
                  "on conflict(connection_id,role) do update set key_type=excluded.key_type, fingerprint=excluded.fingerprint, "
                  "public_key=excluded.public_key, mode=excluded.mode, pinned_at=excluded.pinned_at, pinned_by=excluded.pinned_by",
                  (cid, role, key_type, fingerprint, public_key, mode, _now(), actor))
    return get_host_key(cid, role)  # type: ignore[return-value]


def unpin_host_key(cid: str, role: str) -> None:
    with _db() as c:
        c.execute("delete from host_keys where connection_id=? and role=?", (cid, role))


# ---------------------------------------------------------------- workers

def get_worker(cid: str) -> dict[str, Any] | None:
    """Non-secret worker state: components, versions, ports, verification results."""
    with _db() as c:
        r = c.execute("select data from workers where connection_id=?", (cid,)).fetchone()
    return json.loads(r["data"]) if r else None


def worker_secrets(cid: str) -> dict[str, Any]:
    with _db() as c:
        r = c.execute("select secrets from workers where connection_id=?", (cid,)).fetchone()
    return vault.decrypt(r["secrets"]) if r else {}


def save_worker(cid: str, data: dict[str, Any], secrets: dict[str, Any] | None = None) -> None:
    """Store worker state; `secrets=None` keeps the stored secrets, a dict replaces them."""
    with _db() as c:
        cur = c.execute("select secrets from workers where connection_id=?", (cid,)).fetchone()
        enc = vault.encrypt(secrets) if secrets is not None else (cur["secrets"] if cur else "")
        c.execute("insert into workers (connection_id,data,secrets,updated_at) values (?,?,?,?) "
                  "on conflict(connection_id) do update set data=excluded.data, secrets=excluded.secrets, updated_at=excluded.updated_at",
                  (cid, json.dumps(data), enc, _now()))


def hosts_with_workers() -> list[str]:
    with _db() as c:
        return [r["connection_id"] for r in c.execute("select connection_id from workers")]


# ---------------------------------------------------------------- bootstrap runs

def create_run(cid: str, components: list[str], actor: str) -> int:
    with _db() as c:
        cur = c.execute("insert into bootstrap_runs (connection_id,components,status,started_at,actor) values (?,?,?,?,?)",
                        (cid, json.dumps(components), "running", _now(), actor))
        return cur.lastrowid  # type: ignore[return-value]


def append_log(run_id: int, text: str) -> None:
    with _db() as c:
        c.execute("update bootstrap_runs set log = log || ? where id=?", (text, run_id))


def finish_run(run_id: int, status: str, error: str | None = None) -> None:
    with _db() as c:
        c.execute("update bootstrap_runs set status=?, ended_at=?, error=? where id=?", (status, _now(), error, run_id))


def get_run(run_id: int, offset: int = 0) -> dict[str, Any]:
    """Run row plus the log from character `offset` and the offset to poll from next."""
    with _db() as c:
        r = c.execute("select * from bootstrap_runs where id=?", (run_id,)).fetchone()
    if not r:
        raise NotFound("bootstrap run not found")
    d = dict(r)
    d["components"] = json.loads(d["components"])
    log = d.pop("log")
    return {"run": d, "log": log[offset:], "next_offset": len(log)}


def list_runs(cid: str, limit: int = 20) -> list[dict[str, Any]]:
    with _db() as c:
        rows = c.execute("select id,connection_id,components,status,started_at,ended_at,error,actor from bootstrap_runs "
                         "where connection_id=? order by id desc limit ?", (cid, limit)).fetchall()
    return [{**dict(r), "components": json.loads(r["components"])} for r in rows]


def interrupt_stale_runs() -> None:
    """Runs left 'running' by a previous process can never finish."""
    with _db() as c:
        c.execute("update bootstrap_runs set status='failed', ended_at=?, error='Interrupted by server restart' where status='running'", (_now(),))
