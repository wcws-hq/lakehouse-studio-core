# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Headless notebook runs for jobs: every cell in order, output written to the task log, stop at the first failure."""
import os
import uuid
from typing import Any, Callable

from app.engines import EngineError, get_engine
from app.governance import lineage_capture
from app.kernel import magics, manager
from app.routers.sql import ParamValue, bind_params
from app.stores import workspace
from app.workspace_files import snapshot


def _widget_payload(content: dict[str, Any], overrides: dict[str, str]) -> list[dict[str, Any]]:
    widgets = []
    for w in content.get("widgets") or []:
        widgets.append({**w, "value": overrides.get(w["name"], w.get("value", w.get("default", "")))})
    known = {w["name"] for w in widgets}
    for name, value in overrides.items():
        if name not in known:
            widgets.append({"name": name, "type": "text", "default": value, "choices": None, "label": None, "value": value})
    return widgets


def _log_table(item: dict[str, Any], log: Callable[[str], None], limit: int = 20) -> None:
    columns, rows = item["columns"], item["rows"]
    cells = [[("null" if v is None else str(v))[:40] for v in r] for r in rows[:limit]]
    widths = [max([len(c)] + [len(r[i]) for r in cells]) for i, c in enumerate(columns)]
    log("  ".join(c.ljust(w) for c, w in zip(columns, widths)))
    log("  ".join("-" * w for w in widths))
    for r in cells:
        log("  ".join(v.ljust(w) for v, w in zip(r, widths)))
    if len(rows) > limit:
        log(f"... {len(rows) - limit} more rows not shown")


def _log_item(item: dict[str, Any], log: Callable[[str], None]) -> None:
    if item["type"] == "table":
        _log_table(item, log)
    elif item["type"] == "image":
        log(f"[{item['mime']} image, {len(item['data']) * 3 // 4 // 1024} KB, not shown in the log]")
    elif item["type"] == "html":
        log(f"[HTML output, {len(item['html'])} characters, not shown in the log]")
    else:
        for line in item["text"].splitlines() or [""]:
            log(line)


def credential_for(principal_id: str | None) -> str | None:
    """The signed credential a kernel cell holds so `sql()` and `secrets.get()` act as `principal_id`. None with sign-in off or no identity.
    A new one is minted for each cell: it expires shortly after the cell's time limit."""
    from app.auth import config as auth_config, tokens  # local: the auth package imports the kernel manager

    return tokens.mint_kernel_credential(principal_id) if principal_id and auth_config.enabled() else None


def install_libraries(kernel_id: str, libraries: list[dict[str, Any]], log: Callable[[str], None], cancelled: Callable[[], bool], *, api_base: str,
                      principal: dict[str, Any], folders: list[str], source: str) -> str | None:
    """Install a task's `libraries` (Databricks shape) for the kernel `kernel_id` before it starts, writing pip's output to the task log. Returns None, or the plain
    sentence saying why the install failed (already logged). The caller ends the kernel with `manager.shutdown`."""
    from app.sandbox import packages
    from app.sandbox.packages import policy as pkg_policy
    from app.sandbox.packages import requirements as pkg_req
    from app.sandbox.packages import sources as pkg_sources

    def emit(_stream: str, text: str) -> None:
        for line in text.splitlines():
            if line.strip():
                log(line.rstrip())

    log(f"Installing {len(libraries)} librar{'y' if len(libraries) == 1 else 'ies'} before the task starts")
    try:
        reqset = pkg_req.from_libraries(libraries, pkg_sources.context(pkg_policy.get(), principal, folders[0] if folders else ""))
        if reqset:
            manager.attach_libraries(kernel_id, reqset, api_base, principal=principal, source=source, emit=emit, run_as=principal.get("id", ""), folders=folders, cancel=cancelled)
    except pkg_req.RequirementError as e:
        packages.audit_refusal(principal, source, str(e))
        log(f"Error: {e}")
        return str(e)
    except packages.PackageError as e:
        log(f"Error: {e}")
        return str(e)
    return None


def run_notebook(notebook_id: str, log: Callable[[str], None], cancelled: Callable[[], bool],
                 params: dict[str, str] | None = None, principal_id: str | None = None, context: str = "",
                 principal: dict[str, Any] | None = None, libraries: list[dict[str, Any]] | None = None) -> tuple[bool, str | None]:
    """Runs the notebook's cells top to bottom. `params` override widget values. `principal` ({id, username}) is who the run acts as, for audit rows of package installs;
    `libraries` are installed before the first cell. Returns (ok, error)."""
    try:
        node = workspace.get_node(notebook_id)
    except LookupError:
        return False, "Notebook not found"
    if node["kind"] != "notebook":
        return False, "Not a notebook"
    with lineage_capture.entity("NOTEBOOK", notebook_id, notebook_id=notebook_id):  # inside a job task the job stays the entity and this adds the notebook to its metadata
        return run_content(node["name"], node["content"] or {"cells": []}, log, cancelled, params, notebook_id, principal_id, context, principal=principal, libraries=libraries)


def run_content(name: str, content: dict[str, Any], log: Callable[[str], None], cancelled: Callable[[], bool],
                params: dict[str, str] | None = None, notebook_id: str | None = None, principal_id: str | None = None,
                context: str = "", out: dict[str, Any] | None = None, principal: dict[str, Any] | None = None,
                libraries: list[dict[str, Any]] | None = None) -> tuple[bool, str | None]:
    """Runs notebook content (the editor's JSON, for example parsed from a file in a repo) top to bottom. `out` receives "exit", the value of dbutils.notebook.exit."""
    widgets = _widget_payload(content, params or {})
    bound = {w["name"]: ParamValue(value=str(w["value"])) for w in widgets}
    kernel_id = f"job-{uuid.uuid4().hex[:12]}"
    api_base = os.environ.get("LAKEHOUSE_API_URL", "http://127.0.0.1:8000")
    cells = content.get("cells", [])
    folders = snapshot.python_path_folders(principal_id, notebook_id) if principal_id and notebook_id else []  # imports resolve in the notebook's folder and its Git folder, as the run-as person
    log(f"Running notebook '{name}' ({len(cells)} cells)")
    try:
        if libraries:
            problem = install_libraries(kernel_id, libraries, log, cancelled, api_base=api_base, principal=principal or {"id": principal_id or "", "username": ""},
                                        folders=folders, source=context or f"notebook {name}")
            if problem:
                return False, f"Libraries could not be installed: {problem}".splitlines()[0]
        for index, cell in enumerate(cells, 1):  # the %sh permission is checked for every cell, nested %run included, before the first one runs and the kernel starts
            language, source = magics.split_magic(cell)
            if language == "python" and not cell.get("skip"):
                magics.python_source(source, notebook_id, principal_id)
        for index, cell in enumerate(cells, 1):
            if cancelled():
                return False, "Cancelled"
            language, source = magics.split_magic(cell)
            if language == "markdown" or cell.get("skip") or not source.strip():
                continue
            log(f"--- Cell {index} ({language}) ---")
            if language == "sql":
                try:
                    res = get_engine().execute(bind_params(source, bound), row_limit=1000)
                except (EngineError, ValueError) as e:
                    log(f"Error: {e}")
                    return False, f"Cell {index}: {str(e).splitlines()[0]}"
                if res.columns:
                    _log_table({"columns": res.columns, "rows": res.rows}, log)
                else:
                    log("Statement executed successfully")
                continue
            try:
                pip = magics.pip_line(source)
            except magics.MagicError as e:
                log(f"Error: {e}")
                return False, f"Cell {index}: PipError: {e}"
            if pip is not None:  # a %pip cell is run by the platform (kernel/pipcell.py)
                request = {"op": "pip", "code": source, "credential": None, "context": context or f"notebook {name}", "widgets": widgets,
                           "principal": principal or {"id": principal_id or "", "username": ""}, "folder_id": folders[0] if folders else ""}
            else:
                request = {"op": "python", "code": magics.python_source(source, notebook_id, principal_id), "credential": credential_for(principal_id),
                           "context": context or f"notebook {name}", "widgets": widgets}
            result = manager.execute(kernel_id, request, api_base, run_as=principal_id or "", folders=folders)
            for stream in ("stdout", "stderr"):
                if result[stream]:
                    log(result[stream].rstrip("\n"))
            for item in [*result["displays"], *([result["result"]] if result.get("result") else [])]:
                _log_item(item, log)
            if result.get("error"):
                log(result["error"]["traceback"].rstrip())
                return False, f"Cell {index}: {result['error']['ename']}: {result['error']['evalue']}".splitlines()[0]
            if "exit" in result:
                if out is not None:
                    out["exit"] = result["exit"]
                break  # dbutils.notebook.exit ends the run successfully
    except magics.ShellRefused as e:
        log(f"Error: {e}")
        return False, f"Cell {index}: PermissionError: {e}"
    finally:
        manager.shutdown(kernel_id)
    log("Notebook finished")
    return True, None
