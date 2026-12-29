# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Single place that answers "where does this workspace keep its state, and on which ports does it listen?".

All code MUST obtain storage locations and managed-subprocess ports from here, never build paths from `backend/data` or
hard-code a port. Every environment (dev, prod, custom) is its own API process (see app/env/README.md); the launcher
starts it with these variables, so everything below resolves per environment:

    LAKEHOUSE_ENV          slug of the environment this process serves; unset means a plain single-workspace run
    LAKEHOUSE_DATA_ROOT    the environment's state directory (default: backend/data)
    LAKEHOUSE_DUCKDB_FILE  the environment's DuckDB warehouse file (default: backend/warehouse.duckdb)
    LAKEHOUSE_DBT_DIR      the environment's dbt project (default: backend/dbt_project)
    LAKEHOUSE_PORT_OFFSET  added to every managed-subprocess port (default 0, so dev keeps today's port numbers)
    LAKEHOUSE_CONTROL_DIR  control-plane state shared by every environment (default: <home>/control)
    LAKEHOUSE_HOME         base directory of the original workspace, of `envs/`, `control/` and `logs/` (default: backend/data); setting it
                           also moves the original workspace's warehouse and dbt project into it, so tests never touch real data
"""
import functools
import os
import stat
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
_HOME = os.environ.get("LAKEHOUSE_HOME")
DEFAULT_DATA_ROOT = Path(_HOME).expanduser().resolve() if _HOME else BACKEND_ROOT / "data"
# Where the original single workspace (environment `dev`) keeps its warehouse and dbt project.
HOME_DUCKDB_FILE = DEFAULT_DATA_ROOT / "warehouse.duckdb" if _HOME else BACKEND_ROOT / "warehouse.duckdb"
HOME_DBT_DIR = DEFAULT_DATA_ROOT / "dbt_project" if _HOME else BACKEND_ROOT / "dbt_project"


@functools.lru_cache(maxsize=256)
def _resolved(value: str) -> Path:
    return Path(value).expanduser().resolve()


def _path_from_env(name: str, default: Path) -> Path:
    # Resolving a path walks it component by component with a system call each; the answer for a given value of the variable does not change while the process runs, and this runs
    # several times in every request.
    value = os.environ.get(name)
    return _resolved(value) if value else default


def data_root() -> Path:
    """The active environment's state directory (not created)."""
    return _path_from_env("LAKEHOUSE_DATA_ROOT", DEFAULT_DATA_ROOT)


def _private(path: Path) -> None:
    """Make `path` owner-only (0700): state directories hold databases, keys and logs that no other local user may list or read."""
    try:
        if path.stat().st_mode & 0o077:
            path.chmod(0o700)
    except OSError:
        pass


def _owner_only_dir(path: Path) -> bool:
    """One `stat`: is `path` a directory only its owner can enter? The answer that lets the callers below skip the system calls that create it and tighten it."""
    try:
        mode = os.stat(path).st_mode
    except OSError:
        return False
    return stat.S_ISDIR(mode) and not mode & 0o077


def data_dir(*parts: str) -> Path:
    """Directory for the active environment's state, optionally joined with `parts`; created if missing. The state root and the directory are owner-only."""
    root = data_root()
    path = root.joinpath(*parts)
    if not (_owner_only_dir(path) and _owner_only_dir(root)):
        path.mkdir(parents=True, exist_ok=True)
        _private(root)
        _private(path)
    return path


def data_file(*parts: str) -> Path:
    """A file path inside the active environment's state directory; its parent directory is created (owner-only, like the state root)."""
    root = data_root()
    path = root.joinpath(*parts)
    if not (_owner_only_dir(path.parent) and _owner_only_dir(root)):
        path.parent.mkdir(parents=True, exist_ok=True)
        _private(root)
        _private(path.parent)
    return path


def duckdb_file() -> Path:
    """The DuckDB warehouse of the active environment."""
    return _path_from_env("LAKEHOUSE_DUCKDB_FILE", HOME_DUCKDB_FILE)


def dbt_dir() -> Path:
    """The dbt project of the active environment."""
    return _path_from_env("LAKEHOUSE_DBT_DIR", HOME_DBT_DIR)


def control_dir() -> Path:
    """State shared by every environment: environment definitions, identity, sessions, promotion bundles. Created if missing."""
    path = _path_from_env("LAKEHOUSE_CONTROL_DIR", DEFAULT_DATA_ROOT / "control")
    if not (_owner_only_dir(path) and _owner_only_dir(DEFAULT_DATA_ROOT)):
        path.mkdir(parents=True, exist_ok=True)
        _private(path)
        _private(DEFAULT_DATA_ROOT)  # the home of every environment's state, including data/envs/* and data/logs
    return path


def env_slug() -> str | None:
    """Slug of the environment this process serves, or None in a plain single-workspace run."""
    return os.environ.get("LAKEHOUSE_ENV") or None


def port_offset() -> int:
    return int(os.environ.get("LAKEHOUSE_PORT_OFFSET") or 0)


def port(name: str, base: int) -> int:
    """The port a managed subprocess (`name`, for log and error messages) listens on in this environment: `base` shifted by the offset."""
    value = base + port_offset()
    if not 1024 <= value <= 65535:
        raise ValueError(f"port for {name} is {value} (base {base} + offset {port_offset()}); it must be between 1024 and 65535")
    return value


def port_range(name: str, low: int, high: int) -> range:
    """`range(low, high)` shifted by the environment's port offset."""
    port(name, low)
    port(name, high - 1)
    return range(low + port_offset(), high + port_offset())


def display_path(path: Path) -> str:
    """`path` relative to the repository root when it lives inside it (how the UI always showed paths), else absolute."""
    try:
        return str(path.relative_to(BACKEND_ROOT.parent))
    except ValueError:
        return str(path)


def internal_api_url(server: tuple[str, int] | None) -> str:
    """Where processes this API starts (kernels, hosted apps) reach it: LAKEHOUSE_API_URL when set (always, under the launcher), else the
    loopback address of the port this server really listens on (`scope["server"]`). Never derived from the request's Host header, which
    the client controls and which would let the first caller choose where later users' credentials are sent."""
    configured = os.environ.get("LAKEHOUSE_API_URL")
    if configured:
        return configured.rstrip("/")
    return f"http://127.0.0.1:{server[1] if server else 8000}"
