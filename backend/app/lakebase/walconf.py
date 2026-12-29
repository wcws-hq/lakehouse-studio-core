# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The one owner of `wal_level` and the replication limits in `lakebase.conf` (the `wal` block, see `confd.py`).

Two features need a say in `wal_level`: WAL archiving (pgBackRest needs `replica` or higher) and publishing changes through logical replication (`logical`).
Blocks never share a setting, so this module writes the block and both features call it:

* publishing on: `wal_level = logical`, `max_wal_senders`, `max_replication_slots` and `max_slot_wal_keep_size` (a finite cap, so an abandoned slot cannot fill the disk);
* publishing off and archiving on: `wal_level = replica`;
* neither: no block (the server's own defaults).

`wal_level`, `max_wal_senders` and `max_replication_slots` need a restart, `max_slot_wal_keep_size` only a reload. The choice is stored per instance (`store.kv`); whether
a restart is waiting is read from `pg_settings.pending_restart` by `replication.status`. Nothing here restarts a server.
"""
from typing import Any

from app.lakebase import confd, instances, store
from app.lakebase.errors import LakebaseError

SECTION = "wal"
SETTINGS_KEY = "replication"
DEFAULTS: dict[str, Any] = {"publishing": False, "max_wal_senders": 10, "max_replication_slots": 10, "max_slot_wal_keep_gb": 10}
BOUNDS: dict[str, tuple[int, int]] = {"max_wal_senders": (4, 100), "max_replication_slots": (4, 100), "max_slot_wal_keep_gb": (1, 1024)}
RESTART_SETTINGS = ("wal_level", "max_wal_senders", "max_replication_slots")


def load(inst: instances.Instance) -> dict[str, Any]:
    """The stored choice with the defaults filled in."""
    stored = store.kv_get(inst.id, SETTINGS_KEY) or {}
    return {**DEFAULTS, **{k: v for k, v in stored.items() if k in DEFAULTS}}


def save(inst: instances.Instance, values: dict[str, Any]) -> None:
    store.kv_set(inst.id, SETTINGS_KEY, {k: values[k] for k in DEFAULTS})


def validated(current: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """`current` with the fields of `patch` that are not None applied; a number outside its bounds is refused with the bounds in the message."""
    out = dict(current)
    for key, value in patch.items():
        if value is None or key not in DEFAULTS:
            continue
        if key in BOUNDS:
            low, high = BOUNDS[key]
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise LakebaseError(f"{key.replace('_', ' ').capitalize()} is a whole number from {low} to {high}.", code="invalid_setting")
        out[key] = value
    return out


def desired(values: dict[str, Any], *, archiving: bool) -> dict[str, confd.Value]:
    """The settings of the `wal` block for a stored choice and whether WAL archiving is set up."""
    if values["publishing"]:
        return {"wal_level": "logical", "max_wal_senders": values["max_wal_senders"], "max_replication_slots": values["max_replication_slots"],
                "max_slot_wal_keep_size": f"{values['max_slot_wal_keep_gb']}GB"}
    return {"wal_level": "replica"} if archiving else {}


def sync(inst: instances.Instance, *, archiving: bool) -> bool:
    """Write the `wal` block for the stored choice. True when the file changed. Idempotent."""
    try:
        return confd.write_section(inst.cluster_dir, SECTION, desired(load(inst), archiving=archiving))
    except confd.ConfError as e:
        raise LakebaseError(str(e), code="invalid") from e
