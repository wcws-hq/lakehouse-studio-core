# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The workspace setting `workspace_items_visibility`: who sees the folders, notebooks, saved queries and dashboards nobody has shared.

`private` (the default of every workspace, new or upgraded): such an item is visible and usable only by the person who created it and by people holding
`admin.manage`, plus whoever an access list names (a folder's list reaches what is filed in it). The top-level Shared folder carries an access list for every
signed-in person (full permission, as in Databricks), so shared work has a home; each person has a home folder, Users/<username>, that is theirs. `open`: an item with no access list is open to every signed-in
person who holds the permission for it (how the workspace worked before the setting existed), except what is filed in a personal folder (Users/<name>, Unassigned), which stays private
to its creator and administrators: that is how Databricks behaves, where only home folders are private by default and the rest of the workspace is open (Shared gives everyone full
permission). `private` is stricter than Databricks on purpose: it is the owner's choice and the default, and it also closes the ML and AI objects (experiments, models, endpoints,
agents, MCP servers, apps, feature views, projects, queues) that nobody has shared.

The resolver (`auth/rbac.py`, `_decide_chain`) reads `mode()` for every decision, so a change applies at once. The value is read from the workspace settings file
and re-read whenever that file changes (also when another process wrote it), never held longer than a few milliseconds.
"""
import json
import os
import time
from typing import Any

from app.stores import settings as settings_store

KEY = "workspace_items_visibility"
MODES = ("private", "open")
DEFAULT = "private"
SHARED_ACL = [{"principal_kind": "all", "principal_id": "account users", "level": "CAN_MANAGE"}]
SEEDED_FLAG = "workspace.shared_acl_seeded"  # set once the Shared folder's list has been written: a later edit of that list is never undone at startup

_RECHECK = 0.005  # seconds: a value whose file signature was just checked is not stat'ed again (a list of thousands of items asks thousands of times)
_cache: tuple[float, tuple[Any, ...], str] | None = None


def _sig() -> tuple[Any, ...]:
    path = settings_store.DB_PATH
    out: list[Any] = [str(path)]
    for suffix in ("", "-wal"):
        try:
            st = os.stat(f"{path}{suffix}")
            out.append((st.st_mtime_ns, st.st_size))
        except OSError:
            out.append(None)
    return tuple(out)


def _read() -> str:
    with settings_store._db() as c:
        row = c.execute("select value from settings where key = ?", (KEY,)).fetchone()
    value = json.loads(row["value"]) if row else DEFAULT
    return value if value in MODES else DEFAULT


def mode() -> str:
    """`private` or `open` for this workspace (private when nothing was ever stored)."""
    global _cache
    now = time.monotonic()
    hit = _cache
    if hit is not None and now - hit[0] < _RECHECK:
        return hit[2]
    sig = _sig()
    if hit is not None and hit[1] == sig:
        _cache = (now, sig, hit[2])
        return hit[2]
    value = _read()
    _cache = (now, _sig(), value)
    return value


def private() -> bool:
    return mode() == "private"


def _store(value: str) -> None:
    global _cache
    with settings_store._db() as c:
        c.execute("insert into settings (key,value) values (?,?) on conflict(key) do update set value=excluded.value", (KEY, json.dumps(value)))
    _cache = None


def set_mode(value: str) -> None:
    """Store the mode and keep the Shared folder's list in step (see `sync_shared`). No audit: `apply` is the audited entry point."""
    if value not in MODES:
        raise settings_store.Invalid("workspace_items_visibility must be private or open")
    _store(value)
    sync_shared(value)


def sync_shared(value: str) -> None:
    """Private: give the Shared folder its access list (every signed-in person, full permission) when it has none. Open: remove that list again when it is still exactly the one
    written here, so an item in Shared that someone restricts stays restricted, as it always did. A list an administrator edited is never touched."""
    from app.stores import ml, workspace
    have = ml.list_acl("folder", workspace.SHARED_ID)
    if value == "private":
        if not have:
            ml.replace_acl("folder", workspace.SHARED_ID, SHARED_ACL)
        ml.set_flag(SEEDED_FLAG, "1")
    elif have == SHARED_ACL:
        ml.delete_acl("folder", workspace.SHARED_ID)


def seed_shared() -> None:
    """The first time the workspace runs in `private` mode, write the Shared folder's list. Idempotent: once written, it is left to administrators."""
    from app.stores import ml
    if private() and ml.get_flag(SEEDED_FLAG) is None:
        sync_shared("private")


# ------------------------------------------------------------------------------------------------------------------------------------- admin


def counts() -> dict[str, int]:
    """How many live items of each kind the setting governs, and how many have no recorded creator (those are for administrators only in `private` mode)."""
    from app.stores import dashboards, workspace
    nodes = workspace.owner_counts()
    dash = dashboards.owner_counts()
    out = {"folders": nodes["folder"], "notebooks": nodes["notebook"], "queries": nodes["query"], "dashboards": dash["total"]}
    out["without_creator"] = nodes["placeholder"] + dash["placeholder"]
    return out


def preview(target: str) -> dict[str, Any]:
    if target not in MODES:
        raise settings_store.Invalid("workspace_items_visibility must be private or open")
    current = mode()
    c = counts()
    total = c["folders"] + c["notebooks"] + c["queries"] + c["dashboards"]
    if target == current:
        summary = f"Workspace items are already {current}. Nothing changes."
    elif target == "private":
        summary = (f"{total:,} existing items (folders, notebooks, saved queries and dashboards) become visible only to their creators, administrators and the people they were "
                   "shared with. Anything in the Shared folder stays open to everyone. Experiments, models, endpoints, feature views, agents, MCP servers, apps, skills, AI Search "
                   "indexes, evaluation sets and Document Intelligence projects nobody has shared become private to their creators too.")
    else:
        summary = (f"{total:,} existing items become visible again to every signed-in person who holds the permission for them, unless they have an access list or are filed in "
                   "a personal folder (Users/<name>, Unassigned). The ML and AI objects nobody has shared become readable, never changeable. Switching back to private closes them again.")
    return {"current": current, "target": target, "changes": target != current, **c, "summary": summary}


def apply(actor: dict[str, Any], target: str, *, dry_run: bool = False) -> dict[str, Any]:
    """Switch the mode. Idempotent (asking for the mode already set changes and records nothing); a dry run returns the preview only."""
    result = preview(target)
    if dry_run or not result["changes"]:
        return {**result, "applied": False, "mode": mode()}
    set_mode(target)
    settings_store.record_audit(actor["username"], "workspace.visibility", "workspace", None, None,
                                {"from": result["current"], "to": target, "items_affected": result["folders"] + result["notebooks"] + result["queries"] + result["dashboards"],
                                 "without_creator": result["without_creator"]}, actor_id=actor["id"])
    return {**result, "applied": True, "mode": target}


def migrate() -> None:
    """Startup step, idempotent. A workspace that never stored the setting (new, or upgraded from before it existed) gets `private` written down with one audit row
    saying so; the Shared folder's list and the recorded creators are put in order (see `stores/workspace.py` and `stores/dashboards.py`)."""
    from app.stores import dashboards, workspace
    with settings_store._db() as c:
        stored = c.execute("select 1 from settings where key = ?", (KEY,)).fetchone()
    if stored is None:
        _store(DEFAULT)
        settings_store.record_audit("system", "workspace.visibility.default", "workspace", None, None,
                                    {"to": DEFAULT, "note": "workspace items visibility defaulted to private", "revert": "Settings > Identity and access > Workspace items"})
    workspace.fix_owners()
    dashboards.fix_owners()
    seed_shared()
