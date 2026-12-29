# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What an environment's API process knows about the environment it serves.

The environment's settings live in the control store and are read here with a short cache, so a protection toggle or a changed
variable takes effect within about a second, without restarting the instance. Every function returns None / an empty value when
the API runs without the launcher (`app.paths.env_slug()` is None), so a plain `uvicorn app.main:app` behaves as it always did.
"""
import threading
import time
from typing import Any

from app.auth import rbac, scopes
from app.env import sqlguard
from app.paths import env_slug
from app.stores import environments as control
from app.stores import settings as settings_store

_TTL = 1.0
_lock = threading.Lock()
_cached: tuple[float, dict[str, Any]] | None = None
_cached_vars: tuple[float, dict[str, str]] | None = None


def managed() -> bool:
    return env_slug() is not None


def current() -> dict[str, Any] | None:
    """This environment's settings (the `Env` object without runtime status), or None in a plain run."""
    global _cached
    slug = env_slug()
    if slug is None:
        return None
    now = time.monotonic()
    with _lock:
        if _cached and now - _cached[0] < _TTL:
            return _cached[1]
    env = control.get_env(slug)
    with _lock:
        _cached = (now, env)
    return env


def forget() -> None:
    global _cached, _cached_vars
    with _lock:
        _cached = None
        _cached_vars = None


def injected_variables() -> dict[str, str]:
    """The environment's variables and secrets, for the processes it starts (dbt, notebook kernels, apps, job workers)."""
    global _cached_vars
    slug = env_slug()
    if slug is None:
        return {}
    now = time.monotonic()
    with _lock:
        if _cached_vars and now - _cached_vars[0] < _TTL:
            return _cached_vars[1]
    values = control.variables_for_injection(slug)
    with _lock:
        _cached_vars = (now, values)
    return values


def default_engine(registered: set[str]) -> str | None:
    """The engine this environment uses when a request names none (Settings > Environments > General): its default engine, else the
    engine of its default warehouse, provided it exists."""
    env = current()
    if env is None:
        return None
    choice = env["default_engine"]
    if choice is None and env["default_warehouse"]:
        from app.stores import compute  # local: the compute store imports the engines package, which imports this module
        wanted = env["default_warehouse"].lower()
        choice = next((w["engine"] for w in compute.list_warehouses() if wanted in (w["id"].lower(), w["name"].lower())), None)
    return choice if choice in registered else None


# ---------------------------------------------------------------- rules

def write_block_reason(what: str) -> str | None:
    """The message to show when `what` (a short label such as "dbt run") would change a read-only environment, else None."""
    env = current()
    if env and env["read_only"]:
        return (f"{env['name']} is read-only, so {what} is not allowed. "
                f"Ask an administrator to turn off read-only mode in Settings > Environments.")
    return None


def sql_block_reason(statement: str) -> str | None:
    """The message to show when `statement` would change a read-only environment, or when the API token the request was made with may only read, else None."""
    env = current()
    read_only_env = bool(env and env["read_only"])
    if not read_only_env and scopes.sql_write_allowed():
        return None
    kind = sqlguard.write_kind(statement)
    if kind is None:
        return None
    if read_only_env and env:
        return (f"{env['name']} is read-only. Only statements that read data can run here, and this one ({kind.upper()}) would change data. "
                f"Ask an administrator to turn off read-only mode in Settings > Environments.")
    return (f"This API token may only run read-only SQL, and this statement ({kind.upper()}) would change data. "
            f"Give the token the sql.write scope, or use a token that has it.")


def deploy_block_reason(what: str) -> str | None:
    env = current()
    if env and env["deploy_freeze"]:
        return f"{env['name']} is under a deploy freeze, so {what} is not allowed until an administrator lifts it in Settings > Environments."
    return None


# ---------------------------------------------------------------- who may change settings

def is_owner(principal: dict[str, Any]) -> bool:
    try:
        return settings_store.owner()["id"] == principal["id"]
    except settings_store.StoreError:
        return False


def is_settings_editor(principal: dict[str, Any], env: dict[str, Any]) -> bool:
    """False when the environment restricts its settings to named users or groups and `principal` is not among them.
    The workspace owner is always allowed, so a wrong list cannot lock everyone out."""
    editors = {e.lower() for e in env["settings_editors"]}
    if not editors or is_owner(principal):
        return True
    names = {principal["username"].lower(), *(g.lower() for g in rbac.group_names(principal["id"]))}
    return bool(editors & names)
