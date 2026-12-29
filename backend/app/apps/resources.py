# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Resources an app declares (a SQL warehouse, a job, a table...).

Each resource has a key. When the app starts, Lakehouse Studio exposes it as LAKEHOUSE_RESOURCE_<KEY> (the id of the
chosen object) and LAKEHOUSE_RESOURCE_<KEY>_PERMISSION. A resource of type sql_warehouse also decides which engine
the app's SQL runs on (see the /api/apps/sql endpoint).
"""
import re
from typing import Any

TYPES: dict[str, dict[str, Any]] = {
    "sql_warehouse": {"label": "SQL warehouse", "permissions": ["Can use", "Can manage"]},
    "vyx_space": {"label": "Vyx space", "permissions": ["Can run", "Can manage"]},
    "job": {"label": "Job", "permissions": ["Can view", "Can manage run", "Can manage"]},
    "serving_endpoint": {"label": "Serving endpoint", "permissions": ["Can query", "Can manage"]},
    "model": {"label": "Model", "permissions": ["Can read", "Can manage"]},
    "experiment": {"label": "MLflow experiment", "permissions": ["Can read", "Can edit", "Can manage"]},
    "uc_table": {"label": "UC table", "permissions": ["Can select", "Can select and modify"]},
    "app": {"label": "Lakehouse app", "permissions": ["Can use"]},
}

KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


class ResourceError(ValueError):
    pass


def env_name(key: str) -> str:
    return "LAKEHOUSE_RESOURCE_" + re.sub(r"[^A-Za-z0-9]", "_", key).upper()


def normalize(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validate the resources of an app and return them in the stored shape."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for r in items:
        key = str(r.get("key", "")).strip()
        kind = r.get("type")
        spec = TYPES.get(kind) if isinstance(kind, str) else None
        if spec is None:
            raise ResourceError(f"Unknown resource type '{kind}'")
        if not KEY_RE.match(key):
            raise ResourceError(f"Resource key '{key}' must be 1 to 64 letters, digits, dashes or underscores")
        if env_name(key) in seen:
            raise ResourceError(f"Resource key '{key}' is used twice")
        seen.add(env_name(key))
        rid = str(r.get("resource_id", "")).strip()
        if not rid:
            raise ResourceError(f"Select a {spec['label']} for resource '{key}'")
        permission = r.get("permission") or spec["permissions"][0]
        if permission not in spec["permissions"]:
            raise ResourceError(f"Permission for '{key}' must be one of {', '.join(spec['permissions'])}")
        out.append({"key": key, "type": kind, "resource_id": rid, "resource_name": str(r.get("resource_name") or rid),
                    "permission": permission})
    return out


def env_for(resources: list[dict[str, Any]]) -> dict[str, str]:
    env: dict[str, str] = {}
    for r in resources:
        name = env_name(r["key"])
        env[name] = r["resource_id"]
        env[f"{name}_PERMISSION"] = r["permission"]
    return env
