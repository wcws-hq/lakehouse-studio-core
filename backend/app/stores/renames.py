# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Carrying a changed username through the stores that record people by name.

Most places refer to a person by principal id and need nothing. Others keep the name the person had when the row was written: the owner of a
folder, job, dashboard or catalog object, `created_by` on tokens, role assignments and approvals, the user of a query. Those strings are what
ownership checks compare with `principal["username"]`, so when someone's email changes they have to change with it, or the person would
lose what they own.

`rewrite_names` does that for one open SQLite connection and is used inside the identity transaction. `propagate` does it for the other
files: the control directory and the state directory of every environment. A column counts when its name says it holds a person
(`owner`, `username`, `actor`, `author`, `principal`, anything ending in `_by`, ...), and only an exact (case-insensitive) match of the old name is
rewritten, so free text is never touched.

The audit table is left as it is. Its rows are linked in a hash chain that covers the actor, and a record of who did something is
history: it keeps the name the person had then, and `actor_id` still points at them.
"""
import logging
import os
import re
import sqlite3
from pathlib import Path

from app.paths import control_dir, data_root

log = logging.getLogger("uvicorn.error")

NAME_COLUMN = re.compile(r"^(owner|owner_name|username|user|actor|author|principal|principal_name|assignee|created_by_name|[a-z_]*_by)$")
CHAIN_TABLES = frozenset({"audit"})  # hash-chained: rewriting a row would break the chain
SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", "bundles", "artifacts", "mlruns", "venvs", "envs", "control", "logs"})


def _rewrite_graph(c: sqlite3.Connection, old: str, new: str) -> int:
    """The knowledge graph (`kg/kg.sqlite`) draws a person as the node `user:<username>` with edges to what they own and use. Rename the node and its edges, so the old
    name is not listed until the next scheduled build replaces the people layer."""
    have = {name for (name,) in c.execute("select name from sqlite_master where type='table'")}
    if not {"nodes", "edges"} <= have or {"id", "name", "fqn", "props"} - {r[1] for r in c.execute('pragma table_info("nodes")')}:
        return 0
    old_id, new_id = f"user:{old}", f"user:{new}"
    changed = c.execute("update or ignore nodes set id=?, fqn=?, name=case when name=? then ? else name end, props=json_set(props, '$.username', ?) where id=?",
                        (new_id, new, old, new, new, old_id)).rowcount
    c.execute("delete from nodes where id=?", (old_id,))  # left over only when the new node already existed
    for col in ("source", "target"):
        c.execute(f'update or ignore edges set "{col}"=? where "{col}"=?', (new_id, old_id))
    c.execute("delete from edges where source=? or target=?", (old_id, old_id))
    return changed


def rewrite_names(c: sqlite3.Connection, old: str, new: str) -> int:
    """Every person-name column of every ordinary table of `c` that holds `old` now holds `new`. The caller owns the transaction. Returns the number of rows changed."""
    changed = _rewrite_graph(c, old, new)
    tables = c.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%' and sql not like 'CREATE VIRTUAL%'").fetchall()
    for (table,) in tables:
        if table in CHAIN_TABLES:
            continue
        for _cid, col, decl, *_ in c.execute(f'pragma table_info("{table}")').fetchall():
            if not NAME_COLUMN.match(col) or (decl and "INT" in decl.upper()):
                continue
            sql = f'update "{table}" set "{col}"=? where lower("{col}")=lower(?)'
            try:
                changed += c.execute(sql, (new, old)).rowcount
            except sqlite3.IntegrityError:  # the new name already has an equivalent row (a grant made before the person existed): the old one is a duplicate
                changed += c.execute(sql.replace("update ", "update or ignore ", 1), (new, old)).rowcount
                c.execute(f'delete from "{table}" where lower("{col}")=lower(?)', (old,))
    return changed


def _state_roots() -> list[Path]:
    """The control directory and the state directory of every environment (or of this process when it is not managed by a launcher)."""
    roots = [control_dir(), data_root()]
    if (control_dir() / "control.sqlite").exists():
        from app.stores import environments  # local: it reads the control directory

        roots += [Path(e["data_root"]) for e in environments.list_envs()]
    seen: list[Path] = []
    for r in roots:
        r = r.resolve()
        if r.is_dir() and r not in seen:
            seen.append(r)
    return seen


def _sqlite_files(root: Path) -> list[Path]:
    """Every `*.sqlite` file under `root`, by name. A file is never opened here with plain I/O to look at its header: POSIX advisory locks belong to the process, not to the descriptor,
    so closing ANY descriptor of a file releases every lock the SQLite connections of this process hold on it. The next process to close its last connection to that file then finds
    it unlocked, checkpoints and deletes the write-ahead log and the wal-index while this process still has them open, and from then on the two processes no longer see each other's
    commits (or this one fails with `disk I/O error`). What is not a database is found out by SQLite itself, in `propagate`."""
    out: list[Path] = []
    for here, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        out += [Path(here, f) for f in files if f.endswith(".sqlite")]
    return out


def propagate(old: str, new: str) -> tuple[dict[str, int], list[str]]:
    """Rewrite `old` to `new` in every SQLite file under the control directory and the environments' state directories, one transaction per file. Returns the
    rows changed per file that changed, and the files that could not be opened or locked (logged; calling again finishes them, the rewrite is idempotent). A file that
    is not a SQLite database, or has gone since the directory was listed, is skipped."""
    done: dict[str, int] = {}
    failed: list[str] = []
    for root in _state_roots():
        for path in _sqlite_files(root):
            try:
                conn = sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True, timeout=10)  # mode=rw: a file that vanished is not created again
                try:
                    with conn:
                        n = rewrite_names(conn, old, new)
                finally:
                    conn.close()
            except sqlite3.Error as e:
                if e.sqlite_errorcode == sqlite3.SQLITE_NOTADB or (isinstance(e, sqlite3.OperationalError) and not path.exists()):
                    continue
                log.warning("could not carry the username change into %s: %s", path, e)
                failed.append(str(path))
                continue
            if n:
                done[str(path)] = n
    return done, failed
