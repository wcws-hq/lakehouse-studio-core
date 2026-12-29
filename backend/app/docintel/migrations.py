# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Schema migrations of stored records.

Every stored record carries `schema_version` ("docintel.<kind>/v<N>"). When a model changes incompatibly the new version is added to `SCHEMA_VERSIONS` in
`models.py`, a migration function from the previous version is registered here, and `upgrade()` brings any older record up to date on read. Nothing is
rewritten in the database by a migration: records are upgraded when they are loaded, and become current the next time they are saved.

    @migration("docintel.document", 1)      # upgrades a v1 record to v2
    def document_v1_to_v2(rec: dict) -> dict: ...
"""
from typing import Any, Callable

from app.docintel.models import SCHEMA_VERSIONS

_MIGRATIONS: dict[tuple[str, int], Callable[[dict[str, Any]], dict[str, Any]]] = {}


def migration(kind: str, from_version: int) -> Callable[[Callable[[dict[str, Any]], dict[str, Any]]], Callable[[dict[str, Any]], dict[str, Any]]]:
    def deco(fn: Callable[[dict[str, Any]], dict[str, Any]]) -> Callable[[dict[str, Any]], dict[str, Any]]:
        _MIGRATIONS[(kind, from_version)] = fn
        return fn
    return deco


def split(version: str) -> tuple[str, int]:
    """("docintel.document", 1) from "docintel.document/v1"."""
    name, _, n = version.rpartition("/v")
    return name, int(n)


def current(kind: str) -> int:
    """The newest version number of a record kind, e.g. `current("document")` is 1."""
    return split(SCHEMA_VERSIONS[kind])[1]


def upgrade(kind: str, record: dict[str, Any]) -> dict[str, Any]:
    """The record at the newest version of `kind` ("document", "extraction", "classification", "decision", "run", ...). A record with no `schema_version` is v1.
    Raises ValueError for a record newer than this code understands."""
    name, latest = split(SCHEMA_VERSIONS[kind])
    have = split(record["schema_version"])[1] if record.get("schema_version") else 1
    if have > latest:
        raise ValueError(f"the record is {name}/v{have}, newer than this version of the server understands (v{latest})")
    rec = dict(record)
    while have < latest:
        fn = _MIGRATIONS.get((name, have))
        if fn is None:
            raise ValueError(f"no migration from {name}/v{have}")
        rec = fn(rec)
        have += 1
        rec["schema_version"] = f"{name}/v{have}"
    rec.setdefault("schema_version", SCHEMA_VERSIONS[kind])
    return rec
