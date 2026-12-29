# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Cell magics. %sql, %md and %python switch a cell's language; %sh and %run become calls into the kernel (see worker.py);
every other magic fails the cell with a message that says what is supported."""
import json
from typing import Any

from app.stores import workspace

LANGUAGE_MAGICS = {"%sql": "sql", "%md": "markdown", "%md-sandbox": "markdown", "%python": "python"}
UNSUPPORTED = {
    "%scala": "Scala cells are not supported: this workspace runs Python and SQL notebooks",
    "%r": "R cells are not supported: this workspace runs Python and SQL notebooks",
    "%java": "Java cells are not supported: this workspace runs Python and SQL notebooks",
    "%fs": "%fs is not available: this workspace has no DBFS. In a Python cell use dbutils.fs.ls('/Volumes/<catalog>/<schema>/<volume>/') (also cp, mv, rm, mkdirs, head, put), or open_volume() and read_volume() for a file's contents",
    "%conda": "%conda is not available: the notebook kernel has no conda. Add the package to the Python environment the workspace runs in",
}
SUPPORTED = "%python, %sql, %md, %sh, %run, %pip and %skip"
MAX_RUN_DEPTH = 5


class MagicError(ValueError):
    """A magic that cannot run; the message is what the cell shows."""


class ShellRefused(MagicError):
    """The person the cell runs as lacks `shell.execute`. Callers answer it before any kernel starts (python_source does not turn it into kernel code)."""


SHELL_REFUSAL = ("%sh cells need the shell.execute permission, which the account running this notebook does not hold. "
                 "Ask a workspace administrator to grant it (the Admin and Owner roles hold it by default).")


def _require_shell(principal_id: str | None) -> None:
    """Where %sh is expanded, so a %sh reached through %run of another notebook (at any depth) is checked for the same account as the top cell. With sign-in off every
    caller is the workspace owner, who holds it; with it on, a run that names no account holds nothing. A job passes the account it runs as, never the saver's."""
    from app.auth import config as auth_config  # local: the auth package imports the kernel manager
    from app.auth import rbac

    if auth_config.enabled() and not (principal_id and rbac.has_permission(principal_id, "shell.execute")):
        raise ShellRefused(SHELL_REFUSAL)


def contains_shell(notebook_id: str, _seen: frozenset[str] = frozenset()) -> bool:
    """True when the notebook, or a notebook it %runs, has a %sh cell. Read at save time so a job is refused early; a notebook that cannot be read counts as none,
    because the run-time check in `_expand` is the one that decides."""
    if notebook_id in _seen or len(_seen) >= MAX_RUN_DEPTH:
        return False
    try:
        node = workspace.get_node(notebook_id)
    except LookupError:
        return False
    for cell in (node["content"] or {}).get("cells", []):
        language, source = split_magic(cell)
        if language != "python" or cell.get("skip"):
            continue
        first, word, _ = _head(source)
        if word == "%sh":
            return True
        if word == "%run":
            target = first[len("%run"):].strip().strip("\"'")
            try:
                child = workspace.find_by_path(target, node["parent_id"])
            except LookupError:
                continue
            if child["kind"] == "notebook" and contains_shell(child["id"], _seen | {notebook_id}):
                return True
    return False


def _head(source: str) -> tuple[str, str, str]:
    """(first line, its magic word in lower case or '', the rest of the source)."""
    first, _, rest = source.partition("\n")
    first = first.strip()
    word = first.split(None, 1)[0].lower() if first.startswith("%") else ""
    return first, word, rest


def pip_line(source: str) -> str | None:
    """The `%pip ...` line when the cell is a %pip cell, else None. The platform runs it (app/kernel/manager.py): it installs into an environment private to the notebook
    and person and restarts Python. Raises MagicError when other code shares the cell, because the restart would discard it."""
    first, word, rest = _head(source)
    if word != "%pip":
        return None
    if any(line.strip() and not line.strip().startswith("#") for line in rest.splitlines()):
        raise MagicError("%pip must be the only command in its cell: Python restarts after it, so anything after it would not run. Put the other code in the next cell")
    return first


def split_magic(cell: dict[str, Any]) -> tuple[str, str]:
    """The language a cell runs in and its source. A %sql, %md or %python first line is dropped, keeping any text after
    the magic on that line; any other magic keeps the whole source in a Python cell so `python_source` can run or explain it."""
    language, source = cell.get("language", "python"), cell.get("source", "")
    if language == "markdown":
        return language, source
    first, word, rest = _head(source)
    if word in LANGUAGE_MAGICS:
        inline = first[len(word):].strip()
        return LANGUAGE_MAGICS[word], f"{inline}\n{rest}" if inline and rest else inline or rest
    if word:
        return "python", source
    return language, source


def python_source(source: str, notebook_id: str | None, principal_id: str | None) -> str:
    """The code to run in the kernel for a Python cell: `source` itself, or for a magic line the call that performs it.
    `notebook_id` is the notebook the cell belongs to, for resolving relative %run paths; `principal_id` is the account the cell runs as, for the %sh permission.
    Raises ShellRefused (never kernel code) when a %sh in the cell or in a notebook it %runs is not allowed for that account."""
    first, word, rest = _head(source)
    if not word:
        return source
    try:
        return _expand(first, word, rest, notebook_id, (), principal_id)
    except ShellRefused:
        raise
    except MagicError as e:
        return f"raise RuntimeError({str(e)!r})"


def _expand(first: str, word: str, rest: str, notebook_id: str | None, stack: tuple[str, ...], principal_id: str | None) -> str:
    if word == "%sh":
        _require_shell(principal_id)
        script = (first[len("%sh"):].strip() + "\n" + rest).strip("\n")
        strict = script == "-e" or script.startswith(("-e ", "-e\n"))  # as in Databricks, only `%sh -e` fails the cell on a non-zero exit status
        if strict:
            script = script[2:].strip("\n ")
        return f"__lakehouse_sh__({script!r}, {strict})"
    if word == "%skip":
        return "pass"  # the cell is not run
    if word == "%run":
        return _run(first[len("%run"):].strip(), rest, notebook_id, stack, principal_id)
    if word == "%matplotlib":
        return "pass"  # figures are always shown inline, so there is nothing to select
    if word == "%pip":
        raise MagicError("%pip runs only as a cell of the notebook you open, not through %run. Put the %pip cell in that notebook, before the cells that use the package")
    if word in UNSUPPORTED:
        raise MagicError(UNSUPPORTED[word])
    raise MagicError(f"Unknown magic command {word}. Supported: {SUPPORTED}")


def _run(target: str, rest: str, notebook_id: str | None, stack: tuple[str, ...], principal_id: str | None) -> str:
    from app.auth import rbac  # local: the auth package imports the kernel manager
    from app.governance.context import current_principal

    if rest.strip():
        raise MagicError("%run must be the only command in its cell")
    if len(target) >= 2 and target[0] == target[-1] and target[0] in "\"'":
        target = target[1:-1]
    if not target:
        raise MagicError("%run needs the path of a notebook, for example %run ./setup")
    if len(stack) >= MAX_RUN_DEPTH:
        raise MagicError(f"%run is nested more than {MAX_RUN_DEPTH} levels deep")
    if notebook_id is None:
        raise MagicError("%run is only available in workspace notebooks")
    try:
        here = workspace.get_node(notebook_id)
        node = workspace.find_by_path(target, here["parent_id"], workspace.home_for(current_principal()["username"]))
        if not rbac.can_object(current_principal()["id"], node["kind"], node["id"], "CAN_VIEW"):  # Databricks: CAN READ is enough to run via %run or notebook workflows; an item the caller cannot see answers like a missing one
            raise MagicError(f"No notebook found at '{target}'")
        if node["kind"] != "notebook":
            raise MagicError(f"'{target}' is not a notebook")
        content = workspace.get_node(node["id"])["content"] or {"cells": []}
    except LookupError:
        raise MagicError(f"No notebook found at '{target}'") from None
    if node["id"] == notebook_id or node["id"] in stack:
        raise MagicError(f"%run of '{target}' would run a notebook inside itself")
    cells = []
    for cell in content.get("cells", []):
        language, source = split_magic(cell)
        if language == "markdown" or cell.get("skip") or not source.strip():
            continue
        if language == "python":
            first, word, rest_ = _head(source)
            if word:
                source = _expand(first, word, rest_, node["id"], (*stack, notebook_id or ""), principal_id)
        cells.append({"op": language, "code": source, "name": node["name"]})
    return f"__lakehouse_run__({json.dumps(cells)})"
