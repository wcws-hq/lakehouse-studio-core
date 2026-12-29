# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Access to dbt artifacts (manifest.json, run_results.json) for the dbt, catalog and lineage routers.

The manifest is re-generated with `dbt parse` when it is missing or older than any project source file or than the
environment's generated profile (so a changed target or schema suffix is reflected in relation names).
"""
import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from app.env import dbt_profile, runtime as env_runtime
from app.paths import BACKEND_ROOT, dbt_dir
from app.subprocess_env import scrubbed

ROOT = BACKEND_ROOT  # working directory of every dbt subprocess; profiles use absolute paths
DBT_DIR = dbt_dir()
TARGET = DBT_DIR / "target"
MANIFEST = TARGET / "manifest.json"
RUN_RESULTS = TARGET / "run_results.json"
DBT_BIN = Path(sys.executable).parent / "dbt"
if not DBT_BIN.exists():
    DBT_BIN = Path(shutil.which("dbt") or "dbt")

RELATIONAL = {"model", "seed", "snapshot", "source"}
GRAPH_TYPES = RELATIONAL | {"test", "exposure"}
_SOURCE_SUFFIXES = {".sql", ".yml", ".yaml", ".csv", ".md", ".py"}
_SKIP_DIRS = {"target", "logs", "dbt_packages", ".git"}

_lock = threading.Lock()
_cache: dict[str, Any] = {"mtime": None, "graph": None}


class ManifestError(Exception):
    """The manifest could not be produced; the message is dbt's own output."""


def dbt_env() -> dict[str, str]:
    """Environment of every dbt subprocess: an allowlist of this process's variables (never the server's secrets) plus the environment's variables and secrets.
    PYTHONPATH is the backend directory, so the profile can load the document function plugin (`app.docintel.sqlfuncs.dbt_plugin`)."""
    return scrubbed(env_runtime.injected_variables(), {"PYTHONUNBUFFERED": "1", "DBT_SEND_ANONYMOUS_USAGE_STATS": "False", "PYTHONPATH": str(ROOT)})


def read_json(path: Path) -> Any:
    """Read an artifact dbt may be writing right now: dbt rewrites it in place, so a half-written file is retried."""
    for attempt in range(5):
        try:
            return json.loads(path.read_text())
        except json.JSONDecodeError:
            if attempt == 4:
                raise
            time.sleep(0.2)


def _source_state() -> tuple[float, int]:
    """(newest modification time, number of files) of the project sources and the generated profile."""
    profile = dbt_profile.profiles_dir() / "profiles.yml"
    newest = profile.stat().st_mtime if profile.is_file() else 0.0
    count = 0
    for p in DBT_DIR.rglob("*"):
        if any(part in _SKIP_DIRS for part in p.relative_to(DBT_DIR).parts):
            continue
        if p.is_file() and (p.suffix in _SOURCE_SUFFIXES):
            newest = max(newest, p.stat().st_mtime)
            count += 1
    return newest, count


_declared: tuple[float, frozenset[str]] = (0.0, frozenset())  # (manifest mtime, project files the manifest was built from)


def _file_removed() -> bool:
    """True when a file the manifest was built from no longer exists: deleting or renaming a file leaves nothing newer to notice."""
    global _declared
    mtime = MANIFEST.stat().st_mtime
    if _declared[0] != mtime:
        m = read_json(MANIFEST)
        project = m["metadata"]["project_name"]
        files = {n["original_file_path"] for section in ("nodes", "sources", "macros", "docs") for n in m.get(section, {}).values()
                 if n.get("package_name") == project and n.get("original_file_path")}
        _declared = (mtime, frozenset(files))
    return any(not (DBT_DIR / f).exists() for f in _declared[1])


_FAILURE_TTL = 10.0
PARSE_TIMEOUT = 300  # seconds `dbt parse` may take before the request that needed the manifest gives up
_failed: tuple[tuple[float, int], float, str] | None = None  # (source state, when, dbt output) of the last parse that failed


def _refresh(force: bool) -> None:
    """Run `dbt parse` when forced, or when the manifest is missing or stale. The caller holds `_lock`.

    A project that does not parse is not parsed again until a file changes or a few seconds pass, because the UI polls."""
    global _failed
    state = _source_state()
    if not (force or not MANIFEST.exists() or MANIFEST.stat().st_mtime < state[0] or _file_removed()):
        return
    if _failed and _failed[0] == state and time.monotonic() - _failed[1] < _FAILURE_TTL and not force:
        raise ManifestError(_failed[2])
    argv = [str(DBT_BIN), "--no-use-colors", "--log-format", "text", "--no-version-check", "parse",
            "--project-dir", str(DBT_DIR), "--profiles-dir", str(dbt_profile.profiles_dir())]
    try:
        p = subprocess.run(argv, capture_output=True, text=True, cwd=ROOT, env=dbt_env(), timeout=PARSE_TIMEOUT)
    except subprocess.TimeoutExpired:
        _failed = (state, time.monotonic(), f"dbt parse did not finish within {PARSE_TIMEOUT // 60} minutes")
        raise ManifestError(_failed[2]) from None
    if p.returncode != 0 or not MANIFEST.exists():
        message = (p.stdout + p.stderr).strip() or "dbt parse failed"
        _failed = (state, time.monotonic(), message)
        raise ManifestError(message)
    _failed = None


def ensure_manifest() -> None:
    """Make sure manifest.json is current. Raises ManifestError with dbt's own output when the project does not parse."""
    with _lock:
        _refresh(False)


def load_graph(force: bool = False) -> "Graph":
    """Return the parsed project graph, running `dbt parse` first when needed."""
    with _lock:
        _refresh(force)
        mtime = MANIFEST.stat().st_mtime
        if _cache["mtime"] != mtime:
            _cache["graph"] = Graph(read_json(MANIFEST))
            _cache["mtime"] = mtime
        return _cache["graph"]


def load_run_results() -> dict | None:
    if not RUN_RESULTS.exists():
        return None
    return read_json(RUN_RESULTS)


def fqn_of(database: str | None, schema: str | None, name: str) -> str:
    return ".".join(x for x in (database, schema, name) if x)


class Graph:
    """Lightweight view over a dbt manifest: nodes, edges, and relation lookups."""

    def __init__(self, manifest: dict):
        self.generated_at: str = manifest.get("metadata", {}).get("generated_at", "")
        self.raw_nodes: dict[str, dict] = {}
        self.nodes: dict[str, dict] = {}
        self.edges: list[dict[str, str]] = []
        self.by_fqn: dict[str, str] = {}

        raw: dict[str, dict] = {}
        raw.update(manifest.get("nodes", {}))
        raw.update(manifest.get("sources", {}))
        raw.update(manifest.get("exposures", {}))
        for uid, n in raw.items():
            rtype = n.get("resource_type")
            if rtype not in GRAPH_TYPES:
                continue
            self.raw_nodes[uid] = n
            relational = rtype in RELATIONAL
            if rtype == "source":
                rel_name = n.get("identifier") or n["name"]
            else:
                rel_name = n.get("alias") or n["name"]
            fqn = fqn_of(n.get("database"), n.get("schema"), rel_name) if relational else None
            node = {
                "id": uid,
                "type": rtype,
                "name": n["name"],
                "fqn": fqn,
                "materialized": (n.get("config") or {}).get("materialized") if rtype in {"model", "snapshot"} else None,
                "description": n.get("description") or "",
                "path": n.get("original_file_path"),
                "tags": n.get("tags") or [],
            }
            if rtype == "test":
                node["test_name"] = (n.get("test_metadata") or {}).get("name") or n["name"]
                node["column"] = n.get("column_name")
                node["severity"] = (n.get("config") or {}).get("severity", "error")
            self.nodes[uid] = node
            if fqn and (fqn not in self.by_fqn or rtype != "source"):
                self.by_fqn[fqn] = uid  # a producer (seed/model/snapshot) wins over a source reading the same relation

        for uid, n in self.raw_nodes.items():
            for dep in (n.get("depends_on") or {}).get("nodes", []):
                if dep in self.nodes:
                    self.edges.append({"source": dep, "target": uid})

        # A source declared on a relation that a seed/model/snapshot builds is the same table: link producer -> source.
        self.same_relation: dict[str, list[str]] = {}
        for uid, node in self.nodes.items():
            if node["type"] == "source" and node["fqn"]:
                producer = self.by_fqn.get(node["fqn"])
                if producer and producer != uid:
                    self.edges.append({"source": producer, "target": uid, "inferred": True})
                    self.same_relation.setdefault(producer, []).append(uid)

        self._up: dict[str, list[str]] = {}
        self._down: dict[str, list[str]] = {}
        for e in self.edges:
            self._up.setdefault(e["target"], []).append(e["source"])
            self._down.setdefault(e["source"], []).append(e["target"])

    def reach(self, uid: str, upstream: bool) -> dict[str, int]:
        """Transitive ancestors (or descendants) of uid mapped to their distance."""
        adj = self._up if upstream else self._down
        seen: dict[str, int] = {}
        frontier = [uid]
        dist = 0
        while frontier:
            dist += 1
            nxt = []
            for cur in frontier:
                for o in adj.get(cur, []):
                    if o not in seen and o != uid:
                        seen[o] = dist
                        nxt.append(o)
            frontier = nxt
        return seen

    def tests_for(self, uid: str) -> list[str]:
        """Tests on this relation, including tests declared on a source that reads the same relation."""
        out = []
        for u in [uid, *self.same_relation.get(uid, [])]:
            out += [t for t in self._down.get(u, []) if self.nodes[t]["type"] == "test"]
        return out

    def columns_of(self, uid: str) -> dict[str, dict]:
        return self.raw_nodes[uid].get("columns") or {}

    def raw_code(self, uid: str) -> str | None:
        return self.raw_nodes[uid].get("raw_code") or None

    def compiled_code(self, uid: str) -> str | None:
        return self.raw_nodes[uid].get("compiled_code") or None


def result_time(result: dict) -> str:
    times = [t.get("completed_at") for t in result.get("timing", []) if t.get("completed_at")]
    return max(times) if times else ""
