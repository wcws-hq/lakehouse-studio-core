# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""AI gateway and playground store (SQLite, backend/data/ai.sqlite).

Holds provider credentials, the model list the LiteLLM proxy serves, virtual keys, the spend log written by the proxy
callback, and playground conversations. The LiteLLM proxy process imports this module too, so it must stay free of
FastAPI and engine imports.
"""
import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from cryptography.fernet import Fernet

from app.paths import data_file

DB_PATH = Path(os.environ.get("LAKEHOUSE_AI_DB") or data_file("ai.sqlite"))

_SCHEMA = """
create table if not exists providers (
    id text primary key,
    name text not null unique,
    kind text not null,
    config text not null default '{}',
    secrets text not null default '',
    enabled integer not null default 1,
    created_at text not null
);
create table if not exists models (
    id text primary key,
    alias text not null unique,
    provider_id text not null references providers(id) on delete cascade,
    upstream text not null,
    kind text not null default 'chat',
    base_model text,
    input_cost_per_token real,
    output_cost_per_token real,
    enabled integer not null default 1,
    created_at text not null,
    created_by text,
    updated_at text,
    description text,
    tags text not null default '{}',
    rate_limits text not null default '{}',
    fallbacks text not null default '[]',
    num_retries integer not null default 0,
    timeout_s real
);
create table if not exists kv (key text primary key, value text not null);
create table if not exists virtual_keys (
    id text primary key,
    name text not null,
    owner text not null,
    key_hash text not null unique,
    key_prefix text not null,
    models text not null default '[]',
    max_budget real,
    rpm_limit integer,
    tpm_limit integer,
    principal_id text,
    expires_at text,
    created_at text not null,
    revoked_at text
);
create table if not exists spend_logs (
    id integer primary key autoincrement,
    request_id text,
    ts text not null,
    model text not null,
    provider text,
    key_id text,
    key_name text not null,
    source text,
    status text not null,
    prompt_tokens integer not null default 0,
    completion_tokens integer not null default 0,
    total_tokens integer not null default 0,
    cost real not null default 0,
    latency_ms integer,
    error text,
    principal_id text
);
create index if not exists spend_logs_ts on spend_logs (ts);
create index if not exists spend_logs_key on spend_logs (key_id);
create index if not exists spend_logs_principal on spend_logs (principal_id, ts);
create index if not exists spend_logs_model on spend_logs (model, ts);
create table if not exists conversations (
    id text primary key,
    title text not null,
    models text not null default '[]',
    config text not null default '{}',
    created_at text not null,
    updated_at text not null,
    owner text
);
create table if not exists chat_messages (
    id text primary key,
    conversation_id text not null references conversations(id) on delete cascade,
    turn integer not null,
    panel integer not null default 0,
    role text not null,
    content text not null,
    model text,
    usage text,
    error text,
    tool_calls text,
    tool_call_id text,
    created_at text not null
);
create index if not exists chat_messages_conv on chat_messages (conversation_id, turn);
"""

_init_lock = threading.Lock()
_initialized = False


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    global _initialized
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("pragma secure_delete=on")  # freed pages of replaced conversation text are zeroed, not left in the file
    try:
        if not _initialized:
            with _init_lock:
                conn.execute("pragma journal_mode=wal")
                conn.execute("pragma foreign_keys=on")
                _migrate(conn)
                conn.executescript(_SCHEMA)
                DB_PATH.chmod(0o600)
                _initialized = True
        conn.execute("pragma foreign_keys=on")
        yield conn
        conn.commit()
    finally:
        conn.close()


def _fold_legacy_conversations(conn: sqlite3.Connection) -> None:
    """Chats saved before the Playground had panels kept one system prompt, temperature and max tokens per chat and one reply per model in each turn.
    Fold them into panels: each model becomes a panel with the chat's settings, replies go to the panel of the model that wrote them, and every
    panel gets its own copy of each user message. Then the old columns are dropped, which also marks the conversation as migrated."""
    kv = conn.execute("select value from kv where key = 'default_model'").fetchone() if conn.execute(
        "select 1 from sqlite_master where name = 'kv'").fetchone() else None
    fallback = kv["value"] if kv else None
    for conv in conn.execute("select * from conversations").fetchall():
        models = [m if m != "auto" or not fallback else fallback for m in json.loads(conv["models"]) or ["auto"]]
        params: dict[str, Any] = {"max_tokens": conv["max_tokens"] or 5000}
        if conv["temperature"] is not None:
            params["temperature"] = conv["temperature"]
        panels = [{"system_prompt": conv["system_prompt"], "params": params, "tools": []} for _ in models]
        conn.execute("update conversations set models = ?, config = ? where id = ?", (json.dumps(models), json.dumps({"panels": panels, "sync": True}), conv["id"]))
        rows = conn.execute("select * from chat_messages where conversation_id = ? order by turn, rowid", (conv["id"],)).fetchall()
        for turn in sorted({r["turn"] for r in rows}):
            replies = [r for r in rows if r["turn"] == turn and r["role"] == "assistant"]
            for i, r in enumerate(replies):
                panel = models.index(r["model"]) if r["model"] in models else min(i, len(models) - 1)
                conn.execute("update chat_messages set panel = ? where id = ?", (panel, r["id"]))
            for r in (r for r in rows if r["turn"] == turn and r["role"] == "user"):
                for panel in range(1, len(models)):
                    conn.execute("insert into chat_messages (id, conversation_id, turn, role, content, model, usage, error, created_at, panel) values (?,?,?,?,?,?,?,?,?,?)",
                                 (new_id(), conv["id"], turn, "user", r["content"], r["model"], r["usage"], r["error"], r["created_at"], panel))
    for column in ("system_prompt", "temperature", "max_tokens"):
        conn.execute(f"alter table conversations drop column {column}")


def _migrate(conn: sqlite3.Connection) -> None:
    """Bring a database created by an earlier version up to the current schema (api_key/api_base columns became config and sealed
    secrets). Every step checks what is already there, so a run that was interrupted halfway finishes on the next start."""
    cols = {r["name"] for r in conn.execute("pragma table_info(providers)")}
    if cols:
        for column, ddl in (("config", "config text not null default '{}'"), ("secrets", "secrets text not null default ''"),
                            ("enabled", "enabled integer not null default 1")):
            if column not in cols:
                conn.execute(f"alter table providers add column {ddl}")
        if "api_key" in cols:
            for r in conn.execute("select id, api_key, api_base from providers where config = '{}' and secrets = ''").fetchall():
                config = {"api_base": r["api_base"]} if r["api_base"] else {}
                conn.execute("update providers set config = ?, secrets = ? where id = ?",
                             (json.dumps(config), _seal({"api_key": r["api_key"]} if r["api_key"] else {}), r["id"]))
            conn.execute("alter table providers drop column api_key")
            conn.execute("alter table providers drop column api_base")
    mcols = {r["name"] for r in conn.execute("pragma table_info(models)")}
    for column, ddl in (("kind", "kind text not null default 'chat'"), ("base_model", "base_model text"), ("input_cost_per_token", "input_cost_per_token real"),
                        ("output_cost_per_token", "output_cost_per_token real"), ("enabled", "enabled integer not null default 1")):
        if mcols and column not in mcols:
            conn.execute(f"alter table models add column {ddl}")
    for column, ddl in (("created_by", "created_by text"), ("updated_at", "updated_at text"), ("description", "description text"),
                        ("tags", "tags text not null default '{}'"), ("rate_limits", "rate_limits text not null default '{}'"),
                        ("fallbacks", "fallbacks text not null default '[]'"), ("num_retries", "num_retries integer not null default 0"),
                        ("timeout_s", "timeout_s real")):
        if mcols and column not in mcols:
            conn.execute(f"alter table models add column {ddl}")
    kcols = {r["name"] for r in conn.execute("pragma table_info(virtual_keys)")}
    for column, ddl in (("tpm_limit", "tpm_limit integer"), ("principal_id", "principal_id text")):
        if kcols and column not in kcols:
            conn.execute(f"alter table virtual_keys add column {ddl}")
    scols = {r["name"] for r in conn.execute("pragma table_info(spend_logs)")}
    if scols and "principal_id" not in scols:  # rows written before this have no person; they count toward nobody's personal limit
        conn.execute("alter table spend_logs add column principal_id text")
    pcols = {r["name"] for r in conn.execute("pragma table_info(chat_messages)")}
    for column, ddl in (("panel", "panel integer not null default 0"), ("tool_calls", "tool_calls text"), ("tool_call_id", "tool_call_id text")):
        if pcols and column not in pcols:
            conn.execute(f"alter table chat_messages add column {ddl}")
    ccols = {r["name"] for r in conn.execute("pragma table_info(conversations)")}
    if ccols:
        if "config" not in ccols:
            conn.execute("alter table conversations add column config text not null default '{}'")
        if "owner" not in ccols:
            conn.execute("alter table conversations add column owner text")
        if "system_prompt" in ccols:
            _fold_legacy_conversations(conn)
    conn.commit()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def new_id() -> str:
    return uuid.uuid4().hex[:12]


# ---------- key/value settings ----------

def get_kv(key: str) -> str | None:
    with _connect() as c:
        r = c.execute("select value from kv where key = ?", (key,)).fetchone()
    return r["value"] if r else None


def set_kv(key: str, value: str | None) -> None:
    with _connect() as c:
        if value is None:
            c.execute("delete from kv where key = ?", (key,))
        else:
            c.execute("insert into kv (key, value) values (?, ?) on conflict(key) do update set value = excluded.value", (key, value))


# ---------- secret encryption ----------

SECRET_KEY_PATH = DB_PATH.parent / "ai" / "secret.key"
_ENC = "enc:v1:"


def _fernet() -> Fernet:
    SECRET_KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(SECRET_KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "wb") as f:
            f.write(Fernet.generate_key())
    for _ in range(50):  # a process that lost the race above may see the file before its owner has written the key
        material = SECRET_KEY_PATH.read_bytes().strip()
        if material:
            break
        time.sleep(0.1)
    return Fernet(material)


def _seal(values: dict[str, str]) -> str:
    return _ENC + _fernet().encrypt(json.dumps(values).encode()).decode()


def _unseal(blob: str | None) -> dict[str, str]:
    if not blob:
        return {}
    if not blob.startswith(_ENC):
        return json.loads(blob)
    return json.loads(_fernet().decrypt(blob[len(_ENC):].encode()))


# ---------- providers ----------

def _provider_row(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["config"] = json.loads(d["config"])
    d["secrets"] = _unseal(d["secrets"])
    d["enabled"] = bool(d["enabled"])
    return d


def list_providers() -> list[dict[str, Any]]:
    """Connections with their decrypted secrets. Callers must mask `secrets` before it leaves the server."""
    with _connect() as c:
        return [_provider_row(r) for r in c.execute("select * from providers order by created_at, name").fetchall()]


def get_provider(provider_id: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from providers where id = ?", (provider_id,)).fetchone()
    return _provider_row(r) if r else None


def create_provider(*, name: str, kind: str, config: dict[str, Any], secrets: dict[str, str]) -> dict[str, Any]:
    pid = new_id()
    with _connect() as c:
        c.execute("insert into providers (id, name, kind, config, secrets, enabled, created_at) values (?,?,?,?,?,1,?)",
                  (pid, name, kind, json.dumps(config), _seal(secrets), now_iso()))
    return get_provider(pid)  # type: ignore[return-value]


def update_provider(provider_id: str, *, name: str | None = None, config: dict[str, Any] | None = None, secrets: dict[str, str] | None = None,
                    enabled: bool | None = None) -> dict[str, Any] | None:
    sets: list[str] = []
    args: list[Any] = []
    for column, value in (("name", name), ("config", None if config is None else json.dumps(config)),
                          ("secrets", None if secrets is None else _seal(secrets)), ("enabled", None if enabled is None else int(enabled))):
        if value is not None:
            sets.append(f"{column} = ?")
            args.append(value)
    if sets:
        with _connect() as c:
            if c.execute(f"update providers set {', '.join(sets)} where id = ?", [*args, provider_id]).rowcount == 0:
                return None
    return get_provider(provider_id)


def delete_provider(provider_id: str) -> bool:
    with _connect() as c:
        return c.execute("delete from providers where id = ?", (provider_id,)).rowcount > 0


# ---------- models ----------

_MODEL_JSON = {"tags": {}, "rate_limits": {}, "fallbacks": []}


def _model_row(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["enabled"] = bool(d["enabled"])
    d["provider_enabled"] = bool(d["provider_enabled"])
    for k in _MODEL_JSON:
        d[k] = json.loads(d[k]) if d[k] else _MODEL_JSON[k]
    d["updated_at"] = d["updated_at"] or d["created_at"]
    return d


def list_models() -> list[dict[str, Any]]:
    with _connect() as c:
        rows = c.execute(
            "select m.*, p.name provider_name, p.kind provider_kind, p.enabled provider_enabled from models m join providers p on p.id = m.provider_id "
            "order by m.created_at, m.alias").fetchall()
    return [_model_row(r) for r in rows]


def get_model(model_id: str) -> dict[str, Any] | None:
    return next((m for m in list_models() if m["id"] == model_id), None)


def get_rate_limits(alias: str) -> dict[str, Any]:
    """{"endpoint": {rpm, tpm}, "default_user": {rpm, tpm}, "users": {owner: {rpm, tpm}}} for an endpoint, empty when none are set."""
    with _connect() as c:
        r = c.execute("select rate_limits from models where alias = ?", (alias,)).fetchone()
    return json.loads(r["rate_limits"]) if r and r["rate_limits"] else {}


def get_model_by_alias(alias: str) -> dict[str, Any] | None:
    return next((m for m in list_models() if m["alias"] == alias), None)


def create_model(*, alias: str, provider_id: str, upstream: str, kind: str = "chat", base_model: str | None = None,
                 input_cost_per_token: float | None = None, output_cost_per_token: float | None = None, created_by: str | None = None) -> dict[str, Any]:
    mid, now = new_id(), now_iso()
    with _connect() as c:
        c.execute("insert into models (id, alias, provider_id, upstream, kind, base_model, input_cost_per_token, output_cost_per_token, enabled, created_at, "
                  "created_by, updated_at) values (?,?,?,?,?,?,?,?,1,?,?,?)",
                  (mid, alias, provider_id, upstream, kind, base_model, input_cost_per_token, output_cost_per_token, now, created_by, now))
    return get_model(mid)  # type: ignore[return-value]


_MODEL_FIELDS = {"alias", "enabled", "base_model", "input_cost_per_token", "output_cost_per_token", "description", "tags", "rate_limits", "fallbacks",
                 "num_retries", "timeout_s"}


def update_model(model_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
    keys = [k for k in fields if k in _MODEL_FIELDS]
    if keys:
        def value(k: str) -> Any:
            v = fields[k]
            return int(v) if k == "enabled" else json.dumps(v) if k in _MODEL_JSON else v

        with _connect() as c:
            sql = f"update models set {', '.join(f'{k} = ?' for k in keys)}, updated_at = ? where id = ?"
            if c.execute(sql, [value(k) for k in keys] + [now_iso(), model_id]).rowcount == 0:
                return None
    return get_model(model_id)


def delete_model(model_id: str) -> bool:
    with _connect() as c:
        return c.execute("delete from models where id = ?", (model_id,)).rowcount > 0


# ---------- routing and alias references ----------

def get_routing() -> dict[str, Any]:
    raw = get_kv("routing")
    return json.loads(raw) if raw else {}


def set_routing(routing: dict[str, Any]) -> None:
    set_kv("routing", json.dumps(routing))


def rename_alias_refs(old: str, new: str) -> None:
    """A model alias was renamed: follow it in the default, the routes, virtual-key allow-lists and saved playground chats."""
    if get_kv("default_model") == old:
        set_kv("default_model", new)
    routing = get_routing()
    for route in routing.values():
        for step in route["steps"]:
            for member in step:
                if member["model"] == old:
                    member["model"] = new
    set_routing(routing)
    with _connect() as c:
        for r in c.execute("select id, fallbacks from models").fetchall():
            chain = json.loads(r["fallbacks"])
            if old in chain:
                c.execute("update models set fallbacks = ? where id = ?", (json.dumps([new if m == old else m for m in chain]), r["id"]))
        for table in ("virtual_keys", "conversations"):
            for r in c.execute(f"select id, models from {table}").fetchall():
                models = json.loads(r["models"])
                if old in models:
                    c.execute(f"update {table} set models = ? where id = ?", (json.dumps([new if m == old else m for m in models]), r["id"]))


def drop_alias_refs(alias: str) -> None:
    """A model was removed: take it out of the default and every route. Empty steps disappear."""
    if get_kv("default_model") == alias:
        set_kv("default_model", None)
    routing = get_routing()
    for route in routing.values():
        route["steps"] = [s for s in ([m for m in step if m["model"] != alias] for step in route["steps"]) if s]
    set_routing(routing)
    with _connect() as c:
        for r in c.execute("select id, fallbacks from models").fetchall():
            chain = json.loads(r["fallbacks"])
            if alias in chain:
                c.execute("update models set fallbacks = ? where id = ?", (json.dumps([m for m in chain if m != alias]), r["id"]))


# ---------- virtual keys ----------

def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _key_row(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["models"] = json.loads(d["models"])
    d.pop("key_hash", None)
    return d


def _new_key() -> str:
    return "sk-lh-" + secrets.token_urlsafe(24)


def create_virtual_key(*, name: str, owner: str, models: list[str], max_budget: float | None, rpm_limit: int | None,
                       expires_at: str | None, tpm_limit: int | None = None, principal_id: str | None = None) -> tuple[dict[str, Any], str]:
    """Returns (row, plaintext key). The plaintext is never stored."""
    key = _new_key()
    kid = new_id()
    with _connect() as c:
        c.execute(
            "insert into virtual_keys (id, name, owner, key_hash, key_prefix, models, max_budget, rpm_limit, tpm_limit, principal_id, expires_at, created_at) "
            "values (?,?,?,?,?,?,?,?,?,?,?,?)",
            (kid, name, owner, _hash(key), key[:10] + "..." + key[-4:], json.dumps(models), max_budget, rpm_limit, tpm_limit, principal_id, expires_at, now_iso()))
    return get_virtual_key(kid), key  # type: ignore[return-value]


def rotate_virtual_key(key_id: str, expires_at: str | None) -> tuple[dict[str, Any], str] | None:
    """Replace the secret of an active key. Returns (row, plaintext key), or None when there is no such active key. The old secret stops working at once."""
    key = _new_key()
    with _connect() as c:
        if c.execute("update virtual_keys set key_hash = ?, key_prefix = ?, expires_at = ? where id = ? and revoked_at is null",
                     (_hash(key), key[:10] + "..." + key[-4:], expires_at, key_id)).rowcount == 0:
            return None
    return get_virtual_key(key_id), key  # type: ignore[return-value]


def get_virtual_key(key_id: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from virtual_keys where id = ?", (key_id,)).fetchone()
    return _key_row(r) if r else None


def find_virtual_key(key: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from virtual_keys where key_hash = ?", (_hash(key),)).fetchone()
    return _key_row(r) if r else None


def list_virtual_keys() -> list[dict[str, Any]]:
    with _connect() as c:
        rows = c.execute("select * from virtual_keys order by created_at desc").fetchall()
        spend = {r["key_id"]: r for r in c.execute(
            "select key_id, sum(cost) cost, count(*) requests, sum(total_tokens) tokens from spend_logs where key_id is not null group by key_id")}
    out = []
    for r in rows:
        d = _key_row(r)
        s = spend.get(d["id"])
        d.update(spend=round(s["cost"], 6) if s else 0.0, requests=s["requests"] if s else 0, tokens=s["tokens"] if s else 0)
        out.append(d)
    return out


def update_virtual_key(key_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
    sets, args = [], []
    for k in ("name", "max_budget", "rpm_limit", "tpm_limit", "expires_at"):
        if k in fields:
            sets.append(f"{k} = ?")
            args.append(fields[k])
    if "models" in fields:
        sets.append("models = ?")
        args.append(json.dumps(fields["models"]))
    if sets:
        with _connect() as c:
            if c.execute(f"update virtual_keys set {', '.join(sets)} where id = ?", [*args, key_id]).rowcount == 0:
                return None
    return get_virtual_key(key_id)


def revoke_virtual_key(key_id: str) -> bool:
    with _connect() as c:
        return c.execute("update virtual_keys set revoked_at = ? where id = ? and revoked_at is null", (now_iso(), key_id)).rowcount > 0


def key_spend(key_id: str) -> float:
    with _connect() as c:
        return c.execute("select coalesce(sum(cost), 0) from spend_logs where key_id = ?", (key_id,)).fetchone()[0]


# ---------- spend logs ----------

def add_spend(*, request_id: str | None, model: str, provider: str | None, key_id: str | None, key_name: str, source: str | None,
              status: str, prompt_tokens: int, completion_tokens: int, total_tokens: int, cost: float, latency_ms: int | None,
              error: str | None, ts: str | None = None, principal_id: str | None = None) -> None:
    """One request log row. `principal_id` is the person the call belongs to (a virtual key's user, or the signed-in person behind a call of the app); None when unknown."""
    with _connect() as c:
        c.execute(
            "insert into spend_logs (request_id, ts, model, provider, key_id, key_name, source, status, prompt_tokens, completion_tokens, "
            "total_tokens, cost, latency_ms, error, principal_id) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (request_id, ts or now_iso(), model, provider, key_id, key_name, source, status, prompt_tokens, completion_tokens,
             total_tokens, cost, latency_ms, error, principal_id))


def principal_spend(principal_id: str, day: str) -> float:
    """Cost of the calls that belong to this person on the UTC `day` ("YYYY-MM-DD"). Rows without a person (older ones, calls whose person is unknown) count for nobody."""
    with _connect() as c:
        return c.execute("select coalesce(sum(cost), 0) from spend_logs where principal_id = ? and ts >= ? and ts < ?",
                         (principal_id, day, (datetime.fromisoformat(day) + timedelta(days=1)).strftime("%Y-%m-%d"))).fetchone()[0]


def usage_summary(days: int) -> dict[str, Any]:
    since = (datetime.now(timezone.utc) - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    where = "where substr(ts,1,10) >= ?"
    with _connect() as c:
        totals = c.execute(
            f"select count(*) requests, coalesce(sum(cost),0) cost, coalesce(sum(prompt_tokens),0) prompt_tokens, "
            f"coalesce(sum(completion_tokens),0) completion_tokens, coalesce(sum(total_tokens),0) total_tokens, "
            f"coalesce(sum(status != 'success'),0) errors, avg(latency_ms) avg_latency_ms from spend_logs {where}", (since,)).fetchone()
        by_day = c.execute(
            f"select substr(ts,1,10) day, model, count(*) requests, sum(total_tokens) tokens, sum(cost) cost from spend_logs {where} "
            "group by day, model order by day", (since,)).fetchall()
        by_model = c.execute(
            f"select model, count(*) requests, sum(prompt_tokens) prompt_tokens, sum(completion_tokens) completion_tokens, "
            f"sum(total_tokens) tokens, sum(cost) cost, avg(latency_ms) avg_latency_ms, coalesce(sum(status != 'success'),0) errors "
            f"from spend_logs {where} group by model order by requests desc", (since,)).fetchall()
        by_key = c.execute(
            f"select key_name, count(*) requests, sum(total_tokens) tokens, sum(cost) cost from spend_logs {where} "
            "group by key_name order by requests desc", (since,)).fetchall()
        by_source = c.execute(
            f"select coalesce(source,'api') source, count(*) requests, sum(total_tokens) tokens, sum(cost) cost from spend_logs {where} "
            "group by 1 order by requests desc", (since,)).fetchall()
    return {"since": since, "totals": dict(totals), "by_day": [dict(r) for r in by_day], "by_model": [dict(r) for r in by_model],
            "by_key": [dict(r) for r in by_key], "by_source": [dict(r) for r in by_source]}


def daily_totals(days: int) -> dict[str, dict[str, float]]:
    """{UTC day: {cost, tokens}} of the request log for the last `days` days including today (quotas and the usage charts)."""
    since = (datetime.now(timezone.utc) - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    with _connect() as c:
        rows = c.execute("select substr(ts,1,10) day, coalesce(sum(cost),0) cost, coalesce(sum(total_tokens),0) tokens from spend_logs where substr(ts,1,10) >= ? group by day", (since,)).fetchall()
    return {r["day"]: {"cost": r["cost"], "tokens": r["tokens"]} for r in rows}


def _since_iso(seconds: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat(timespec="milliseconds")


def query_spend(*, model: str | None = None, status: str | None = None, key_name: str | None = None, source: str | None = None,
                hours: float | None = None, limit: int = 50, offset: int = 0, before: int | None = None) -> dict[str, Any]:
    """Request log rows, newest first, with optional filters. Returns {items, total} where total ignores limit, offset and `before` (the id of the last row already seen:
    only older rows follow, so a row logged meanwhile never shifts a page)."""
    where, args = [], []
    for column, value in (("model", model), ("status", status), ("key_name", key_name), ("coalesce(source, 'api')", source)):
        if value:
            where.append(f"{column} = ?")
            args.append(value)
    if hours:
        where.append("ts >= ?")
        args.append(_since_iso(hours * 3600))
    clause = f"where {' and '.join(where)}" if where else ""
    with _connect() as c:
        total = c.execute(f"select count(*) from spend_logs {clause}", args).fetchone()[0]
        page_clause = f"{clause} and id < ?" if clause and before is not None else "where id < ?" if before is not None else clause
        rows = c.execute(f"select * from spend_logs {page_clause} order by id desc limit ? offset ?", [*args, *([before] if before is not None else []), limit, offset]).fetchall()
    return {"items": [dict(r) for r in rows], "total": total}


def log_filters(model: str | None) -> dict[str, list[str]]:
    """Distinct values the request log can be filtered by (keys and sources that have called `model`, or any model)."""
    where, args = ("where model = ?", [model]) if model else ("", [])
    with _connect() as c:
        keys = [r[0] for r in c.execute(f"select distinct key_name from spend_logs {where} order by 1", args)]
        sources = [r[0] for r in c.execute(f"select distinct coalesce(source, 'api') from spend_logs {where} order by 1", args)]
    return {"keys": keys, "sources": sources}


def model_tokens_7d() -> dict[str, dict[str, Any]]:
    """Tokens and requests per model over the last seven days, for the endpoints list."""
    with _connect() as c:
        rows = c.execute("select model, count(*) requests, coalesce(sum(total_tokens), 0) tokens from spend_logs where ts >= ? and status = 'success' group by model",
                         (_since_iso(7 * 86400),)).fetchall()
    return {r["model"]: {"requests": r["requests"], "tokens": r["tokens"]} for r in rows}


def endpoint_metrics(model: str, hours: float, buckets: int) -> dict[str, Any]:
    """Time series and totals for one endpoint over the last `hours`, split into `buckets` equal slices."""
    now = datetime.now(timezone.utc)
    start = now - timedelta(hours=hours)
    with _connect() as c:
        rows = c.execute("select ts, status, error, prompt_tokens, completion_tokens, total_tokens, cost, latency_ms from spend_logs "
                         "where model = ? and ts >= ? order by ts", (model, start.isoformat(timespec="milliseconds"))).fetchall()
    width = (hours * 3600) / buckets
    series = [{"t": (start + timedelta(seconds=i * width)).isoformat(timespec="seconds"), "requests": 0, "errors": 0, "throttled": 0, "prompt_tokens": 0,
               "completion_tokens": 0, "cost": 0.0, "latencies": []} for i in range(buckets)]
    latencies: list[int] = []
    totals = {"requests": 0, "errors": 0, "throttled": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "cost": 0.0}
    for r in rows:
        idx = min(buckets - 1, max(0, int((datetime.fromisoformat(r["ts"]) - start).total_seconds() / width)))
        b = series[idx]
        throttled = (r["error"] or "").startswith("Rate limit exceeded")
        b["requests"] += 1
        totals["requests"] += 1
        if r["status"] != "success":
            b["errors"] += 1
            totals["errors"] += 1
            if throttled:
                b["throttled"] += 1
                totals["throttled"] += 1
        for k in ("prompt_tokens", "completion_tokens", "cost"):
            b[k] += r[k]
            totals[k] += r[k]
        totals["total_tokens"] += r["total_tokens"]
        if r["status"] == "success" and r["latency_ms"] is not None:
            b["latencies"].append(r["latency_ms"])
            latencies.append(r["latency_ms"])

    def pct(values: list[int], q: float) -> int | None:
        if not values:
            return None
        values = sorted(values)
        return values[min(len(values) - 1, int(q * len(values)))]

    for b in series:
        lat = b.pop("latencies")
        b["avg_latency_ms"] = round(sum(lat) / len(lat)) if lat else None
        b["p95_latency_ms"] = pct(lat, 0.95)
        b["cost"] = round(b["cost"], 6)
    totals["cost"] = round(totals["cost"], 6)
    return {"since": start.isoformat(timespec="seconds"), "hours": hours, "series": series, "totals": totals,
            "latency": {"avg": round(sum(latencies) / len(latencies)) if latencies else None, "p50": pct(latencies, 0.5), "p95": pct(latencies, 0.95)}}


def window_usage(*, model: str | None = None, owner: str | None = None, key_id: str | None = None, seconds: float = 60) -> dict[str, int]:
    """Requests that reached the model and tokens it used in the last `seconds`, optionally limited to one endpoint, one key or one key owner.
    Requests turned away by a rate limit, a quota or the model allow-list never reached the model and are not counted."""
    where = ["ts >= ?", "coalesce(error, '') not like 'Rate limit exceeded%'", "coalesce(error, '') not like 'Key is not allowed%'", "coalesce(error, '') not like 'Not permitted%'",
             "coalesce(error, '') not like 'Quota exceeded%'"]
    args: list[Any] = [_since_iso(seconds)]
    if model:
        where.append("model = ?")
        args.append(model)
    if key_id:
        where.append("key_id = ?")
        args.append(key_id)
    if owner:
        where.append("key_id in (select id from virtual_keys where owner = ?)")
        args.append(owner)
    with _connect() as c:
        r = c.execute(f"select count(*) requests, coalesce(sum(total_tokens), 0) tokens from spend_logs where {' and '.join(where)}", args).fetchone()
    return {"requests": r["requests"], "tokens": r["tokens"]}


# ---------- playground conversations ----------
# A conversation is one Playground session: one or more side-by-side panels. `models` lists each panel's model (so alias renames can follow it)
# and `config` holds the rest of every panel's setup. Messages belong to a panel and a turn (one turn per send).

def _sealing() -> Any:
    from app.stores import sealing  # lazy: the LiteLLM proxy process imports this module and never touches conversation content
    return sealing


def _subject_of(owner: str | None) -> str:
    """The sealing subject of a conversation: its owner; conversations saved before ownership was recorded belong to the workspace owner."""
    from app import aiprotect as ap
    from app.stores import settings as settings_store
    if owner is None:
        try:
            owner = settings_store.owner()["id"]
        except settings_store.StoreError:
            return ap.WORKSPACE_SUBJECT
    return ap.user_subject(owner)


def _conversation_subject(c: sqlite3.Connection, conv_id: str) -> str:
    r = c.execute("select owner from conversations where id = ?", (conv_id,)).fetchone()
    return _subject_of(r["owner"]) if r else _subject_of(None)


def _conv_row(r: sqlite3.Row) -> dict[str, Any]:
    """A conversation with its title and config opened (raises `Locked` / `Erased` for sealed content the caller may not read)."""
    s, d = _sealing(), dict(r)
    subject = _subject_of(d["owner"])
    d["models"] = json.loads(d["models"])
    d["title"] = s.open_text(d["title"], subject, "conversations.title")
    d["config"] = s.open_json(d["config"], subject, "conversations.config") or {}
    return d


def create_conversation(*, owner: str, title: str, models: list[str], config: dict[str, Any]) -> dict[str, Any]:
    """`owner` is the principal id of the person who started it; conversations saved before ownership was recorded have none."""
    s, subject = _sealing(), _subject_of(owner)
    cid, now = new_id(), now_iso()
    with _connect() as c:
        c.execute("insert into conversations (id, title, models, config, created_at, updated_at, owner) values (?,?,?,?,?,?,?)",
                  (cid, s.seal_text(title, subject, "conversations.title"), json.dumps(models), s.seal_json(config, subject, "conversations.config"), now, now, owner))
    return {"id": cid, "title": title, "models": models, "config": config, "created_at": now, "updated_at": now, "owner": owner}  # what was just written: nothing to open


def get_conversation(conv_id: str, *, reveal: bool = True) -> dict[str, Any] | None:
    """The conversation. With `reveal=False` only its metadata is read (id, models, owner, times: for ownership checks); title and config are not opened."""
    with _connect() as c:
        r = c.execute("select * from conversations where id = ?", (conv_id,)).fetchone()
    if r is None:
        return None
    if reveal:
        return _conv_row(r)
    return {**dict(r), "models": json.loads(r["models"]), "title": _sealing().LOCKED_TITLE, "config": {}}


def list_conversations(owner_id: str | None, include_unowned: bool, limit: int = 500, after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """The newest `limit` conversations of one person (those saved before ownership was recorded too, when `include_unowned`), newest first by (updated_at, id), with the
    title; config is not opened. `after` is a keyset resume clause (app.pagination.sql_after over updated_at, id). Other people's conversations are never read, let alone
    opened. A title the caller cannot read becomes a placeholder, never an error."""
    s, titles = _sealing(), _sealing().TitleCache()
    resume = f" and {after[0]}" if after is not None and after[0] else ""
    with _connect() as c:
        rows = c.execute(f"select * from conversations where (owner = ? or (? and owner is null)){resume} order by updated_at desc, id desc limit ?",
                         (owner_id, include_unowned, *(after[1] if resume else ()), max(1, limit))).fetchall()
    return [{**{k: v for k, v in dict(r).items() if k != "config"}, "models": json.loads(r["models"]),
             "title": titles.get(r["title"], _subject_of(r["owner"]), "conversations.title", s.LOCKED_TITLE, s.ERASED_TITLE)} for r in rows]


def update_conversation(conv_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
    if not any(k in fields for k in ("title", "models", "config")):
        return get_conversation(conv_id)
    s = _sealing()
    with _connect() as c:
        if c.execute("select 1 from conversations where id = ?", (conv_id,)).fetchone() is None:
            return None
        subject = _conversation_subject(c, conv_id)
        sets, args = [], []
        if "title" in fields:
            sets.append("title = ?")
            args.append(s.seal_text(fields["title"], subject, "conversations.title"))
        if "models" in fields:
            sets.append("models = ?")
            args.append(json.dumps(fields["models"]))
        if "config" in fields:
            sets.append("config = ?")
            args.append(s.seal_json(fields["config"], subject, "conversations.config"))
        c.execute(f"update conversations set {', '.join(sets)} where id = ?", [*args, conv_id])
    return get_conversation(conv_id)


def delete_conversation(conv_id: str) -> bool:
    with _connect() as c:
        return c.execute("delete from conversations where id = ?", (conv_id,)).rowcount > 0


def count_expired_conversations(cutoff: str) -> int:
    """Playground conversations last changed before `cutoff` (ISO time): the retention purge dry run."""
    with _connect() as c:
        return c.execute("select count(*) from conversations where updated_at < ?", (cutoff,)).fetchone()[0]


def delete_expired_conversations(cutoff: str, limit: int) -> int:
    """Delete up to `limit` Playground conversations with their messages, oldest first, in one transaction. Returns how many went."""
    with _connect() as c:
        ids = [r["id"] for r in c.execute("select id from conversations where updated_at < ? order by updated_at limit ?", (cutoff, limit))]
        if ids:
            marks = ",".join("?" * len(ids))
            c.execute(f"delete from chat_messages where conversation_id in ({marks})", ids)
            c.execute(f"delete from conversations where id in ({marks})", ids)
    return len(ids)


def _message_row(r: sqlite3.Row, subject: str) -> dict[str, Any]:
    s, d = _sealing(), dict(r)
    d["content"] = s.open_text(d["content"], subject, "chat_messages.content")
    d["usage"] = json.loads(d["usage"]) if d["usage"] else None
    d["tool_calls"] = s.open_json(d["tool_calls"], subject, "chat_messages.tool_calls")
    return d


def conversation_messages(conv_id: str) -> list[dict[str, Any]]:
    with _connect() as c:
        subject = _conversation_subject(c, conv_id)
        rows = c.execute("select * from chat_messages where conversation_id = ? order by turn, rowid", (conv_id,)).fetchall()
    return [_message_row(r, subject) for r in rows]


def next_turn(conv_id: str) -> int:
    with _connect() as c:
        return c.execute("select coalesce(max(turn), 0) + 1 from chat_messages where conversation_id = ?", (conv_id,)).fetchone()[0]


def add_chat_message(*, conversation_id: str, turn: int, panel: int, role: str, content: str, model: str | None = None, usage: dict[str, Any] | None = None,
                     error: str | None = None, tool_calls: list[dict[str, Any]] | None = None, tool_call_id: str | None = None) -> dict[str, Any]:
    s, now, mid = _sealing(), now_iso(), new_id()
    with _connect() as c:
        subject = _conversation_subject(c, conversation_id)
        c.execute("insert into chat_messages (id, conversation_id, turn, panel, role, content, model, usage, error, tool_calls, tool_call_id, created_at) "
                  "values (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (mid, conversation_id, turn, panel, role, s.seal_text(content, subject, "chat_messages.content"), model, json.dumps(usage) if usage else None, error,
                   s.seal_json(tool_calls or None, subject, "chat_messages.tool_calls"), tool_call_id, now))
        c.execute("update conversations set updated_at = ? where id = ?", (now, conversation_id))
        return _message_row(c.execute("select * from chat_messages where id = ?", (mid,)).fetchone(), subject)


def clear_panel_messages(conv_id: str, panel: int) -> None:
    with _connect() as c:
        c.execute("delete from chat_messages where conversation_id = ? and panel = ?", (conv_id, panel))


def remove_panel_messages(conv_id: str, panel: int) -> None:
    """Delete a panel's messages and shift the panels after it down by one."""
    with _connect() as c:
        c.execute("delete from chat_messages where conversation_id = ? and panel = ?", (conv_id, panel))
        c.execute("update chat_messages set panel = panel - 1 where conversation_id = ? and panel > ?", (conv_id, panel))
