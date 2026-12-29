# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What a person sees of the server's own configuration: the one place that decides it.

Status and configuration endpoints (`/api/engines`, `/api/environments`, `/api/agents/status`, `/api/gateway/status`, `/api/clouds`, `/api/remote`, `/api/compute/resources`)
describe how this installation is wired: absolute folders, loopback ports, addresses of hosts, user names on them, hints of stored secrets. People who run queries do
not need any of it, so everybody except the holders of the endpoint's manage permission gets the same record with that detail removed or blanked. The names, kinds, status,
versions and capabilities that a person needs for their own work stay.

`for_caller` is the entry point of the routers: it hands the record back untouched to a holder of the permission and a redacted copy to everyone else. `redact` is
the same step for a caller that already knows (the environments control plane decides per workspace)."""
import re
from typing import Any, Iterable, Mapping

from app.auth import rbac

# Loopback and private addresses with an optional port, and absolute folders (at least two segments, so a bare "/api" in a sentence is left alone).
_ADDRESS = re.compile(r"\b(?:127(?:\.\d{1,3}){3}|10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2}|0\.0\.0\.0|localhost)(?::\d{1,5})?(?![\w.])"
                      r"|\[::1\](?::\d{1,5})?")
_FOLDER = re.compile(r"(?<![\w:/.~-])/(?:[\w.@+-]+/)+[\w.@+-]+/?")
HIDDEN_ADDRESS = "(internal address)"
HIDDEN_FOLDER = "(folder hidden)"


def scrub(text: str) -> str:
    """`text` with absolute folders and loopback or private addresses replaced by a neutral label."""
    return _FOLDER.sub(HIDDEN_FOLDER, _ADDRESS.sub(HIDDEN_ADDRESS, text))


def redact(record: dict[str, Any], *, keep: Iterable[str] | None = None, drop: Iterable[str] = (), blank: Mapping[str, Any] | None = None,
           text: Iterable[str] = ()) -> dict[str, Any]:
    """A copy of `record` with only the keys in `keep` (all when None), without the keys in `drop`, with the keys of `blank` set to their neutral value and the string
    values of the keys in `text` scrubbed."""
    gone = set(drop)
    out = {k: v for k, v in record.items() if k not in gone and (keep is None or k in keep)}
    out.update({k: v for k, v in (blank or {}).items() if k in record})
    for key in text:
        if isinstance(out.get(key), str):
            out[key] = scrub(out[key])
    return out


def holds(principal: dict[str, Any], permission: str) -> bool:
    """True for a person holding `permission` in this workspace (workspace administrators hold every permission)."""
    return rbac.has_permission(principal["id"], permission)


def for_caller(principal: dict[str, Any], permission: str, record: dict[str, Any], **rules: Any) -> dict[str, Any]:
    """`record` as it is for a holder of `permission`, `redact`ed (with `rules`: keep, drop, blank, text) for everyone else."""
    return record if holds(principal, permission) else redact(record, **rules)
