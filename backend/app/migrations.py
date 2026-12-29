# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Startup data migrations. Every step is idempotent: once it has run, a later start finds nothing left to change.

The data assistant was renamed to `app.brand.AI_NAME`. This module carries existing workspaces over: it renames the
assistant's SQLite file and rewrites the stored asset types, permission kinds, audit rows, routing, agent tool
references and history sources that carried the previous name. The previous name is assembled from two pieces on purpose,
so that no other file in the code base has to spell it.

Query history rows recorded under the placeholder user `me` (before statements were attributed to a real person) are handed to the workspace owner.

The workspace setting `workspace_items_visibility` is written down as `private` for a workspace that never stored it, with one audit row; the Shared folder gets its
access list, and the roots, the Drafts folder and dashboards get the creators that can still be recovered (`auth/workspace_visibility.py`).

A Delta table that carries a `<column>_not_null` CHECK made by the old Columns tab (it could not set the flag) has it turned into the column's real NOT NULL, one commit per column
(`lake/delta.py`, `migrate_emulated_not_null`); a column that holds a null keeps its CHECK.
"""
import json
import logging
import sqlite3
from pathlib import Path
from typing import Any, Callable

from app.brand import AI_NAME, AI_SLUG
from app.paths import data_dir
from app.stores import settings as settings_store

log = logging.getLogger(__name__)

_OLD_SLUG = "".join(("gen", "ie"))
_OLD_NAME = _OLD_SLUG.capitalize()
_OLD_FEEDBACK_AREA = f"{_OLD_NAME} Agents"


def run() -> None:
    root = data_dir()
    _rename_store_file(root)
    _on_db(root / "settings.sqlite", _settings)
    _on_db(root / "history.sqlite", _history)
    _on_db(root / "ai.sqlite", _ai)
    _on_db(root / "discover.sqlite", _discover)
    _on_db(root / "ml.sqlite", _ml)
    _on_db(root / "apps.sqlite", _apps)
    _on_db(data_dir("agents") / "agents.sqlite", _agents)
    from app.auth import workspace_visibility  # local: it reads stores that import this package's siblings
    workspace_visibility.migrate()
    from app.stores import creators  # local: it reads every store that registered a kind in it
    creators.adopt()
    from app.auth import data_access_admin  # local: it reads the catalog and ML stores
    from app.paths import duckdb_file
    data_access_admin.seed_at_startup(duckdb_file().stem)  # the workspace catalog is named after the warehouse file
    from app.lake import delta as lake_delta  # local: it imports the engines
    lake_delta.migrate_emulated_not_null()


# ---------- the assistant's own store ----------

def _has_spaces(path: Path) -> bool:
    conn = sqlite3.connect(path)
    try:
        return bool(conn.execute("select count(*) from spaces").fetchone()[0])
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def _rename_store_file(root: Path) -> None:
    src, dst = root / f"{_OLD_SLUG}.sqlite", root / f"{AI_SLUG}.sqlite"
    if not src.exists():
        return
    if dst.exists():
        if _has_spaces(dst):
            log.warning("%s and %s both hold data; leaving both untouched", src.name, dst.name)
            return
        for suffix in ("", "-wal", "-shm"):
            Path(f"{dst}{suffix}").unlink(missing_ok=True)
    conn = sqlite3.connect(src)
    try:
        conn.execute("pragma wal_checkpoint(truncate)")
    finally:
        conn.close()
    for suffix in ("", "-wal", "-shm"):
        part = Path(f"{src}{suffix}")
        if part.exists():
            part.rename(Path(f"{dst}{suffix}"))
    log.info("Renamed %s to %s", src.name, dst.name)


# ---------- helpers ----------

def _on_db(path: Path, step: Callable[[sqlite3.Connection], None]) -> None:
    if not path.exists():
        return
    conn = sqlite3.connect(path, timeout=30)
    try:
        step(conn)
        conn.commit()
    finally:
        conn.close()


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f'pragma table_info("{table}")')}


def _set(conn: sqlite3.Connection, table: str, column: str, old: str, new: str, where: str = "1", params: tuple[Any, ...] = ()) -> None:
    """Replace the whole value `old` with `new` in `table.column`. A table or column that does not exist is skipped."""
    if column in _columns(conn, table):
        conn.execute(f'update or replace "{table}" set "{column}" = ? where "{column}" = ? and {where}', (new, old, *params))


def _prefix(conn: sqlite3.Connection, table: str, column: str, old: str, new: str, where: str = "1", params: tuple[Any, ...] = ()) -> None:
    """Swap the leading `old` of every value in `table.column` for `new`."""
    if column in _columns(conn, table):
        conn.execute(f'update or replace "{table}" set "{column}" = ? || substr("{column}", ?) '
                     f'where substr("{column}", 1, ?) = ? and {where}', (new, len(old) + 1, len(old), old, *params))


# ---------- per-database steps ----------

def _settings(conn: sqlite3.Connection) -> None:
    _prefix(conn, "audit", "action", f"{_OLD_SLUG}.", f"{AI_SLUG}.")
    _set(conn, "audit", "target_type", f"{_OLD_SLUG}_space", f"{AI_SLUG}_space")
    _set(conn, "audit", "target_id", _OLD_SLUG, AI_SLUG, "target_type = 'ai_route'")
    _set(conn, "audit", "target_name", _OLD_NAME, AI_NAME, "target_type = 'ai_route'")
    if "target_name" in _columns(conn, "audit"):
        conn.execute("update audit set target_name = replace(target_name, ?, ?) where target_type = ? and instr(target_name, ?) > 0",
                     (_OLD_NAME, AI_NAME, f"{AI_SLUG}_space", _OLD_NAME))
    for column in ("target_id", "target_name"):
        _set(conn, "audit", column, _OLD_FEEDBACK_AREA, AI_NAME, "target_type = 'feedback'")
    _token_policy(conn)


def _token_policy(conn: sqlite3.Connection) -> None:
    """`tokens_enabled` and `token_max_lifetime_days` moved from the per-environment workspace settings to the token policy kept with the tokens.
    The first environment to start carries its values over; the old keys are removed everywhere."""
    if "settings" not in {r[0] for r in conn.execute("select name from sqlite_master where type='table'")}:
        return
    keys = ("tokens_enabled", "token_max_lifetime_days")
    stored = {k: json.loads(v) for k, v in conn.execute(f"select key, value from settings where key in ({','.join('?' * len(keys))})", keys)}
    if stored:
        conn.commit()  # in a plain run the identity tables are this same file: release the write lock before the token store writes to it
        settings_store.import_legacy_token_settings(stored)
        conn.execute(f"delete from settings where key in ({','.join('?' * len(keys))})", keys)


def _history(conn: sqlite3.Connection) -> None:
    _set(conn, "history", "source", _OLD_NAME, AI_NAME)
    try:  # statements recorded before users were known carry the placeholder `me`: they belong to the workspace owner
        _set(conn, "history", "user", "me", settings_store.owner()["username"])
    except settings_store.StoreError:
        pass


def _ai(conn: sqlite3.Connection) -> None:
    _set(conn, "spend_logs", "source", _OLD_SLUG, AI_SLUG)
    if "value" not in _columns(conn, "kv"):
        return
    row = conn.execute("select value from kv where key = 'routing'").fetchone()
    if not row:
        return
    routing = json.loads(row[0])
    if isinstance(routing, dict) and _OLD_SLUG in routing:
        routing[AI_SLUG] = routing.pop(_OLD_SLUG)
        conn.execute("update kv set value = ? where key = 'routing'", (json.dumps(routing),))


def _discover(conn: sqlite3.Connection) -> None:
    tables = [r[0] for r in conn.execute("select name from sqlite_master where type = 'table'")]
    for table in tables:
        _prefix(conn, table, "asset_id", f"{_OLD_SLUG}:", f"{AI_SLUG}:")
    _set(conn, "assets", "type", _OLD_SLUG, AI_SLUG)
    _prefix(conn, "assets", "href", f"/{_OLD_SLUG}/", f"/{AI_SLUG}/")
    for table in ("assets", "asset_fts"):
        _prefix(conn, table, "fqn", f"{_OLD_NAME} spaces/", f"{AI_NAME} spaces/")


def _ml(conn: sqlite3.Connection) -> None:
    _set(conn, "acl", "kind", f"{_OLD_SLUG}-space", f"{AI_SLUG}-space")
    conn.execute("update acl set level='CAN_MANAGE_RUN' where kind='job' and level='CAN_RUN'")  # the Databricks name of the job level that runs and cancels


def _apps(conn: sqlite3.Connection) -> None:
    _set(conn, "app_resources", "type", f"{_OLD_SLUG}_space", f"{AI_SLUG}_space")


def _agents(conn: sqlite3.Connection) -> None:
    _set(conn, "run_steps", "tool_kind", _OLD_SLUG, AI_SLUG)
    _prefix(conn, "run_steps", "tool", f"ask_{_OLD_SLUG}", f"ask_{AI_SLUG}")
    if "config" in _columns(conn, "agent_versions"):
        for name, version, config in conn.execute("select name, version, config from agent_versions").fetchall():
            cfg = json.loads(config)
            tools = cfg.get("tools") if isinstance(cfg, dict) else None
            if isinstance(tools, dict) and _OLD_SLUG in tools:
                tools[AI_SLUG] = tools.pop(_OLD_SLUG)
                conn.execute("update agent_versions set config = ? where name = ? and version = ?", (json.dumps(cfg), name, version))
    if "allowed_tools" in _columns(conn, "skill_versions"):
        for name, version, allowed in conn.execute("select name, version, allowed_tools from skill_versions").fetchall():
            tools = json.loads(allowed)
            if isinstance(tools, list) and any(isinstance(t, str) and t.startswith(f"{_OLD_SLUG}:") for t in tools):
                swapped = [f"{AI_SLUG}:{t[len(_OLD_SLUG) + 1:]}" if isinstance(t, str) and t.startswith(f"{_OLD_SLUG}:") else t for t in tools]
                conn.execute("update skill_versions set allowed_tools = ? where name = ? and version = ?", (json.dumps(swapped), name, version))
