# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Registry of external MCP servers (SQLite, `data_dir("mcp")`). Environment values and auth secrets are Fernet-sealed with the AI gateway's key."""
import sqlite3
from typing import Any

from app.agents.db import Db, dumps, loads, new_id, now_iso
from app.stores import ai as ai_store

_SCHEMA = """
create table if not exists servers (
    id text primary key,
    name text not null unique,
    description text not null default '',
    transport text not null,
    url text,
    command text,
    args text not null default '[]',
    env text not null default '',
    auth_type text not null default 'none',
    auth_header_name text,
    auth_secret text not null default '',
    enabled integer not null default 1,
    allowed_tools text,
    tools text not null default '[]',
    status text not null default 'unknown',
    error text,
    last_checked text,
    latency_ms integer,
    created_at text not null,
    updated_at text not null
);
"""

_db = Db("mcp", "mcp.sqlite", _SCHEMA)


class Conflict(Exception):
    """A server with this name already exists."""


def _row(r: sqlite3.Row, *, secrets: bool = False) -> dict[str, Any]:
    d = dict(r)
    d["args"] = loads(d["args"], [])
    env = ai_store._unseal(d.pop("env"))
    secret = ai_store._unseal(d.pop("auth_secret")).get("value", "")
    d["env_keys"] = sorted(env)
    d["has_secret"] = bool(secret)
    d["enabled"] = bool(d["enabled"])
    d["allowed_tools"] = loads(d["allowed_tools"], None)
    d["tools"] = loads(d["tools"], [])
    if secrets:
        d["env"], d["auth_secret"] = env, secret
    return d


def list_servers(*, secrets: bool = False) -> list[dict[str, Any]]:
    with _db.connect() as c:
        return [_row(r, secrets=secrets) for r in c.execute("select * from servers order by name")]


def get_server(server_id: str, *, secrets: bool = False) -> dict[str, Any] | None:
    with _db.connect() as c:
        r = c.execute("select * from servers where id = ?", (server_id,)).fetchone()
    return _row(r, secrets=secrets) if r else None


def create_server(*, name: str, description: str, transport: str, url: str | None, command: str | None, args: list[str], env: dict[str, str],
                  auth_type: str, auth_header_name: str | None, auth_value: str, enabled: bool) -> dict[str, Any]:
    sid, now = new_id(), now_iso()
    try:
        with _db.connect() as c:
            c.execute("insert into servers (id, name, description, transport, url, command, args, env, auth_type, auth_header_name, auth_secret, enabled, created_at, updated_at)"
                      " values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (sid, name, description, transport, url, command, dumps(args), ai_store._seal(env), auth_type, auth_header_name,
                       ai_store._seal({"value": auth_value}), int(enabled), now, now))
    except sqlite3.IntegrityError as e:
        raise Conflict(f"An MCP server named '{name}' already exists") from e
    return get_server(sid) or {}


def update_server(server_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
    """`fields` may hold name, description, transport, url, command, args, auth_type, auth_header_name, enabled, allowed_tools, tools, status, error,
    last_checked, latency_ms, plus `env` and `auth_secret` already merged by the caller (plain values; sealed here)."""
    cur = get_server(server_id, secrets=True)
    if cur is None:
        return None
    merged = {**cur, **fields}
    try:
        with _db.connect() as c:
            c.execute(
                "update servers set name=?, description=?, transport=?, url=?, command=?, args=?, env=?, auth_type=?, auth_header_name=?, auth_secret=?,"
                " enabled=?, allowed_tools=?, tools=?, status=?, error=?, last_checked=?, latency_ms=?, updated_at=? where id=?",
                (merged["name"], merged["description"], merged["transport"], merged["url"], merged["command"], dumps(merged["args"]),
                 ai_store._seal(merged["env"]), merged["auth_type"], merged["auth_header_name"], ai_store._seal({"value": merged["auth_secret"]}),
                 int(merged["enabled"]), None if merged["allowed_tools"] is None else dumps(merged["allowed_tools"]), dumps(merged["tools"]),
                 merged["status"], merged["error"], merged["last_checked"], merged["latency_ms"], now_iso(), server_id))
    except sqlite3.IntegrityError as e:
        raise Conflict(f"An MCP server named '{merged['name']}' already exists") from e
    return get_server(server_id)


def delete_server(server_id: str) -> bool:
    with _db.connect() as c:
        return c.execute("delete from servers where id = ?", (server_id,)).rowcount > 0
