# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Check a project file before it is saved: does dbt parse the project with it, does a model compile, and does the warehouse accept its SQL.

The candidate text is placed in a scratch copy of the project (the folder that holds the file is copied, the others are linked), so the real project, its
`target/` and the manifest the pages read are not touched. Three stages stop at the first one that fails:

  yaml       a YAML file is read first, so a syntax error is reported with its line without starting dbt
  parse      `dbt parse` on the scratch project: Jinja errors, unknown refs and sources, duplicate names, unknown properties
  compile    `dbt compile` of a model or test, then `EXPLAIN` of the compiled SQL on the warehouse as the person asking, which finds SQL syntax errors, missing
             tables and missing columns without running the model

dbt starts a process and the compile step runs the project's own macros, so the caller needs `code.execute`.
"""
import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

import yaml

from app import dbtfiles, dbtmeta
from app.dbtfiles import FileProblem
from app.engines import EngineError, get_engine
from app.engines.duckdb_engine import WarehouseBusy, duckdb_lock
from app.env import dbt_profile
from app.governance.rewrite import DataPolicyDenied

_TIMEOUT = 180  # seconds for one dbt invocation of a check
_slots = threading.BoundedSemaphore(2)  # at most two checks at once: each starts dbt
_SKIP = {"target", "logs", "dbt_packages", "dbt_modules"}
_EXPLAINED = {"model", "test"}


def _scratch(rel: str, content: str) -> Path:
    """A copy of the project in a new temporary folder with `rel` holding `content`."""
    src = Path(os.path.realpath(dbtmeta.DBT_DIR))
    dst = Path(tempfile.mkdtemp(prefix="lh-dbt-check-"))
    top = rel.split("/", 1)[0]
    for entry in src.iterdir():
        if entry.name.startswith(".") or entry.name in {"target", "logs"}:
            continue
        if entry.name == top:
            shutil.copytree(entry, dst / entry.name, symlinks=True, ignore=shutil.ignore_patterns(".*", *_SKIP))
        elif entry.name == "dbt_project.yml":
            shutil.copy2(entry, dst / entry.name)
        else:
            (dst / entry.name).symlink_to(entry)
    target = dst / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return dst


def _dbt(project: Path, *args: str) -> subprocess.CompletedProcess[str]:
    argv = [str(dbtmeta.DBT_BIN), "--no-use-colors", "--log-format", "text", "--no-version-check", *args,
            "--project-dir", str(project), "--profiles-dir", str(dbt_profile.profiles_dir())]
    try:
        return subprocess.run(argv, capture_output=True, text=True, cwd=dbtmeta.ROOT, env=dbtmeta.dbt_env(), timeout=_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise FileProblem(504, f"dbt did not finish checking within {_TIMEOUT // 60} minutes.") from None


_STAMP = re.compile(r"^\d\d:\d\d:\d\d ")
_FILE = re.compile(r"\(((?:models|seeds|macros|tests|snapshots)/[^)\s]+)\)|\b((?:models|seeds|macros|tests|snapshots)/\S+?\.(?:sql|ya?ml|csv|md))\b")
_LINE = [re.compile(p, re.M) for p in (r"near line (\d+)", r"^\s*line (\d+)\s*$", r"@ line (\d+)", r"\bline (\d+)")]


def issue(message: str, path: str | None, line: int | None = None, stage: str = "parse") -> dict[str, Any]:
    return {"severity": "error", "stage": stage, "message": message, "path": path, "line": line}


def issues_from(output: str, rel: str) -> list[dict[str, Any]]:
    """dbt's error block as one issue: its own text (the log's timestamp lines and the banner cut away), the file it names and the line it gives."""
    found = re.search(r"Encountered an error:\n(.*)", output, re.S)
    lines = (found.group(1) if found else output).splitlines()
    body: list[str] = []
    for ln in lines:
        if found and _STAMP.match(ln):
            break
        if not found and (_STAMP.match(ln) or not ln.strip()):
            continue
        body.append(ln)
    text = "\n".join(body).strip() or "dbt reported an error without a message."
    if not found:
        text = "\n".join(text.splitlines()[-12:])
    named = _FILE.search(text)
    path = (named.group(1) or named.group(2)) if named else rel
    line = next((int(m.group(1)) for rx in _LINE if (m := rx.search(text))), None)
    return [issue(text, path, line if path == rel else None)]


def _yaml_issue(rel: str, content: str) -> list[dict[str, Any]]:
    try:
        yaml.safe_load(content)
    except yaml.MarkedYAMLError as e:
        mark = e.problem_mark
        reason = (e.problem or "invalid YAML").strip()
        return [issue(f"{reason}" + (f" (column {mark.column + 1})" if mark else ""), rel, mark.line + 1 if mark else None, "yaml")]
    except yaml.YAMLError as e:
        return [issue(str(e), rel, None, "yaml")]
    return []


def _explain(compiled: str, rel: str) -> list[dict[str, Any]]:
    try:
        get_engine("duckdb").execute("EXPLAIN\n" + compiled, row_limit=1)
    except DataPolicyDenied as e:
        return [issue(f"You are not allowed to read a table this model uses: {e}", rel, None, "compile")]
    except WarehouseBusy as e:
        raise FileProblem(409, str(e)) from e
    except EngineError as e:
        hint = " If it names a model or seed that has not been built yet, run that first." if re.search(r"not found|does not exist|TABLE_OR_VIEW", str(e), re.I) else ""
        return [issue(f"The warehouse rejected the compiled SQL: {e}.{hint}", rel, None, "compile")]
    return []


def check(rel: str, content: str) -> dict[str, Any]:
    """Run the stages for `content` as the new text of `rel`. Returns {ok, stage, issues, compiled, resources}: `stage` is the last stage reached, `compiled` the SQL dbt
    runs for a model or test, `resources` what the file defines (unique_id, name, type)."""
    rel = dbtfiles.normalize(rel)
    dbtfiles._check_content(rel, content)  # the same size and character limits as a save
    out: dict[str, Any] = {"ok": False, "stage": "yaml", "issues": [], "compiled": None, "resources": []}
    if rel.endswith((".yml", ".yaml")):
        out["issues"] = _yaml_issue(rel, content)
        if out["issues"]:
            return out
    if not _slots.acquire(timeout=60):
        raise FileProblem(429, "Other checks are still running. Try again in a moment.")
    scratch: Path | None = None
    try:
        scratch = _scratch(rel, content)
        out["stage"] = "parse"
        p = _dbt(scratch, "parse")
        if p.returncode != 0 or not (scratch / "target" / "manifest.json").exists():
            out["issues"] = issues_from(p.stdout + p.stderr, rel)
            return out
        manifest = dbtmeta.read_json(scratch / "target" / "manifest.json")
        project = manifest["metadata"]["project_name"]
        mine = [(uid, n) for section in ("nodes", "sources", "macros") for uid, n in manifest[section].items()
                if n.get("package_name") == project and n.get("original_file_path") == rel]
        out["resources"] = [{"unique_id": uid, "name": n["name"], "resource_type": uid.split(".", 1)[0]} for uid, n in mine]
        out["stage"] = "compile"
        runnable = [n for _, n in mine if n.get("resource_type") in _EXPLAINED]
        if rel.endswith(".sql") and len(runnable) == 1:
            node = runnable[0]
            with duckdb_lock(exclusive=True, timeout=60, what="a dbt check"):
                c = _dbt(scratch, "compile", "--select", node["name"])
            compiled_file = scratch / "target" / "compiled" / project / rel
            if c.returncode != 0 or not compiled_file.is_file():
                out["issues"] = issues_from(c.stdout + c.stderr, rel)
                return out
            out["compiled"] = compiled_file.read_text(encoding="utf-8")
            out["issues"] = _explain(out["compiled"], rel)
            if out["issues"]:
                return out
        out["ok"] = True
        return out
    except WarehouseBusy as e:
        raise FileProblem(409, str(e)) from e
    finally:
        _slots.release()
        if scratch is not None:
            shutil.rmtree(scratch, ignore_errors=True)
