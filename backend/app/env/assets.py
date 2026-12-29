# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Environment assets: list, export, import and restore the promotable assets of the active environment.

Runs inside an environment's own API process and works on the store layer directly (locations come from `app.paths`).
`apply_mapping` and `payload_hash` are pure and import nothing heavy, so the control plane can use them without touching
any store; every store or router import below happens inside a function.

An asset is identified by (kind, name):
  vyx_spaces, dashboards, alerts, jobs, agents, skills, ingestion, prep_flows, compute_policies   their unique name
                                      (jobs and dashboards may repeat a name in one environment: the oldest wins)
  queries, notebooks                  the workspace path, e.g. /Users/alice@example.com/Orders or /Shared/etl/load  (Git folders are excluded: Git owns them)
  docintel_projects                   the project name; docintel_schemas, docintel_taxonomies, docintel_policies the configuration name behind its project,
                                      `<project>/<name>` (escaped), or `<name>` for a workspace level one
  role_assignments                    `<principal kind>:<principal> | <role> | <effect>` at workspace scope of this environment (never administrative roles or account scope)
  dbt_files                           the posix path inside the dbt project, e.g. models/staging/orders.sql
  ai_governance_templates             the template name; ai_governance_assignments `<scope kind>:<scope>`: `workspace:*`, `space:<space name>`, `agent:<name>`, `endpoint:<alias>`

A payload is the environment neutral content of the asset. Ids, timestamps, owners, run history, last run state and
secrets are not part of it, and a reference to another asset is the object {"$ref": <kind>, "name": <name>} that
import resolves back to the target environment's id. `hash` is the sha256 of the canonical JSON of the payload.

Left out on purpose: dashboard subscription schedules (jobs tagged kind=dashboard-subscription; their subscribers are
environment specific), the e-mail subscribers of an alert (the same reason) and its SQL warehouse (an id of this environment),
upload pipelines (their files live in the source environment), row filters, column masks and model rules (only the Cedar
compute policies are promoted).
"""
from __future__ import annotations

import copy
import functools
import hashlib
import json
import os
import re
import uuid
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from app import retry
from app.paths import dbt_dir

KINDS: list[dict[str, str]] = [
    {"id": "queries", "label": "Saved queries", "description": "Saved SQL queries with their visualizations and compute choice."},
    {"id": "notebooks", "label": "Notebooks", "description": "Workspace notebooks (cells only, without outputs), identified by their folder path."},
    {"id": "dashboards", "label": "Dashboards", "description": "Dashboard drafts and, when published, the published snapshot."},
    {"id": "alerts", "label": "Alerts", "description": "Alert conditions, schedule and linked destinations. Needs the saved query it watches."},
    {"id": "jobs", "label": "Jobs and pipelines", "description": "Task graphs, parameters, triggers and notifications. Run history is not copied."},
    {"id": "vyx_spaces", "label": "Vyx spaces", "description": "Vyx space instructions, tables, example queries and benchmarks."},
    {"id": "agents", "label": "Agents", "description": "The latest configuration of each agent, saved as a new version."},
    {"id": "skills", "label": "Skills", "description": "Skill instructions, tool allow-list and Python tools, saved as a new version."},
    {"id": "dbt_files", "label": "dbt project files", "description": "Models, macros, seeds, tests, analyses, snapshots and dbt_project.yml. Never profiles or build output."},
    {"id": "ingestion", "label": "Ingestion pipelines", "description": "Database, REST, cloud and folder pipelines without their secrets."},
    {"id": "prep_flows", "label": "Data Prep flows", "description": "Visual Data Prep flow graphs."},
    {"id": "role_assignments", "label": "Role assignments", "description": "Who holds which role in this workspace, by person, service principal or group name. Roles are account-wide and not copied. Administrative roles and account-wide assignments are never promoted; the preview lists them with the reason."},
    {"id": "compute_policies", "label": "Compute policies", "description": "Cedar compute policies with their assignments."},
    {"id": "docintel_projects", "label": "Document Intelligence projects", "description": "Project settings and review queues, without documents, runs or results. Needs its schemas, taxonomies and policies."},
    {"id": "docintel_schemas", "label": "Document extraction schemas", "description": "Schemas with their whole version history, so version numbers match in every environment."},
    {"id": "docintel_taxonomies", "label": "Document taxonomies", "description": "Classification taxonomies with their whole version history. Trained models and labeled examples are not copied."},
    {"id": "docintel_policies", "label": "Document decision policies", "description": "Decision policies with their whole version history. Queues and jobs are matched by name."},
    {"id": "ai_governance_templates", "label": "AI governance templates", "description": "Custom AI governance templates with their whole version history. Built-in templates are never copied; a version is never rewritten."},
    {"id": "ai_governance_assignments", "label": "AI governance assignments", "description": "Which template applies to the workspace and to each Vyx space, agent or gateway endpoint. Needs the template and the space, agent or endpoint in the target."},
]
KIND_IDS = [k["id"] for k in KINDS]

# Dependencies decide the order work is done in: an alert needs its query, a job its notebook, an agent its skills.
_ORDER = ["queries", "notebooks", "dashboards", "vyx_spaces", "skills", "agents", "alerts", "jobs", "dbt_files", "ingestion",
          "prep_flows", "role_assignments", "compute_policies", "docintel_projects", "docintel_schemas", "docintel_taxonomies", "docintel_policies",
          "ai_governance_templates", "ai_governance_assignments"]

DBT_DIRS = ("models", "macros", "seeds", "tests", "analyses", "snapshots")
DBT_ROOT_FILES = ("dbt_project.yml",)
DBT_SKIP_PARTS = {"target", "logs", "dbt_packages", "dbt_modules", "__pycache__", "node_modules"}
DBT_SKIP_NAMES = {"profiles.yml", ".user.yml"}
DBT_MAX_BYTES = 1024 * 1024
SCHEDULE_TAG = "dashboard-subscription"


class AssetError(ValueError):
    """The asset cannot be read, written or removed; the message is shown as is."""


# ====================================================================== pure helpers

def payload_hash(payload: Any) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def _ref(kind: str, name: str | None, **extra: Any) -> dict[str, Any]:
    return {"$ref": kind, "name": name, **extra}


def _is_ref(value: Any, kind: str | None = None) -> bool:
    return isinstance(value, dict) and "$ref" in value and (kind is None or value["$ref"] == kind)


def _iso_ms(text: str | None) -> int | None:
    if not text:
        return None
    try:
        return int(datetime.fromisoformat(text).timestamp() * 1000)
    except ValueError:
        return None


def _message(e: BaseException) -> str:
    detail = getattr(e, "detail", None)  # HTTPException
    if detail is not None:
        return str(detail)
    if isinstance(e, KeyError):
        return f"missing field {e.args[0]!r}" if e.args else "missing field"
    if isinstance(e, LookupError) and e.args:
        return str(e.args[0])
    return str(e) or e.__class__.__name__


def _try(fn: Callable[..., Any], *args: Any) -> Any:
    """A lookup of an id that may dangle: None when the object is gone."""
    try:
        return fn(*args)
    except Exception:  # noqa: BLE001 - stores raise their own NotFound types; a dangling reference just has no name
        return None


def _obj(value: Any, what: str = "payload") -> dict[str, Any]:
    if not isinstance(value, dict):
        raise AssetError(f"the {what} must be an object")
    return value


def _text(value: Any, default: str = "") -> str:
    return default if value is None else str(value)


def _opt_text(value: Any) -> str | None:
    return None if value is None else str(value)


def _json(value: Any) -> Any:
    """A deep copy that is guaranteed to be plain JSON (and so hashes the same everywhere)."""
    return json.loads(json.dumps(value, ensure_ascii=False))


# ====================================================================== mapping

_DEDICATED = {"engine": "engine", "engine_name": "engine", "warehouse": "warehouse", "warehouse_id": "warehouse",
              "warehouse_name": "warehouse", "catalog": "catalog", "catalog_name": "catalog", "schema": "schema", "schema_name": "schema"}
_IDENTITY_KEYS = {"task_key", "depends_on", "outcomes"}  # names that tie the parts of one payload together
_UNMAPPED = {"role_assignments", "ai_governance_templates", "ai_governance_assignments"}  # who holds a role is an identity, not a label: a find/replace rule must never move a grant to another person or role; policy text and the names of scopes are not SQL names either
_YAML_KEY = re.compile(r"(?im)^(?P<pre>[ \t]*(?:-[ \t]+)?(?P<key>database|catalog|schema)[ \t]*:[ \t]*[\"']?)(?P<val>[^\s\"'#]+)(?P<post>[\"']?[ \t]*(?:#.*)?)$")


class _Mapping:
    def __init__(self, mapping: dict[str, Any] | None) -> None:
        m = mapping if isinstance(mapping, dict) else {}

        def table(key: str) -> dict[str, str]:
            v = m.get(key)
            return {str(k): str(x) for k, x in v.items()} if isinstance(v, dict) else {}

        self.groups = {k: table(k) for k in ("engine", "warehouse", "catalog", "schema")}
        self.text = [(str(r["find"]), str(r.get("replace", ""))) for r in (m.get("text") or []) if isinstance(r, dict) and r.get("find")]
        # `dev_cat.x`, `"dev_cat".x` and `cat.dev_schema.x`: a name followed by a dot. A catalog wins over a schema of the same name.
        self.qualifiers = {k.lower(): v for k, v in {**self.groups["schema"], **self.groups["catalog"]}.items()}
        self.qualifier_re = None
        if self.qualifiers:
            names = "|".join(re.escape(n) for n in sorted(self.qualifiers, key=len, reverse=True))
            self.qualifier_re = re.compile(r"(?<![\w$])(?P<q1>[\"`\[]?)(?P<n>" + names + r")(?P<q2>[\"`\]]?)(?![\w$])(?=\s*\.)", re.IGNORECASE)
        self.active = any(self.groups.values()) or bool(self.text)

    def string(self, key: str | None, value: str, plain: bool) -> str:
        if not plain and key in _DEDICATED:
            value = self.groups[_DEDICATED[key]].get(value, value)  # a dedicated field holds exactly one name
        elif not plain:
            if self.qualifier_re is not None:
                value = self.qualifier_re.sub(lambda m: m["q1"] + self.qualifiers[m["n"].lower()] + m["q2"], value)
            if self.groups["catalog"] or self.groups["schema"]:
                value = _YAML_KEY.sub(self._yaml, value)
        for find, replace in self.text:
            value = value.replace(find, replace)
        return value

    def _yaml(self, m: re.Match[str]) -> str:
        group = "schema" if m["key"].lower() == "schema" else "catalog"
        return m["pre"] + self.groups[group].get(m["val"], m["val"]) + m["post"]

    def walk(self, node: Any, key: str | None, plain: bool) -> Any:
        if isinstance(node, str):
            return self.string(key, node, plain)
        if isinstance(node, list):
            return [self.walk(v, None, plain) for v in node]
        if isinstance(node, dict):
            if "$ref" in node:
                return copy.deepcopy(node)
            return {k: copy.deepcopy(v) if k in _IDENTITY_KEYS else self.walk(v, k, plain) for k, v in node.items()}
        return node

    def payload(self, kind: str, payload: Any) -> Any:
        if not isinstance(payload, dict) or kind in _UNMAPPED:
            return copy.deepcopy(payload)
        out: dict[str, Any] = {}
        for k, v in payload.items():
            if kind == "ingestion" and k == "source":  # the system being read from is not part of this workspace's namespaces
                out[k] = self.walk(v, k, True)
            elif kind in ("docintel_schemas", "docintel_taxonomies") and k == "versions":  # prompts and regular expressions are text, never SQL names
                out[k] = self.walk(v, k, True)
            elif kind == "vyx_spaces" and k == "tables" and isinstance(v, list):
                out[k] = [[self.string("schema", p[0], False), *[self.string(None, str(x), True) for x in p[1:]]] if isinstance(p, list) and p and isinstance(p[0], str)
                          else self.walk(p, None, False) for p in v]
            else:
                out[k] = self.walk(v, k, False)
        return out


def apply_mapping(items: list[dict[str, Any]], mapping: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Rewrites environment specific references in every item's payload and returns new items with a recomputed `hash`.

    Engine, warehouse, catalog and schema values in their dedicated fields are replaced when they equal a mapped name.
    Strings that hold SQL or configuration get word-boundary aware qualifier rewrites (`dev_cat.` and `dev_cat.dev_schema.`,
    quoted or not, and `database:`/`catalog:`/`schema:` lines of YAML), then the plain find/replace rules in order.
    References to other assets, task keys and the item name are left alone. Pure: no store access, inputs are not modified."""
    m = _Mapping(mapping)
    out = []
    for item in items:
        payload = m.payload(item.get("kind", ""), item.get("payload")) if m.active else copy.deepcopy(item.get("payload"))
        out.append({**item, "payload": payload, "hash": payload_hash(payload)})
    return out


# ====================================================================== handlers

_scan: ContextVar[dict[Any, Any] | None] = ContextVar("asset_scan", default=None)


def _scan_cached(fn: Callable[[Any], Any]) -> Callable[[Any], Any]:
    """Within one list or export the store scan behind a handler is done once instead of once per asset."""
    @functools.wraps(fn)
    def wrapper(self: Any) -> Any:
        cache = _scan.get()
        if cache is None:
            return fn(self)
        key = (self.kind, fn.__name__)
        if key not in cache:
            cache[key] = fn(self)
        return cache[key]
    return wrapper



class _Handler:
    kind = ""

    def names(self) -> list[tuple[str, int | None]]:
        """(name, updated_at in epoch ms) of every asset, one entry per name."""
        raise NotImplementedError

    def get(self, name: str) -> dict[str, Any] | None:
        """The normalized payload of the asset, None when it does not exist."""
        raise NotImplementedError

    def normalize(self, payload: Any) -> dict[str, Any]:
        """The incoming payload in the exact shape `get` returns (unknown keys dropped, defaults filled). Raises AssetError."""
        raise NotImplementedError

    def put(self, name: str, payload: dict[str, Any], existing: dict[str, Any] | None, actor: str) -> None:
        raise NotImplementedError

    def remove(self, name: str) -> None:
        raise NotImplementedError

    def dependencies(self, payload: dict[str, Any]) -> set[str]:
        """Names of other assets of the same kind this payload needs to exist first."""
        return set()

    def finish(self, name: str, payload: dict[str, Any]) -> None:
        """Runs once for every asset written, after all assets of the bundle were written (see `_finish`). Most assets need nothing more."""

    def restore(self, name: str, payload: dict[str, Any], existing: dict[str, Any] | None, actor: str) -> None:
        """Puts an asset back to what it was before a promotion changed it (see `restore_assets`). Most assets simply take the old content again."""
        self.put(name, payload, existing, actor)

    def excluded(self) -> list[dict[str, str]]:
        """What promotion deliberately leaves out of this kind, as [{kind, name, reason}], so the preview can say why it is missing."""
        return []


def _first_by_name(rows: list[dict[str, Any]], key: str = "name") -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for r in rows:  # rows are ordered oldest first
        out.setdefault(r[key], r)
    return out


# ---------------------------------------------------------------------- queries

# The signed-in person behind a promotion request (None: trusted code such as a check script). Notebooks, queries and dashboards they cannot view are not
# listed, exported or pointed at, and one they cannot edit is not overwritten, so promotion never reads or changes more than the person could in the workspace.
_viewer: ContextVar[dict[str, Any] | None] = ContextVar("asset_viewer", default=None)


def _held(kind: str, ids: list[str], level: str = "CAN_VIEW") -> set[str]:
    who = _viewer.get()
    if who is None:
        return set(ids)
    from app.auth import rbac
    return rbac.visible(who["id"], kind, ids, level)


def _require_level(kind: str, node_id: str, level: str, what: str) -> None:
    if node_id not in _held(kind, [node_id], level):
        raise AssetError(f"you cannot change {what}: it needs {level} on it")


def _child(parent_id: str, name: str) -> dict[str, Any] | None:
    from app.stores import workspace as ws
    return next((i for i in ws.list_nodes(view="folder", parent_id=parent_id)["items"] if i["name"].lower() == name.lower()), None)


def _ensure_parent(path: str, what: str, actor: str) -> tuple[str, str]:
    """(id of the folder that holds `path`, the item's own name). Missing folders are created. A path starts with /Home (the importing person's own home), /Shared, or
    /Users/<username> (that person's home, which the importing person must be allowed to change)."""
    from app.stores import workspace as ws
    parts = path.strip("/").split("/") if path.startswith("/") else []
    if parts and parts[0] == "Users" and len(parts) >= 3 and parts[1].strip():
        parent, rest = ws.ensure_home(parts[1]), parts[2:]
    elif parts and parts[0] == "Home":
        parent, rest = ws.ensure_home(actor), parts[1:]
    elif parts and parts[0] == "Shared":
        parent, rest = ws.SHARED_ID, parts[1:]
    else:
        rest = []
    if not rest or any(not x.strip() for x in parts):
        raise AssetError(f"a {what} path looks like /Home/folder/name, /Shared/folder/name or /Users/<username>/folder/name")
    for folder in rest[:-1]:
        child = _child(parent, folder)
        if child is None:
            parent = ws.create(parent, folder, "folder", owner=actor)["id"]
        elif child["kind"] != "folder":
            raise AssetError(f"'{folder}' in {path} is not a folder")
        else:
            _require_level("folder", child["id"], "CAN_EDIT", f"the folder '{folder}'")
            parent = child["id"]
    return parent, rest[-1]



class _Queries(_Handler):
    kind = "queries"

    @_scan_cached
    def _rows(self) -> dict[str, dict[str, Any]]:
        from app.stores import queries
        rows = queries.list_all(text=None, owner=None, favorite=False, modified_since=None, sort="created", descending=False)
        shown = _held("query", [q["id"] for q in rows])
        return {q["path"]: q for q in rows if q["id"] in shown and not q["path"].startswith("/Git folders/")}

    def names(self):
        return [(n, _iso_ms(r["updated_at"])) for n, r in self._rows().items()]

    def get(self, name):
        row = self._rows().get(name)
        return self._payload(row) if row else None

    def _payload(self, q: dict[str, Any]) -> dict[str, Any]:
        from app.stores import compute, query_assets
        choice = query_assets.get_compute(q["id"])
        compute_ref: dict[str, Any] | None = None
        if choice and choice.startswith("engine:"):
            compute_ref = {"engine": choice[len("engine:"):]}
        elif choice and choice.startswith("wh:"):
            wh = _try(compute.get_warehouse, choice[len("wh:"):])
            compute_ref = {"warehouse": wh["name"]} if wh else None
        return {"statement": q["statement"], "engine": q["engine"], "schema_name": q["schema_name"], "parameters": _json(q["parameters"]),
                "tags": list(q["tags"]), "compute": compute_ref,
                "visualizations": [{"name": v["name"], "type": v["type"], "config": _json(v["config"])}
                                   for v in query_assets.list_visualizations(q["id"])]}

    def normalize(self, payload):
        p = _obj(payload)
        compute_ref = p.get("compute")
        if compute_ref is not None:
            compute_ref = _obj(compute_ref, "compute choice")
            compute_ref = {"engine": str(compute_ref["engine"])} if compute_ref.get("engine") else (
                {"warehouse": str(compute_ref["warehouse"])} if compute_ref.get("warehouse") else None)
        return {"statement": _text(p["statement"]), "engine": _opt_text(p.get("engine")), "schema_name": _opt_text(p.get("schema_name")),
                "parameters": _json(p.get("parameters") or {}), "tags": [str(t) for t in p.get("tags") or []], "compute": compute_ref,
                "visualizations": [{"name": str(v["name"]), "type": str(v["type"]), "config": _json(v.get("config") or {})}
                                   for v in p.get("visualizations") or []]}

    def put(self, name, p, existing, actor):
        from app.stores import compute, queries, query_assets
        row = self._rows().get(name)
        if row is None:
            parent, leaf = _ensure_parent(name, "query", actor)
            clash = _child(parent, leaf)
            if clash is not None:
                raise AssetError(f"'{leaf}' already exists in that folder and is not a query")
            row = queries.create(name=leaf, statement=p["statement"], engine=p["engine"], schema_name=p["schema_name"],
                                 parameters=p["parameters"], owner=actor, tags=p["tags"], parent_id=parent)
        else:
            _require_level("query", row["id"], "CAN_EDIT", f"the query '{name}'")
            queries.update(row["id"], {"statement": p["statement"], "engine": p["engine"], "schema_name": p["schema_name"],
                                       "parameters": p["parameters"], "tags": p["tags"]})
        qid = row["id"]
        query_assets.add_version(qid, p["statement"], actor)
        current = [{"name": v["name"], "type": v["type"], "config": _json(v["config"])} for v in query_assets.list_visualizations(qid)]
        if current != p["visualizations"]:
            for v in query_assets.list_visualizations(qid):
                query_assets.delete_visualization(qid, v["id"])
            for v in p["visualizations"]:
                query_assets.create_visualization(qid, v["name"], v["type"], v["config"])
        choice = None
        if p["compute"] and "engine" in p["compute"]:
            choice = "engine:" + p["compute"]["engine"]
        elif p["compute"]:
            wh = next((w for w in compute.list_warehouses() if w["name"] == p["compute"]["warehouse"]), None)
            choice = "wh:" + wh["id"] if wh else None
        if choice:
            query_assets.set_compute(qid, choice)
        elif query_assets.get_compute(qid) is not None:
            query_assets.clear_compute(qid)

    def remove(self, name):
        from app.stores import workspace as ws
        row = self._rows().get(name)
        if row is not None:
            _require_level("query", row["id"], "CAN_EDIT", f"the query '{name}'")
            ws.purge(row["id"])  # also removes the visualizations, comments and compute choice kept for the query


# ---------------------------------------------------------------------- notebooks

class _Notebooks(_Handler):
    kind = "notebooks"

    @_scan_cached
    def _nodes(self) -> dict[str, dict[str, Any]]:
        from app.stores import workspace as ws
        items = ws.list_nodes(view="folder", parent_id=ws.ROOT_ID, kind="notebook", recursive=True)["items"]
        shown = _held("notebook", [i["id"] for i in items])
        return {i["path"]: i for i in items if i["id"] in shown and not i["path"].startswith("/Git folders/")}

    def names(self):
        return [(p, n["updated_at"]) for p, n in self._nodes().items()]

    def get(self, name):
        node = self._nodes().get(name)
        if node is None:
            return None
        from app.stores import workspace as ws
        return self._payload(ws.get_node(node["id"])["content"])

    @staticmethod
    def _payload(content: Any) -> dict[str, Any]:
        content = content if isinstance(content, dict) else {}
        language = content.get("language") if content.get("language") in ("python", "sql") else "python"
        cells = []
        for c in content.get("cells") or []:
            if isinstance(c, dict):
                lang = c.get("language") if c.get("language") in ("python", "sql", "markdown") else language
                cells.append({"language": lang, "source": _text(c.get("source"))})
        return {"language": language, "cells": cells}

    def normalize(self, payload):
        p = _obj(payload)
        if p.get("language") not in ("python", "sql"):
            raise AssetError("a notebook language is python or sql")
        return self._payload({"language": p["language"], "cells": p.get("cells")})

    def put(self, name, p, existing, actor):
        from app.stores import workspace as ws
        parent, leaf = _ensure_parent(name, "notebook", actor)
        node = _child(parent, leaf)
        if node is not None and node["kind"] != "notebook":
            raise AssetError(f"'{leaf}' already exists in that folder and is not a notebook")
        if node is not None:
            _require_level("notebook", node["id"], "CAN_EDIT", f"the notebook '{leaf}'")
        node_id = node["id"] if node else ws.create(parent, leaf, "notebook", p["language"], owner=actor)["id"]
        ws.save_content(node_id, {"language": p["language"], "cells": [
            {"id": uuid.uuid4().hex[:8], "language": c["language"], "source": c["source"], "output": None} for c in p["cells"]]})

    def remove(self, name):
        from app.stores import workspace as ws
        node = self._nodes().get(name)
        if node is not None:
            _require_level("notebook", node["id"], "CAN_EDIT", f"the notebook '{name}'")
            ws.purge(node["id"])


# ---------------------------------------------------------------------- dashboards

class _Dashboards(_Handler):
    kind = "dashboards"

    @_scan_cached
    def _rows(self) -> dict[str, dict[str, Any]]:
        from app.stores import dashboards
        rows = dashboards.list_dashboards(sort="created_at", order="asc")
        shown = _held("dashboard", [d["id"] for d in rows])
        return _first_by_name([d for d in rows if d["id"] in shown])

    def names(self):
        return [(n, r["updated_at"]) for n, r in self._rows().items()]

    def get(self, name):
        row = self._rows().get(name)
        if row is None:
            return None
        from app.stores import dashboards
        full = dashboards.get(row["id"])
        published = {"definition": _json(full["published_definition"]), "credentials": full["credentials"]} if full["published_definition"] is not None else None
        return {"draft": _json(full["draft"]), "published": published}

    def normalize(self, payload):
        p = _obj(payload)
        published = p.get("published")
        if published is not None:
            published = _obj(published, "published snapshot")
            published = {"definition": _json(_obj(published["definition"], "published definition")), "credentials": published.get("credentials") or "publisher"}
        return {"draft": _json(_obj(p["draft"], "draft")), "published": published}

    def put(self, name, p, existing, actor):
        from app.stores import dashboards
        row = self._rows().get(name)
        if row is None:
            row = dashboards.create(name, p["draft"], owner=actor)
        else:
            _require_level("dashboard", row["id"], "CAN_EDIT", f"the dashboard '{name}'")
            dashboards.save_draft(row["id"], p["draft"])
        dash_id, pub = row["id"], p["published"]
        if pub is None:
            if row["published"]:
                dashboards.unpublish(dash_id)
            return
        # `publish` snapshots the current draft, so the snapshot is staged through the draft when the two differ.
        differs = pub["definition"] != p["draft"]
        if differs:
            dashboards.save_draft(dash_id, pub["definition"])
        try:
            dashboards.publish(dash_id, pub["credentials"], False)
        finally:
            if differs:
                dashboards.save_draft(dash_id, p["draft"])

    def remove(self, name):
        from app import dashboard_lifecycle
        row = self._rows().get(name)
        if row is None:
            return
        _require_level("dashboard", row["id"], "CAN_EDIT", f"the dashboard '{name}'")
        dashboard_lifecycle.purge(row["id"])  # its schedules, viewer list and access list go with it


# ---------------------------------------------------------------------- alerts

class _Alerts(_Handler):
    kind = "alerts"
    OPERATORS = (">", ">=", "<", "<=", "==", "!=", "is_null", "is_not_null")
    AGGREGATIONS = ("first", "sum", "avg", "count", "count_distinct", "min", "max", "median", "stddev")

    @_scan_cached
    def _rows(self) -> dict[str, dict[str, Any]]:
        from app.stores import alerts
        rows = sorted(alerts.list_all(text=None, state=None, owner=None), key=lambda a: (a["created_at"], a["id"]))
        return _first_by_name(rows)

    def names(self):
        return [(n, _iso_ms(r["updated_at"])) for n, r in self._rows().items()]

    def get(self, name):
        a = self._rows().get(name)
        if a is None:
            return None
        from app.stores import alerts, destinations, queries
        q = queries.get(a["query_id"])
        linked = []
        for did in alerts.linked_destination_ids(a["id"]):
            d = _try(destinations.get, did)
            if d:
                linked.append(d["name"])
        return {"query": _ref("queries", q["path"] if q else None), "column_name": a["column_name"], "aggregation": a["aggregation"], "operator": a["operator"],
                "threshold": a["threshold"], "threshold_column": a["threshold_column"], "threshold_aggregation": a["threshold_aggregation"], "empty_state": a["empty_state"],
                "schedule_cron": a["schedule_cron"], "schedule_timezone": a["schedule_timezone"], "paused": a["paused"],
                "notify_subject": a["notify_subject"], "notify_body": a["notify_body"], "notify_frequency": a["notify_frequency"],
                "retrigger_seconds": a["retrigger_seconds"], "notify_on_ok": a["notify_on_ok"],
                "destinations": [_ref("destination", n) for n in sorted(linked)]}

    def normalize(self, payload):
        p = _obj(payload)
        if not _is_ref(p.get("query"), "queries"):
            raise AssetError("an alert needs the query it watches")
        retrigger = p.get("retrigger_seconds")
        column = _opt_text(p.get("threshold_column"))  # a threshold is a static value or a column of the result, never both
        return {"query": _ref("queries", p["query"].get("name")), "column_name": _opt_text(p.get("column_name")), "operator": _text(p["operator"]),
                "threshold": None if column else _opt_text(p.get("threshold")), "threshold_column": column,
                "threshold_aggregation": _text(p.get("threshold_aggregation"), "first") if column else "first",
                "empty_state": _text(p.get("empty_state"), "UNKNOWN"), "aggregation": _text(p.get("aggregation"), "first"),
                "schedule_cron": _opt_text(p.get("schedule_cron")), "schedule_timezone": _text(p.get("schedule_timezone"), "UTC"), "paused": bool(p.get("paused", False)),
                "notify_subject": _opt_text(p.get("notify_subject")), "notify_body": _opt_text(p.get("notify_body")),
                "notify_frequency": _text(p.get("notify_frequency"), "once"), "retrigger_seconds": None if retrigger is None else int(retrigger),
                "notify_on_ok": bool(p.get("notify_on_ok", False)),
                "destinations": sorted((_ref("destination", d.get("name")) for d in p.get("destinations") or [] if _is_ref(d, "destination")),
                                       key=lambda r: r["name"] or "")}

    def put(self, name, p, existing, actor):
        from app import notifier
        from app.stores import alerts, destinations
        query = _Queries()._rows().get(p["query"]["name"] or "")
        if query is None:
            raise AssetError(f"the query '{p['query']['name']}' does not exist in this environment")
        if p["operator"] not in self.OPERATORS:
            raise AssetError(f"operator must be one of {', '.join(self.OPERATORS)}")
        if p["empty_state"] not in ("UNKNOWN", "OK", "TRIGGERED", "ERROR"):
            raise AssetError("empty_state must be UNKNOWN, OK, TRIGGERED or ERROR")
        if p["aggregation"] not in self.AGGREGATIONS:
            raise AssetError(f"aggregation must be one of {', '.join(self.AGGREGATIONS)}")
        if p["threshold_aggregation"] not in self.AGGREGATIONS:
            raise AssetError(f"threshold_aggregation must be one of {', '.join(self.AGGREGATIONS)}")
        if p["notify_frequency"] not in ("once", "always", "interval"):
            raise AssetError("notify_frequency must be once, always or interval")
        if p["notify_frequency"] == "interval" and not p["retrigger_seconds"]:
            raise AssetError("retrigger_seconds is required when notify_frequency is interval")
        if p["operator"] not in ("is_null", "is_not_null") and not (p["threshold_column"] or (p["threshold"] or "").strip()):
            raise AssetError("A threshold is required for this condition: a static value or a column of the query result")
        if p["schedule_cron"] is not None:
            from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
            from app.cron import parse_cron
            try:
                parse_cron(p["schedule_cron"])
                ZoneInfo(p["schedule_timezone"])
            except (ValueError, ZoneInfoNotFoundError) as e:
                raise AssetError(f"Schedule: {e}")
        notifier.validate_template(p["notify_subject"], "Message subject")
        notifier.validate_template(p["notify_body"], "Message body")
        fields = {"query_id": query["id"], "column_name": p["column_name"], "aggregation": p["aggregation"], "operator": p["operator"], "threshold": p["threshold"],
                  "threshold_column": p["threshold_column"], "threshold_aggregation": p["threshold_aggregation"],
                  "empty_state": p["empty_state"], "schedule_cron": p["schedule_cron"], "schedule_timezone": p["schedule_timezone"], "paused": p["paused"],
                  "notify_subject": p["notify_subject"], "notify_body": p["notify_body"], "notify_frequency": p["notify_frequency"],
                  "retrigger_seconds": p["retrigger_seconds"] if p["notify_frequency"] == "interval" else None, "notify_on_ok": p["notify_on_ok"]}
        row = self._rows().get(name)
        if row is None:
            row = alerts.create(name=name, owner=actor, **fields)
        else:
            alerts.update(row["id"], fields)
        by_name = {d["name"]: d["id"] for d in destinations.list_all()}
        alerts.set_linked_destinations(row["id"], [by_name[d["name"]] for d in p["destinations"] if d["name"] in by_name])

    def remove(self, name):
        from app.stores import alerts
        row = self._rows().get(name)
        if row is not None:
            alerts.delete(row["id"])


# ---------------------------------------------------------------------- jobs

class _Jobs(_Handler):
    kind = "jobs"

    @_scan_cached
    def _all(self) -> dict[str, dict[str, Any]]:
        from app.stores import jobs
        rows = sorted((j for j in jobs.list_jobs() if j["tags"].get("kind") != SCHEDULE_TAG), key=lambda j: j["id"])
        return _first_by_name(rows)

    @_scan_cached
    def _rows(self) -> dict[str, dict[str, Any]]:
        """The jobs the exporting person may read: a job's task settings can hold credentials, so listing and exporting need CAN_MANAGE, as opening the job does."""
        every = self._all()
        shown = _held("job", [str(r["id"]) for r in every.values()], "CAN_MANAGE")
        return {n: r for n, r in every.items() if str(r["id"]) in shown}

    def names(self):
        return [(n, r["updated_at"]) for n, r in self._rows().items()]

    def get(self, name):
        j = self._rows().get(name)
        return self._payload(j) if j else None

    def _payload(self, j: dict[str, Any]) -> dict[str, Any]:
        from app.stores import destinations
        notify = j.get("notifications") or {}
        dests = []
        for d in notify.get("destinations") or []:
            row = _try(destinations.get, d["destination_id"])
            if row:
                dests.append({"destination": _ref("destination", row["name"]), "events": list(d["events"])})
        dests.sort(key=lambda d: d["destination"]["name"])
        return {"description": j["description"], "kind": j["kind"], "tasks": [self._export_task(t) for t in j["tasks"]],
                "schedule": _json(j["schedule"]), "continuous": _json(j["continuous"]), "file_arrival": _json(j["file_arrival"]),
                "parameters": _json(j["parameters"]),
                "notifications": {"destinations": dests, "mute_skipped": bool(notify.get("mute_skipped")), "mute_canceled": bool(notify.get("mute_canceled"))},
                "tags": _json(j["tags"]), "max_concurrent": j["max_concurrent"], "default_retry": _json(j.get("default_retry")), "timeout_seconds": int(j.get("timeout_seconds") or 0)}

    @staticmethod
    def _export_config(task_type: str, cfg: dict[str, Any]) -> dict[str, Any]:
        """A task's configuration with the workspace objects it points at named instead of numbered, so it can be created in another environment."""
        from app.stores import cloud, dashboards, destinations, git, jobs, serverless, workspace
        if task_type == "notebook" and "notebook_id" in cfg:
            node_id = cfg.pop("notebook_id")
            node = _try(workspace.get_node, node_id) if _held("notebook", [node_id]) else None  # a notebook the exporter cannot view is left unnamed
            cfg["notebook"] = _ref("notebooks", node["path"] if node else None)
        elif task_type == "run_job":
            job = _try(jobs.get_job, int(cfg.pop("job_id")))
            cfg["job"] = _ref("jobs", job["name"] if job else None)
        elif task_type == "dashboard":
            dash_id = cfg.pop("dashboard_id")
            dash = _try(dashboards.summary, dash_id) if _held("dashboard", [dash_id]) else None
            cfg["dashboard"] = _ref("dashboards", dash["name"] if dash else None)
            subs = []
            for s in cfg.get("subscribers") or []:
                d = None if "@" in s else _try(destinations.get, s)
                subs.append(_ref("destination", d["name"]) if d else s)
            cfg["subscribers"] = subs
        elif task_type == "for_each":  # the task it loops over is exported like any task of its own
            cfg["task"] = {**cfg["task"], "config": _Jobs._export_config(cfg["task"]["type"], _json(cfg["task"]["config"]))}
        run_on = cfg.get("run_on")
        if isinstance(run_on, dict):
            if "host" in run_on:
                conn = _try(cloud.get_connection, run_on["host"])
                cfg["run_on"] = {"host": _ref("host", conn["name"] if conn else None), "dbt_target": run_on.get("dbt_target")}
            elif "serverless" in run_on:
                pool = _try(serverless.get_pool, run_on["serverless"])
                cfg["run_on"] = {"serverless": _ref("serverless_pool", pool["name"] if pool else None), "dbt_target": run_on.get("dbt_target")}
        source = cfg.get("source")
        if isinstance(source, dict) and "repo_id" in source:
            repo = _try(git.get_repo, source["repo_id"])
            cfg["source"] = {"type": "git", "repo": _ref("git_repo", repo["name"] if repo else None), "branch": source.get("branch"), "path": source.get("path")}
        return cfg

    @staticmethod
    def _export_task(t: dict[str, Any]) -> dict[str, Any]:
        cfg = _Jobs._export_config(t["type"], _json(t["config"]))
        task = {"task_key": t["task_key"], "type": t["type"], "description": t["description"], "depends_on": list(t["depends_on"]),
                "retries": t["retries"], "retry": _json(t.get("retry")), "run_if": t["run_if"], "outcomes": dict(t["outcomes"]),
                "timeout_seconds": t["timeout_seconds"], "config": cfg}
        if t.get("position"):
            task["position"] = {"x": t["position"]["x"], "y": t["position"]["y"]}
        return task

    def normalize(self, payload):
        p = _obj(payload)
        tasks = []
        for t in p.get("tasks") or []:
            task = {"task_key": str(t["task_key"]), "type": str(t["type"]), "description": _text(t.get("description")),
                    "depends_on": [str(d) for d in t.get("depends_on") or []], "retries": None if t.get("retries") is None else int(t["retries"]),
                    "retry": _json(t["retry"]) if "retry" in t else (retry.IMMEDIATE.model_dump() if t.get("retries") else None),  # payloads from before policies: immediate retries
                    "run_if": _text(t.get("run_if"), "all_success"), "outcomes": {str(k): str(v) for k, v in (t.get("outcomes") or {}).items()},
                    "timeout_seconds": int(t.get("timeout_seconds") or 0), "config": _json(_obj(t.get("config") or {}, "task config"))}
            if t.get("position"):
                task["position"] = {"x": t["position"]["x"], "y": t["position"]["y"]}
            tasks.append(task)
        notify = p.get("notifications") or {}
        dests = [{"destination": _ref("destination", d["destination"].get("name")), "events": [str(e) for e in d.get("events") or []]}
                 for d in notify.get("destinations") or [] if _is_ref(d.get("destination"), "destination")]
        dests.sort(key=lambda d: d["destination"]["name"] or "")
        return {"description": _text(p.get("description")), "kind": _text(p.get("kind"), "job"), "tasks": tasks,
                "schedule": _json(p.get("schedule")), "continuous": _json(p.get("continuous")), "file_arrival": _json(p.get("file_arrival")),
                "parameters": _json(p.get("parameters") or []),
                "notifications": {"destinations": dests, "mute_skipped": bool(notify.get("mute_skipped")), "mute_canceled": bool(notify.get("mute_canceled"))},
                "tags": {str(k): str(v) for k, v in (p.get("tags") or {}).items()}, "max_concurrent": int(p.get("max_concurrent") or 1),
                "default_retry": _json(p.get("default_retry")), "timeout_seconds": int(p.get("timeout_seconds") or 0)}

    def dependencies(self, payload):
        from app import job_tasks
        return {t["config"]["job"]["name"] for t in job_tasks.with_nested(payload.get("tasks", [])) if t.get("type") == "run_job" and _is_ref(t["config"].get("job")) and t["config"]["job"].get("name")}

    @staticmethod
    def _need(index: dict[str, Any], ref: Any, what: str) -> Any:
        name = ref.get("name") if _is_ref(ref) else None
        if name is None or name not in index:
            raise AssetError(f"the {what} '{name}' does not exist in this environment")
        return index[name]

    def _resolve_config(self, task_type: str, cfg: dict[str, Any], index: dict[str, Any]) -> None:
        """Turn the names in a task's configuration back into this environment's ids, in place."""
        if "notebook" in cfg:
            cfg["notebook_id"] = self._need(index["notebooks"], cfg.pop("notebook"), "notebook")
        if "job" in cfg:
            cfg["job_id"] = self._need(index["jobs"], cfg.pop("job"), "job")
        if "dashboard" in cfg:
            cfg["dashboard_id"] = self._need(index["dashboards"], cfg.pop("dashboard"), "dashboard")
            cfg["subscribers"] = [self._need(index["destinations"], s, "destination") if _is_ref(s) else s for s in cfg.get("subscribers") or []]
        if task_type == "for_each":
            self._resolve_config(cfg["task"]["type"], cfg["task"]["config"], index)
        run_on = cfg.get("run_on")
        if isinstance(run_on, dict):
            if _is_ref(run_on.get("host")):
                cfg["run_on"] = {"host": self._need(index["hosts"], run_on["host"], "host"), "dbt_target": run_on.get("dbt_target")}
            elif _is_ref(run_on.get("serverless")):
                cfg["run_on"] = {"serverless": self._need(index["pools"], run_on["serverless"], "serverless pool"), "dbt_target": run_on.get("dbt_target")}
        source = cfg.get("source")
        if isinstance(source, dict) and "repo" in source:
            cfg["source"] = {"type": "git", "repo_id": self._need(index["repos"], source["repo"], "Git folder"), "branch": source.get("branch"), "path": source.get("path")}

    def _resolve_task(self, t: dict[str, Any], index: dict[str, Any]) -> dict[str, Any]:
        task = copy.deepcopy(t)
        self._resolve_config(task["type"], task["config"], index)
        return task

    def _index(self) -> dict[str, Any]:
        from app.stores import cloud, destinations, git, serverless
        return {
            "notebooks": {p: n["id"] for p, n in _Notebooks()._nodes().items()},
            "jobs": {n: str(r["id"]) for n, r in self._rows().items()},
            "dashboards": {n: r["id"] for n, r in _Dashboards()._rows().items()},
            "destinations": {d["name"]: d["id"] for d in destinations.list_all()},
            "hosts": {c["name"]: c["id"] for c in cloud.list_connections("custom")},
            "pools": {p["name"]: p["id"] for p in serverless.list_pools()},
            "repos": {r["name"]: r["id"] for r in git.list_repos()},
        }

    def put(self, name, p, existing, actor):
        from app.routers import jobs as jr
        from app.stores import jobs as store
        index = self._index()
        dests = []
        for d in p["notifications"]["destinations"]:
            did = index["destinations"].get(d["destination"]["name"])
            if did:
                dests.append({"destination_id": did, "events": d["events"]})
        body = {"name": name, "description": p["description"], "kind": p["kind"], "schedule": p["schedule"], "continuous": p["continuous"],
                "file_arrival": p["file_arrival"], "parameters": p["parameters"], "tags": p["tags"], "max_concurrent": p["max_concurrent"],
                "default_retry": p["default_retry"], "timeout_seconds": p.get("timeout_seconds", 0),
                "notifications": {"destinations": dests, "mute_skipped": p["notifications"]["mute_skipped"], "mute_canceled": p["notifications"]["mute_canceled"]},
                "tasks": [self._resolve_task(t, index) for t in p["tasks"]]}
        for t in jr.job_tasks.with_nested(body["tasks"]):
            if t["type"] == "run_job":
                t["config"]["job_id"] = int(t["config"]["job_id"])
        try:
            job_in = jr.JobIn.model_validate(body)
        except ValueError as e:
            raise AssetError(_pydantic_message(e)) from e
        row = self._all().get(name)
        who = _viewer.get()
        try:
            data = jr._normalize(job_in, row["id"] if row else None, row)
            if who is not None:
                jr._require_code(who, jr._stored_types(data["tasks"]))
                jr._require_references(who, data["tasks"], row["tasks"] if row else None)
        except Exception as e:  # HTTPException from the jobs router carries the user message in .detail
            raise AssetError(_message(e)) from e
        if row is None:
            data["owner"] = actor
            store.create_job(data)
        else:
            _require_level("job", str(row["id"]), "CAN_MANAGE", f"the job '{name}'")  # the job runs as its owner: changing it takes CAN_MANAGE
            if data["kind"] != row["kind"]:
                raise AssetError("a job cannot change between job and pipeline")
            store.update_job(row["id"], data)

    def remove(self, name):
        from app.routers import jobs as jr
        from app.stores import git, ml
        from app.stores import jobs as store
        row = self._all().get(name)
        if row is None:
            return
        _require_level("job", str(row["id"]), "CAN_MANAGE", f"the job '{name}'")
        for run_id in store.run_ids_by_status(store.ACTIVE_RUN):
            run = store.get_run(run_id)
            if run and run["job_id"] == row["id"] and run_id in jr.CTL:
                raise AssetError("cancel the active run before deleting this job")
        for other in store.list_jobs():
            if other["id"] != row["id"] and any(t["type"] == "run_job" and int(t["config"]["job_id"]) == row["id"] for t in jr.job_tasks.with_nested(other["tasks"])):
                raise AssetError(f"job '{other['name']}' runs this job as a task; remove that task first")
        store.delete_job(row["id"])
        ml.delete_acl("job", str(row["id"]))
        git.delete_job_triggers(row["id"])
        jr._FILE_WATCH.pop(row["id"], None)


def _pydantic_message(e: ValueError) -> str:
    errors = getattr(e, "errors", None)
    if errors is None:
        return str(e)
    parts = []
    for err in errors(include_url=False, include_context=False):
        loc = ".".join(str(x) for x in err["loc"])
        parts.append(f"{loc}: {err['msg']}" if loc else err["msg"])
    return "; ".join(parts)


# ---------------------------------------------------------------------- vyx spaces

class _VyxSpaces(_Handler):
    kind = "vyx_spaces"

    @_scan_cached
    def _rows(self) -> dict[str, dict[str, Any]]:
        from app.stores import vyx
        return _first_by_name(sorted(vyx.list_spaces(), key=lambda s: (s["created_at"], s["id"])))

    def names(self):
        return [(n, _iso_ms(r["updated_at"])) for n, r in self._rows().items()]

    def get(self, name):
        s = self._rows().get(name)
        if s is None:
            return None
        from app.stores import vyx
        return {"description": s["description"], "engine": s["engine"], "tables": _json(s["tables"]), "instructions": s["instructions"],
                "sample_questions": list(s["sample_questions"]), "example_sqls": _json(s["example_sqls"]), "model": s["model"],
                "allow_writes": s["allow_writes"], "summarize": s["summarize"], "share_groups": s["share_groups"], "row_limit": s["row_limit"], "tags": list(s["tags"]),
                "certification": s["certification"], "domain": s["domain"], "sql_expressions": _json(s["sql_expressions"]), "join_specs": _json(s["join_specs"]),
                "benchmarks": [{"question": b["question"], "sql": b["sql"], "note": b["note"]} for b in vyx.list_benchmarks(s["id"])]}

    def normalize(self, payload):
        p = _obj(payload)
        return {"description": _text(p.get("description")), "engine": _text(p["engine"]),
                "tables": [[str(t[0]), str(t[1])] for t in p.get("tables") or []], "instructions": _text(p.get("instructions")),
                "sample_questions": [str(q) for q in p.get("sample_questions") or []],
                "example_sqls": [{k: e[k] for k in ("question", "sql", "parameters", "usage_guidance") if k in e} for e in p.get("example_sqls") or []],
                "sql_expressions": _json(p.get("sql_expressions") or []), "join_specs": _json(p.get("join_specs") or []),
                "model": _opt_text(p.get("model")), "allow_writes": bool(p.get("allow_writes", False)), "summarize": bool(p.get("summarize", True)),
                "share_groups": bool(p.get("share_groups", False)),
                "row_limit": int(p.get("row_limit") or 500), "tags": [str(t) for t in p.get("tags") or []],
                "certification": _text(p.get("certification")), "domain": _text(p.get("domain")),
                "benchmarks": [{"question": str(b["question"]), "sql": _opt_text(b.get("sql")), "note": _text(b.get("note"))} for b in p.get("benchmarks") or []]}

    def put(self, name, p, existing, actor):
        from app.engines import engine_names
        from app.stores import vyx
        if not 1 <= len(name) <= 120:
            raise AssetError("a Vyx space name has 1 to 120 characters")
        if p["engine"] not in engine_names():
            raise AssetError(f"Unknown engine: {p['engine']}")
        if not p["tables"]:
            raise AssetError("a Vyx space needs at least one table")
        if p["certification"] not in ("", "certified", "deprecated"):
            raise AssetError("certification must be empty, certified or deprecated")
        if not 1 <= p["row_limit"] <= 10000:
            raise AssetError("row_limit must be between 1 and 10000")
        fields = {k: p[k] for k in ("description", "engine", "tables", "instructions", "sample_questions", "example_sqls", "model", "allow_writes",
                                    "summarize", "share_groups", "row_limit", "tags", "certification", "domain", "sql_expressions", "join_specs")}
        row = self._rows().get(name)
        if row is None:
            row = vyx.create_space(name=name, owner=actor, **fields)
        else:
            _require_level("vyx-space", row["id"], "CAN_MANAGE" if p["certification"] != row["certification"] or (p["allow_writes"] and not row["allow_writes"]) else "CAN_EDIT",
                           f"the Vyx space '{name}'")
            vyx.update_space(row["id"], fields)
        current = [{"question": b["question"], "sql": b["sql"], "note": b["note"]} for b in vyx.list_benchmarks(row["id"])]
        if current != p["benchmarks"]:
            for b in vyx.list_benchmarks(row["id"]):
                vyx.delete_benchmark(b["id"])
            for b in p["benchmarks"]:
                vyx.add_benchmark(row["id"], b["question"], b["sql"], b["note"])

    def remove(self, name):
        from app.stores import ml, vyx
        row = self._rows().get(name)
        if row is not None:
            _require_level("vyx-space", row["id"], "CAN_MANAGE", f"the Vyx space '{name}'")
            vyx.delete_space(row["id"])
            ml.delete_acl("vyx-space", row["id"])


# ---------------------------------------------------------------------- agents

class _Agents(_Handler):
    kind = "agents"

    def names(self):
        from app.stores import agents
        rows = agents.list_agents()
        shown = _held("agent", [a["name"] for a in rows])
        return [(a["name"], _iso_ms(a["updated_at"])) for a in rows if a["name"] in shown]

    def get(self, name):
        from app.stores import agents, mcp, vyx
        a = agents.get_agent(name) if _held("agent", [name]) else None
        if a is None:
            return None
        tools = a.get("tools") or {}
        mcp_refs = []
        for m in tools.get("mcp") or []:
            server = _try(mcp.get_server, m["server_id"])
            if server and _held("mcp-server", [server["id"]], "CAN_USE"):
                mcp_refs.append({"server": _ref("mcp_server", server["name"]), "tools": None if m.get("tools") is None else list(m["tools"])})
        vyx_refs = []
        for sid in tools.get("vyx") or []:
            space = _try(vyx.get_space, sid)
            if space:
                vyx_refs.append(_ref("vyx_spaces", space["name"]))
        output = a.get("output") or {"type": "text", "schema": None}
        return {"description": a.get("description", ""), "instructions": a.get("instructions", ""), "model": a.get("model", "auto"),
                "tools": {"sql": _json(tools.get("sql")), "mcp": mcp_refs, "vyx": vyx_refs, "vector": list(tools.get("vector") or []),
                          "skills": [{"name": s["name"]} for s in tools.get("skills") or []]},
                "output": {"type": output.get("type", "text"), "schema": _json(output.get("schema"))},
                "memory": bool(a.get("memory", False)), "max_steps": a.get("max_steps", 10), "temperature": a.get("temperature"),
                "speed": a.get("speed", "balanced"), "share_groups": bool(a.get("share_groups", False))}

    def normalize(self, payload):
        p = _obj(payload)
        tools = _obj(p.get("tools") or {}, "tools")
        sql = tools.get("sql")
        output = _obj(p.get("output") or {"type": "text"}, "output")
        return {"description": _text(p.get("description")), "instructions": _text(p.get("instructions")), "model": _text(p.get("model"), "auto"),
                "tools": {"sql": None if sql is None else {"engine": str(_obj(sql, "sql tool")["engine"])},
                          "mcp": [{"server": _ref("mcp_server", m["server"].get("name")), "tools": None if m.get("tools") is None else [str(t) for t in m["tools"]]}
                                  for m in tools.get("mcp") or [] if _is_ref(m.get("server"), "mcp_server")],
                          "vyx": [_ref("vyx_spaces", v.get("name")) for v in tools.get("vyx") or [] if _is_ref(v, "vyx_spaces")],
                          "vector": [str(v) for v in tools.get("vector") or []],
                          "skills": [{"name": str(s["name"])} for s in tools.get("skills") or []]},
                "output": {"type": _text(output.get("type"), "text"), "schema": _json(output.get("schema"))},
                "memory": bool(p.get("memory", False)), "max_steps": int(p.get("max_steps") or 10),
                "temperature": None if p.get("temperature") is None else float(p["temperature"]),
                "speed": _text(p.get("speed"), "balanced"), "share_groups": bool(p.get("share_groups", False))}

    def put(self, name, p, existing, actor):
        from app.routers import agents as ar
        from app.stores import agents, mcp, ml, settings, vector
        if not ar.NAME_RE.match(name) or name in ar.RESERVED:
            raise AssetError("Agent names use lowercase letters, digits, hyphens and underscores (2 to 63 characters) and must not be a reserved word")
        usable = _held("mcp-server", [s["id"] for s in mcp.list_servers()], "CAN_USE")
        servers = {s["name"]: s["id"] for s in mcp.list_servers() if s["id"] in usable}
        spaces = {n: r["id"] for n, r in _VyxSpaces()._rows().items()}
        # A reference this environment does not have is left out: the agent still works without that tool.
        tools = {"sql": p["tools"]["sql"],
                 "mcp": [{"server_id": servers[m["server"]["name"]], "tools": m["tools"]} for m in p["tools"]["mcp"] if m["server"]["name"] in servers],
                 "vyx": [spaces[v["name"]] for v in p["tools"]["vyx"] if v["name"] in spaces],
                 "vector": [v for v in p["tools"]["vector"] if vector.get_index(v) is not None and _held("vector-index", [v], "CAN_USE")],
                 "skills": [{"name": s["name"], "version": None} for s in p["tools"]["skills"] if agents.get_skill(s["name"]) is not None and _held("skill", [s["name"]], "CAN_USE")]}
        body = {"description": p["description"], "instructions": p["instructions"], "model": p["model"], "tools": tools,
                "output": {"type": p["output"]["type"], "schema": p["output"]["schema"]}, "memory": p["memory"], "max_steps": p["max_steps"],
                "temperature": p["temperature"], "speed": p["speed"], "share_groups": p["share_groups"]}
        try:
            draft = ar.DraftIn.model_validate(body)
        except ValueError as e:
            raise AssetError(_pydantic_message(e)) from e
        who = _viewer.get() or settings.principal_by_username(actor)
        if who is None:
            raise AssetError("the importing account is not a person, so it cannot check what the agent may use")
        try:
            config = ar._normalize(draft, who)
        except Exception as e:  # HTTPException carries the user message in .detail
            raise AssetError(_message(e)) from e
        if agents.get_agent(name) is None:
            agents.create_agent(name, config, actor)
            ml.set_owner("agent", name, actor)
        else:
            _require_level("agent", name, "CAN_MANAGE", f"the agent '{name}'")  # an agent's tools run as whoever calls it: changing it takes CAN_MANAGE
            agents.save_agent_version(name, config, "Promoted from another environment", actor)

    def remove(self, name):
        from app.stores import agents, ml
        _require_level("agent", name, "CAN_MANAGE", f"the agent '{name}'")
        agents.delete_agent(name)
        ml.delete_acl("agent", name)


# ---------------------------------------------------------------------- skills

class _Skills(_Handler):
    kind = "skills"

    def names(self):
        from app.stores import agents
        rows = agents.list_skills()
        shown = _held("skill", [s["name"] for s in rows], "CAN_EDIT")  # an exported skill carries its Python source
        return [(s["name"], _iso_ms(s["updated_at"])) for s in rows if s["name"] in shown]

    def get(self, name):
        from app.stores import agents, mcp, vyx
        s = agents.get_skill(name) if _held("skill", [name], "CAN_EDIT") else None
        if s is None:
            return None
        tools: list[Any] = []
        for a in s["allowed_tools"]:
            if a.startswith("vyx:"):
                space = _try(vyx.get_space, a[len("vyx:"):])
                if space:
                    tools.append(_ref("vyx_spaces", space["name"]))
            elif a.startswith("mcp:"):
                _, server_id, tool = (a.split(":", 2) + ["", ""])[:3]
                server = _try(mcp.get_server, server_id)
                if server:
                    tools.append(_ref("mcp_server", server["name"], tool=tool))
            else:
                tools.append(a)
        return {"description": s["description"], "instructions": s["instructions"], "allowed_tools": tools, "python_code": s["python_code"]}

    def normalize(self, payload):
        p = _obj(payload)
        tools: list[Any] = []
        for a in p.get("allowed_tools") or []:
            item = _ref(a["$ref"], a.get("name"), **({"tool": a["tool"]} if "tool" in a else {})) if _is_ref(a) else str(a)
            if item not in tools:
                tools.append(item)
        return {"description": _text(p.get("description")).strip(), "instructions": _text(p.get("instructions")).strip(), "allowed_tools": tools,
                "python_code": (_text(p.get("python_code")).strip() or None)}

    def put(self, name, p, existing, actor):
        from app.agents import skills as sk
        from app.auth import rbac
        from app.stores import agents, mcp, ml
        if not sk.NAME_RE.match(name):
            raise AssetError("Names use lowercase letters, digits, hyphens and underscores, and are 2 to 63 characters")
        spaces = {n: r["id"] for n, r in _VyxSpaces()._rows().items()}
        servers = {s["name"]: s["id"] for s in mcp.list_servers()}
        allowed: list[str] = []
        for a in p["allowed_tools"]:  # a tool whose target is missing here is left out; the rest of the skill still works
            if _is_ref(a, "vyx_spaces"):
                if a["name"] in spaces:
                    allowed.append("vyx:" + spaces[a["name"]])
            elif _is_ref(a, "mcp_server"):
                if a["name"] in servers:
                    allowed.append(f"mcp:{servers[a['name']]}:{a.get('tool', '')}")
            else:
                allowed.append(a)
        who = _viewer.get()
        if who is not None and p["python_code"] and not rbac.has_permission(who["id"], "code.execute"):
            raise AssetError("a skill with Python tools needs the code.execute permission to write")
        try:
            body = sk.validate({**p, "allowed_tools": allowed})
        except sk.SkillError as e:
            raise AssetError(str(e)) from e
        if agents.get_skill(name) is None:
            agents.create_skill(name, body, actor)
            ml.set_owner("skill", name, actor)
        else:
            _require_level("skill", name, "CAN_EDIT", f"the skill '{name}'")
            agents.save_skill_version(name, body, actor)

    def remove(self, name):
        from app.stores import agents, ml
        _require_level("skill", name, "CAN_MANAGE", f"the skill '{name}'")
        agents.delete_skill(name)
        ml.delete_acl("skill", name)


# ---------------------------------------------------------------------- dbt files

class _DbtFiles(_Handler):
    kind = "dbt_files"

    @staticmethod
    def _root() -> Path:
        return dbt_dir().resolve()

    @staticmethod
    def _allowed(parts: tuple[str, ...]) -> bool:
        if not parts or any(p in DBT_SKIP_PARTS or p.startswith(".") for p in parts) or parts[-1] in DBT_SKIP_NAMES:
            return False
        if parts[-1].endswith((".duckdb", ".duckdb.wal")):
            return False
        if len(parts) == 1:
            return parts[0] in DBT_ROOT_FILES
        return parts[0] in DBT_DIRS

    @_scan_cached
    def _files(self) -> dict[str, Path]:
        root = self._root()
        out: dict[str, Path] = {}
        if not root.is_dir():
            return out
        candidates = [root / f for f in DBT_ROOT_FILES] + [p for d in DBT_DIRS if (root / d).is_dir() for p in (root / d).rglob("*")]
        for path in candidates:
            if path.is_symlink() or not path.is_file():
                continue
            rel = path.relative_to(root)
            if self._allowed(rel.parts) and path.stat().st_size <= DBT_MAX_BYTES:
                out[rel.as_posix()] = path
        return dict(sorted(out.items()))

    @staticmethod
    def _read(path: Path) -> str | None:
        try:
            return path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            return None  # a binary file is not a dbt source

    def names(self):
        out = []
        for rel, path in self._files().items():
            if self._read(path) is not None:
                out.append((rel, int(path.stat().st_mtime * 1000)))
        return out

    def get(self, name):
        path = self._files().get(name)
        content = self._read(path) if path else None
        return None if content is None else {"content": content}

    def normalize(self, payload):
        content = _obj(payload).get("content")
        if not isinstance(content, str):
            raise AssetError("a dbt file payload needs a text content")
        return {"content": content}

    def _target(self, name: str) -> Path:
        """The absolute path of a project file, or AssetError for anything that is not a promotable file inside the project."""
        if not name or "\\" in name or "\x00" in name or name.startswith("/") or re.match(r"^[A-Za-z]:", name):
            raise AssetError(f"'{name}' is not a relative project path")
        parts = tuple(name.split("/"))
        if any(p in ("", ".", "..") for p in parts):
            raise AssetError(f"'{name}' is not a clean relative path")
        if not self._allowed(parts):
            raise AssetError(f"'{name}' is not a promotable dbt file (models, macros, seeds, tests, analyses, snapshots and dbt_project.yml only)")
        root = self._root()
        target = root.joinpath(*parts)
        resolved = target.parent.resolve()
        if resolved != root and root not in resolved.parents:
            raise AssetError(f"'{name}' leaves the dbt project")
        if target.is_symlink():
            raise AssetError(f"'{name}' is a symbolic link")
        return target

    def put(self, name, p, existing, actor):
        target = self._target(name)
        data = p["content"].encode("utf-8")
        if len(data) > DBT_MAX_BYTES:
            raise AssetError("a dbt file can be at most 1 MiB")
        target.parent.mkdir(parents=True, exist_ok=True)
        root = self._root()
        if target.parent.resolve() != root and root not in target.parent.resolve().parents:
            raise AssetError(f"'{name}' leaves the dbt project")
        tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp.write_bytes(data)
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)

    def remove(self, name):
        target = self._target(name)
        if not target.is_file():
            return
        target.unlink()
        root = self._root()
        folder = target.parent
        while folder != root and folder.parent != root:  # the top-level project folders stay
            try:
                folder.rmdir()
            except OSError:
                break
            folder = folder.parent


# ---------------------------------------------------------------------- ingestion

class _Ingestion(_Handler):
    kind = "ingestion"

    @_scan_cached
    def _all(self) -> dict[str, dict[str, Any]]:
        from app.stores import ingest
        return {p["name"]: p for p in ingest.list_pipelines() if p["kind"] != "upload"}

    @_scan_cached
    def _rows(self) -> dict[str, dict[str, Any]]:
        """The pipelines the exporting person may read: a pipeline's source settings name hosts, paths and accounts, so listing and exporting need CAN_MANAGE, as opening one to edit it does."""
        from app.stores import ingest
        every = self._all()
        shown = _held(ingest.OBJECT_KIND, [str(r["id"]) for r in every.values()], "CAN_MANAGE")
        return {n: r for n, r in every.items() if str(r["id"]) in shown}

    def names(self):
        return [(n, r["updated_at"]) for n, r in self._rows().items()]

    def get(self, name):
        from app.ingest import models
        p = self._rows().get(name)
        if p is None:
            return None
        return {"kind": p["kind"], "source": _json(models.mask_secrets(p["kind"], p["source"])[0]), "target": _json(p["target"]), "schedule": _json(p["schedule"]),
                "retry": _json(p["retry"]), "notify_on_retry": p["notify_on_retry"]}

    def normalize(self, payload):
        from app.ingest import models
        from app.ingest.errors import IngestError
        p = _obj(payload)
        kind = _text(p["kind"])
        if kind not in models.KINDS or kind == "upload":
            raise AssetError("an ingestion pipeline is a database, rest, cloud or folder pipeline (uploads are not promotable)")
        try:
            source = models.parse_source(kind, _obj(p["source"], "source"))
            target = models.parse_target(_obj(p["target"], "target"), kind)
            schedule = models.parse_schedule(p.get("schedule"))
            retry_policy = models.parse_retry(p.get("retry"))
        except IngestError as e:
            raise AssetError(str(e)) from e
        return {"kind": kind, "source": _json(models.mask_secrets(kind, source)[0]), "target": _json(target), "schedule": _json(schedule),
                "retry": _json(retry_policy), "notify_on_retry": bool(p.get("notify_on_retry"))}

    def put(self, name, p, existing, actor):
        from app.engines import engine_names
        from app.governance.rewrite import DataPolicyDenied
        from app.ingest import models, scheduler, sink
        from app.ingest.errors import IngestError
        from app.ingest.sink import DIALECTS
        from app.stores import ingest
        if not 1 <= len(name) <= 80:
            raise AssetError("Pipeline name must be 1 to 80 characters")
        if p["target"]["engine"] not in DIALECTS or p["target"]["engine"] not in engine_names():
            raise AssetError(f"'{p['target']['engine']}' cannot be a target. Choose one of: {', '.join(sorted(DIALECTS))}.")
        row = self._all().get(name)
        if row is not None and row["kind"] != p["kind"]:
            raise AssetError(f"'{name}' is a {row['kind']} pipeline here and cannot become a {p['kind']} pipeline")
        if row is not None:
            _require_level(ingest.OBJECT_KIND, str(row["id"]), "CAN_MANAGE", f"the pipeline '{name}'")
        source = p["source"] if row is None else models.keep_secrets(p["kind"], p["source"], row["source"])
        try:
            source = models.parse_source(p["kind"], source)
            if p["kind"] in ("folder", "cloud"):
                from app.ingest import sources
                sources.bucket_url(p["kind"], source)
            next_run = scheduler.next_fire(p["schedule"], ingest.now_ms())
            sink.require_access(p["target"]["engine"], p["target"]["schema_name"], dict.fromkeys(models.target_tables(p["kind"], source, p["target"])), p["target"]["mode"])
        except (IngestError, DataPolicyDenied) as e:
            raise AssetError(str(e)) from e
        if row is None:
            ingest.create_pipeline(name, p["kind"], source, p["target"], p["schedule"], next_run, p["retry"], p["notify_on_retry"], run_as=actor, created_by=actor)
        else:
            ingest.update_pipeline(row["id"], name, source, p["target"], p["schedule"], next_run, p["retry"], p["notify_on_retry"], run_as=actor)

    def remove(self, name):
        import shutil

        from app.ingest import paths, runner
        from app.stores import ingest
        row = self._all().get(name)
        if row is None:
            return
        _require_level(ingest.OBJECT_KIND, str(row["id"]), "CAN_MANAGE", f"the pipeline '{name}'")
        if runner.running_run_id(row["id"]) is not None:
            raise AssetError("This pipeline is running. Delete it when the run finishes.")
        ingest.delete_pipeline(row["id"])
        shutil.rmtree(paths.pipeline_dir(row["id"]), ignore_errors=True)


# ---------------------------------------------------------------------- prep flows

class _PrepFlows(_Handler):
    kind = "prep_flows"

    @_scan_cached
    def _rows(self) -> dict[str, dict[str, Any]]:
        from app.stores import prep
        return {f["name"]: f for f in prep.list_flows()}

    def names(self):
        return [(n, r["updated_at"]) for n, r in self._rows().items()]

    def get(self, name):
        row = self._rows().get(name)
        if row is None:
            return None
        from app.stores import prep
        flow = prep.get_flow(row["id"])
        return {"engine": flow["engine"], "graph": _json(flow["graph"])}

    def normalize(self, payload):
        p = _obj(payload)
        return {"engine": _text(p["engine"]), "graph": _json(_obj(p["graph"], "graph"))}

    def put(self, name, p, existing, actor):
        from app.engines import engine_names
        from app.ingest import prep_graph as pg
        from app.ingest.errors import IngestError
        from app.stores import prep
        if not 1 <= len(name) <= 80:
            raise AssetError("Flow name must be 1 to 80 characters")
        if p["engine"] not in pg.DIALECTS or p["engine"] not in engine_names():
            raise AssetError(f"Visual Data Prep supports the engines {', '.join(sorted(pg.DIALECTS))}, not '{p['engine']}'")
        try:
            pg.normalize_graph(p["graph"])
        except IngestError as e:
            raise AssetError(str(e)) from e
        row = self._rows().get(name)
        if row is None:
            prep.create_flow(name, p["engine"], p["graph"], owner=actor)
        else:
            prep.update_flow(row["id"], name, p["engine"], p["graph"])

    def remove(self, name):
        from app.stores import prep
        row = self._rows().get(name)
        if row is not None:
            prep.delete_flow(row["id"])


# ---------------------------------------------------------------------- compute policies

class _ComputePolicies(_Handler):
    kind = "compute_policies"

    @_scan_cached
    def _rows(self) -> dict[str, dict[str, Any]]:
        from app.stores import policies
        return {p["name"]: p for p in policies.list_compute_policies()}

    def names(self):
        return [(n, _iso_ms(r["updated_at"])) for n, r in self._rows().items()]

    def get(self, name):
        p = self._rows().get(name)
        if p is None:
            return None
        return {"description": p["description"], "cedar": p["cedar"], "form": _json(p["form"]), "enabled": p["enabled"],
                "assignments": sorted(({"kind": a["kind"], "name": a["name"]} for a in p["assignments"]), key=lambda a: (a["kind"], a["name"]))}

    def normalize(self, payload):
        p = _obj(payload)
        seen = {(a["kind"], a["name"]) for a in p.get("assignments") or []}
        return {"description": _text(p.get("description")).strip(), "cedar": _text(p["cedar"]), "form": _json(p.get("form")),
                "enabled": bool(p.get("enabled", True)),
                "assignments": [{"kind": k, "name": n} for k, n in sorted(seen)]}

    def put(self, name, p, existing, actor):
        from app.governance import compute_policy as cedar
        from app.stores import policies, settings
        try:
            cedar.validate(p["cedar"])
            cedar.split_statements(p["cedar"])
        except cedar.PolicyError as e:
            raise AssetError(str(e)) from e
        row = self._rows().get(name)
        if row is None:
            row = policies.create_compute_policy(name, p["description"], p["cedar"], p["form"], p["enabled"], actor)
        else:  # the baseline policy keeps its name and text; only its description and switch can change
            builtin = row["builtin"]
            policies.update_compute_policy(row["id"], None if builtin else name, p["description"], None if builtin else p["cedar"],
                                           False if builtin else p["form"], p["enabled"])
        ids = {"user": {u["username"]: u["id"] for u in settings.list_principals("user", None)},
               "group": {g["name"]: g["id"] for g in settings.list_groups(None)},
               "role": {r["name"]: r["id"] for r in settings.list_roles()}}
        entries = [{"kind": a["kind"], "id": ids[a["kind"]][a["name"]], "name": a["name"]}
                   for a in p["assignments"] if a["name"] in ids.get(a["kind"], {})]
        policies.replace_assignments(row["id"], entries)

    def remove(self, name):
        from app.stores import policies
        row = self._rows().get(name)
        if row is not None:
            policies.delete_compute_policy(row["id"])


# ---------------------------------------------------------------------- role assignments
#
# Who holds which role in this environment. Roles themselves are not an asset: the role registry, the people and the groups live in the control plane's identity
# database, which every environment shares, so a role is the same role everywhere (editing it changes it in every environment at once) and a person or group named
# in an assignment is the same one in the target. Promotion never escalates:
#   role_assignments  workspace scope assignments of this environment, named `<principal kind>:<principal> | <role> | <effect>`. Account scope assignments (they apply in every
#                     environment already), assignments of a role that holds admin.manage, identity.manage or account.admin, and assignments that were not made by hand or by a
#                     promotion are never promoted: `excluded` lists them with the reason. An assignment of a role the promoting person does not hold in the target is refused,
#                     and a person, service principal, group or role that does not exist in the target is reported as skipped, not created. A promotion never removes anything;
#                     rolling it back deletes what it created and leaves alone an assignment whose role has become administrative since.
# Everything is written through `rbac_admin` (`import_config(promote=True)`, `update_assignment`, `delete_assignment`), so the audit trail, the "cannot hand out what you do not
# hold" rule and the last administrator protection apply unchanged. Assignments written by a promotion carry the source `config`. Mapping rules never rewrite an assignment.

_acting: ContextVar[str | None] = ContextVar("asset_actor", default=None)  # the person behind a restore: `remove` has no actor argument


def _rbac_actor(username: str | None) -> dict[str, Any]:
    from app.stores import settings
    for kind in ("user", "service_principal"):
        for p in settings.list_principals(kind, None):
            if p["username"] == username:
                return {"id": p["id"], "username": username}
    raise AssetError(f"{username or 'the promoting person'} is not a user of this environment, so access cannot be changed here")


def _import_access(username: str | None, doc: dict[str, Any]) -> dict[str, Any]:
    """Applies one assignment through the shared importer; anything it skips is an error for the asset."""
    from app.auth import rbac_admin
    plan = rbac_admin.import_config(_rbac_actor(username), {"version": 1, **doc}, dry_run=False, prune=False, promote=True)
    if plan["skipped"]:
        first = plan["skipped"][0]
        raise AssetError(f"skipped: {first.get('why')}")
    return plan


def _assignment_name(kind: str, principal: str, role: str, effect: str) -> str:
    return f"{kind}:{principal} | {role} | {effect}"


class _RoleAssignments(_Handler):
    kind = "role_assignments"

    @_scan_cached
    def _roles(self) -> dict[str, set[str]]:
        from app.stores import settings
        return {r["id"]: set(r["permissions"]) for r in settings.list_roles()}

    @_scan_cached
    def _rows(self) -> dict[str, dict[str, Any]]:
        """The assignments of this environment that a promotion may have written or may write: made by hand or by config, never the owner's. Administrative ones are
        included so that a rollback finds and refuses them; `names` leaves them out, so they are never exported."""
        from app.auth import rbac, rbac_admin
        slug = rbac.active_slug()
        if not slug:
            return {}
        return {_assignment_name(a["principal_kind"], a["principal_name"], a["role_name"], a["effect"]): a
                for a in rbac_admin.list_assignments(scope_type="workspace", scope_id=slug, include_expired=False)
                if a["source"] in ("manual", "config") and not a["protected"]}

    def names(self):
        from app.auth import permissions as perms
        roles = self._roles()
        return [(n, _iso_ms(a["created_at"])) for n, a in self._rows().items() if not roles.get(a["role_id"], set()) & perms.GRANTS_ADMIN]

    def excluded(self):
        from app.auth import permissions as perms
        from app.auth import rbac, rbac_admin
        slug = rbac.active_slug()
        if not slug:
            return []
        roles = self._roles()
        out = []
        for a in rbac_admin.list_assignments(scope_type="workspace", scope_id=slug, include_expired=False):
            held = sorted(roles.get(a["role_id"], set()) & perms.GRANTS_ADMIN)
            if held:
                why = f"'{a['role_name']}' holds {', '.join(held)}, so it can change who has access. Promotion never carries administrative assignments: give it in the target by hand."
            elif a["protected"] or a["source"] not in ("manual", "config"):
                why = f"Not made by hand (source: {a['source']}), so it stays with whatever manages it."
            else:
                continue
            out.append({"kind": self.kind, "name": _assignment_name(a["principal_kind"], a["principal_name"], a["role_name"], a["effect"]), "reason": why})
        account = rbac_admin.list_assignments(scope_type="account", include_expired=False)
        if account:
            out.append({"kind": self.kind, "name": f"{len(account)} account scope assignment{'' if len(account) == 1 else 's'}",
                        "reason": "Account scope assignments apply in every environment already, so promotion never copies or changes them."})
        return out

    def get(self, name):
        a = self._rows().get(name)
        if a is None:
            return None
        return {"principal": a["principal_name"], "principal_kind": a["principal_kind"], "role": a["role_name"], "effect": a["effect"], "expires_at": a["expires_at"]}

    def normalize(self, payload):
        p = _obj(payload)
        if p["principal_kind"] not in ("user", "service_principal", "group") or p.get("effect", "allow") not in ("allow", "deny"):
            raise AssetError("an assignment needs a principal kind of user, service_principal or group and an effect of allow or deny")
        return {"principal": _text(p["principal"]), "principal_kind": p["principal_kind"], "role": _text(p["role"]), "effect": p.get("effect", "allow"),
                "expires_at": _opt_text(p.get("expires_at"))}

    def put(self, name, p, existing, actor):
        from app.auth import permissions as perms
        from app.auth import rbac, rbac_admin
        from app.stores import settings
        slug = rbac.active_slug()
        if not slug:
            raise AssetError("this process has no workspace, so workspace assignments cannot be written")
        role = next((r for r in settings.list_roles() if r["name"] == p["role"]), None)
        if role is None:
            raise AssetError(f"skipped: the role '{p['role']}' does not exist")
        if set(role["permissions"]) & perms.GRANTS_ADMIN:
            raise AssetError(f"skipped: '{role['name']}' can administer access, and promotion never carries administrative assignments")
        if p["principal_kind"] == "group":
            known = {g["name"] for g in settings.list_groups(None)}
        else:
            known = {u["username"] for u in settings.list_principals(p["principal_kind"], None)}
        if p["principal"] not in known:
            raise AssetError(f"skipped: the {p['principal_kind'].replace('_', ' ')} '{p['principal']}' does not exist in this environment")
        who = _rbac_actor(actor)
        missing = set(role["permissions"]) - rbac_admin.held_by(who, slug)
        if missing and not rbac.is_owner(who["id"]):
            raise AssetError(f"you do not hold {', '.join(sorted(missing))} in this environment, so you cannot give '{role['name']}' here")
        held = self._rows().get(name)
        if held is not None:  # the same person, role and effect already hold it here: only the expiry can differ
            rbac_admin.update_assignment(who, held["id"], expires_at=p["expires_at"], clear_expiry=p["expires_at"] is None)
            return
        _import_access(actor, {"assignments": [{"principal": p["principal"], "principal_kind": p["principal_kind"], "role": p["role"], "effect": p["effect"],
                                                "scope": f"workspace:{slug}", "expires_at": p["expires_at"]}]})

    def remove(self, name):
        from app.auth import permissions as perms
        from app.auth import rbac_admin
        a = self._rows().get(name)
        if a is None:
            return
        if self._roles().get(a["role_id"], set()) & perms.GRANTS_ADMIN:
            raise AssetError(f"'{a['role_name']}' can administer access now, so a rollback leaves this assignment alone: remove it under Settings, Identity and access, Assignments")
        rbac_admin.delete_assignment(_rbac_actor(_acting.get()), a["id"])


# ---------------------------------------------------------------------- Document Intelligence
#
# Projects (settings, queues), schemas, taxonomies and policies. A configuration is named `<project>/<name>` (just `<name>` when it belongs to no
# project) and travels with its whole version history, so the semver numbers that projects and results refer to mean the same in every environment.
# Applying never rewrites history: the target's versions must be a prefix of the bundle's, and the missing ones are appended. A project's defaults
# point at configurations and policies point at queues and jobs; all of these are `$ref`s by name. Projects are written first (their configurations
# need them) and `finish` sets their defaults once the configurations exist.

_DI_CONFIG_KIND = {"docintel_schemas": "schema", "docintel_taxonomies": "taxonomy", "docintel_policies": "policy"}
_DI_REF_FIELDS = (("default_schema", "docintel_schemas"), ("default_taxonomy", "docintel_taxonomies"), ("default_policy", "docintel_policies"))
_DI_SETTINGS_REFS = {f for f, _ in _DI_REF_FIELDS} | {"label_schemas", "default_queue"}
_DI_ESCAPED = re.compile(r"%(25|2F)")
_DI_QUEUE = "docintel_queues"


def _di_name(project: str | None, name: str) -> str:
    """`<project>/<name>`, or `<name>` without a project; `/` and `%` inside a part are written %2F and %25."""
    esc = lambda part: part.replace("%", "%25").replace("/", "%2F")  # noqa: E731
    return f"{esc(project)}/{esc(name)}" if project is not None else esc(name)


def _di_split(asset_name: str) -> tuple[str | None, str]:
    unesc = lambda part: _DI_ESCAPED.sub(lambda m: "%" if m[1] == "25" else "/", part)  # noqa: E731
    head, sep, tail = asset_name.partition("/")
    return (unesc(head), unesc(tail)) if sep else (None, unesc(head))


def _di_projects() -> list[dict[str, Any]]:
    """The projects the caller may see: none without the docintel.read permission."""
    from app.docintel import access
    from app.stores import docintel as store
    if not access.has_perm("docintel.read"):
        return []
    return [p for p in store.list_projects() if access.can(access.PROJECT, p["id"], "CAN_VIEW")]


def _di_project(name: str) -> dict[str, Any] | None:
    return next((p for p in _di_projects() if p["name"] == name), None)


def _di_all_configs(config_kind: str) -> list[dict[str, Any]]:
    from app.stores import docintel as store
    out: list[dict[str, Any]] = []
    while True:
        rows, total = store.list_configs(config_kind, None, None, True, 500, len(out))
        out.extend(rows)
        if not rows or len(out) >= total:
            return out


def _di_visible_configs(config_kind: str) -> list[dict[str, Any]]:
    """Configurations the caller may see, each with `project_name` (None for a workspace level one)."""
    from app.docintel import access
    projects = {p["id"]: p["name"] for p in _di_projects()}
    return [{**r, "project_name": projects.get(r["project_id"])} for r in _di_all_configs(config_kind)
            if (r["project_id"] is None or r["project_id"] in projects) and access.can(access.CONFIG_ACL[config_kind], r["id"], "CAN_VIEW")]


def _di_config_names() -> dict[str, tuple[str, str]]:
    """configuration id -> (asset kind, asset name) of every configuration (an id becomes a name whatever its visibility)."""
    from app.stores import docintel as store
    projects = {p["id"]: p["name"] for p in store.list_projects()}
    return {r["id"]: (kind, _di_name(projects.get(r["project_id"]), r["name"])) for kind, config_kind in _DI_CONFIG_KIND.items() for r in _di_all_configs(config_kind)}


def _di_config_ids() -> dict[str, dict[str, str]]:
    """asset kind -> asset name -> configuration id."""
    out: dict[str, dict[str, str]] = {kind: {} for kind in _DI_CONFIG_KIND}
    for cid, (kind, name) in _di_config_names().items():
        out[kind][name] = cid
    return out


def _di_queue_ids() -> dict[str, str]:
    """queue asset name (`<project>/<queue>`) -> queue id."""
    from app.stores import docintel as store
    projects = {p["id"]: p["name"] for p in store.list_projects()}
    return {_di_name(projects[q["project_id"]], q["name"]): q["id"] for q in store.list_queues() if q["project_id"] in projects}


def _di_ref_out(kind: str, ref: dict[str, Any], names: dict[str, tuple[str, str]]) -> dict[str, Any]:
    """A stored {"id", "version"} as a `$ref` by name (the name is None when the configuration is gone)."""
    return _ref(kind, names[ref["id"]][1] if ref["id"] in names else None, **({"version": ref["version"]} if ref.get("version") else {}))


def _di_ref_in(kind: str, ref: Any, ids: dict[str, dict[str, str]], where: str) -> dict[str, Any]:
    """A `$ref` by name as the target's {"id", "version"}."""
    name = ref.get("name") if _is_ref(ref, kind) else None
    if name is None:
        raise AssetError(f"{where} must refer to a {_DI_CONFIG_KIND[kind]} by name")
    if name not in ids[kind]:
        raise AssetError(f"the {_DI_CONFIG_KIND[kind]} '{name}' does not exist in this environment")
    return {"id": ids[kind][name], "version": ref.get("version")}


def _di_check_ref(kind: str, ref: Any, where: str) -> dict[str, Any]:
    """The canonical `$ref` for a payload value, or an AssetError when it is not one."""
    if not _is_ref(ref, kind):
        raise AssetError(f"{where} must refer to a {_DI_CONFIG_KIND[kind]} by name")
    return _ref(kind, ref.get("name"), **({"version": str(ref["version"])} if ref.get("version") else {}))


class _DocIntelProjects(_Handler):
    kind = "docintel_projects"

    def names(self):
        return [(p["name"], _iso_ms(p["updated_at"])) for p in _di_projects()]

    def get(self, name):
        from app.docintel.models import ProjectSettings
        from app.stores import docintel as store
        row = _di_project(name)
        if row is None:
            return None
        names = _di_config_names()
        queues = sorted(store.list_queues(row["id"]), key=lambda q: q["name"])
        by_id = {q["id"]: q["name"] for q in queues}
        settings = json.loads(ProjectSettings.model_validate(row["settings"]).model_dump_json())
        for field, kind in _DI_REF_FIELDS:
            if settings[field]:
                settings[field] = _di_ref_out(kind, settings[field], names)
        settings["label_schemas"] = {label: _di_ref_out("docintel_schemas", r, names) for label, r in sorted(settings["label_schemas"].items())}
        settings["default_queue"] = by_id.get(settings["default_queue"])
        return {"description": row["description"], "settings": settings,
                "queues": [{"name": q["name"], "description": q["description"], "sla_hours": q["sla_hours"], "default_priority": q["default_priority"],
                            "assignees": list(q["assignees"]), "escalation_queue": by_id.get(q["escalation_queue"])} for q in queues]}

    def normalize(self, payload):
        from pydantic import ValidationError
        from app.docintel.models import ProjectSettings, QueueIn
        p = _obj(payload)
        raw = dict(_obj(p.get("settings") or {}, "settings"))
        refs = {f: _di_check_ref(kind, raw[f], f"settings.{f}") for f, kind in _DI_REF_FIELDS if raw.get(f) is not None}
        labels = {str(k): _di_check_ref("docintel_schemas", v, f"settings.label_schemas.{k}") for k, v in _obj(raw.get("label_schemas") or {}, "settings.label_schemas").items()}
        queue_name = raw.get("default_queue")
        if queue_name is not None and not isinstance(queue_name, str):
            raise AssetError("settings.default_queue must be the name of a queue of this project")
        raw.update({f: {"id": "-"} for f in refs}, label_schemas={k: {"id": "-"} for k in labels}, default_queue="-" if queue_name else None)
        for f, _kind in _DI_REF_FIELDS:
            if f not in refs:
                raw[f] = None
        try:
            settings = json.loads(ProjectSettings.model_validate(raw).model_dump_json())
            queues = []
            for q in p.get("queues") or []:
                body = _obj(q, "queue")
                fields = json.loads(QueueIn.model_validate({**{k: v for k, v in body.items() if k != "escalation_queue"}, "project_id": "-"}).model_dump_json())
                queues.append({**{k: v for k, v in fields.items() if k not in ("project_id", "escalation_queue")}, "escalation_queue": _opt_text(body.get("escalation_queue"))})
        except ValidationError as e:
            raise AssetError(_pydantic_message(e)) from e
        names = [q["name"] for q in queues]
        if len(set(names)) != len(names):
            raise AssetError("queue names must be unique within a project")
        for q in queues:
            if q["escalation_queue"] is not None and q["escalation_queue"] not in names:
                raise AssetError(f"the escalation queue '{q['escalation_queue']}' is not a queue of this project")
        if queue_name and queue_name not in names:
            raise AssetError(f"the default queue '{queue_name}' is not a queue of this project")
        settings.update(refs, label_schemas=dict(sorted(labels.items())), default_queue=queue_name or None)
        return {"description": _text(p.get("description")).strip(), "settings": settings, "queues": sorted(queues, key=lambda q: q["name"])}

    def put(self, name, p, existing, actor):
        """First pass: the project, its queues and the settings that do not point at configurations. The defaults keep their target values until `finish`."""
        from app.docintel import service
        from app.docintel.models import ProjectIn, ProjectSettings
        row = _di_project(name)
        kept = row["settings"] if row else {}
        settings = ProjectSettings.model_validate({**{k: v for k, v in p["settings"].items() if k not in _DI_SETTINGS_REFS}, **{k: kept[k] for k in _DI_SETTINGS_REFS if k in kept}})
        if row is None:
            project_id = service.create_project(ProjectIn(name=name, description=p["description"], settings=settings)).id
        else:
            project_id = row["id"]
            service.update_project(project_id, description=p["description"], settings=settings)
        self._sync_queues(project_id, p["queues"])

    @staticmethod
    def _sync_queues(project_id: str, wanted: list[dict[str, Any]]) -> None:
        from app.docintel import service
        from app.docintel.models import QueueIn
        from app.stores import docintel as store
        have = {q["name"]: q for q in store.list_queues(project_id)}
        for q in wanted:
            fields = {k: q[k] for k in ("description", "sla_hours", "default_priority", "assignees")}
            if q["name"] not in have:
                have[q["name"]] = service.create_queue(QueueIn(name=q["name"], project_id=project_id, **fields)).model_dump()
                continue
            current = have[q["name"]]
            changed = {k: v for k, v in fields.items() if current[k] != v}
            if changed:
                service.update_queue(current["id"], **{k: v for k, v in changed.items() if v is not None})
                if "sla_hours" in changed and changed["sla_hours"] is None:  # the service ignores None; the store clears the limit
                    store.update_queue(current["id"], sla_hours=None)
        for q in wanted:  # escalation points at another queue of the project, so it is set once all of them exist
            target = have[q["escalation_queue"]]["id"] if q["escalation_queue"] else None
            if (store.get_queue(have[q["name"]]["id"]) or {}).get("escalation_queue") != target:
                store.update_queue(have[q["name"]]["id"], escalation_queue=target)
        keep = {q["name"] for q in wanted}
        for queue_name, q in have.items():
            if queue_name not in keep:
                if store.list_review_items(queue_id=q["id"], limit=1)[1]:
                    raise AssetError(f"the queue '{queue_name}' holds review items and is not in the bundle; resolve or move them before it can be removed")
                service.delete_queue(q["id"])

    def finish(self, name, p):
        """Second pass, once the bundle's configurations exist: the default schema, taxonomy and policy, the label routing and the default queue."""
        from app.docintel import service
        from app.docintel.models import ProjectSettings
        from app.stores import docintel as store
        row = _di_project(name)
        if row is None:
            raise AssetError(f"the project '{name}' does not exist")
        ids = _di_config_ids()
        settings = dict(p["settings"])
        for field, kind in _DI_REF_FIELDS:
            settings[field] = _di_ref_in(kind, settings[field], ids, f"settings.{field}") if settings[field] else None
        settings["label_schemas"] = {label: _di_ref_in("docintel_schemas", r, ids, f"settings.label_schemas.{label}") for label, r in settings["label_schemas"].items()}
        if settings["default_queue"] is not None:
            settings["default_queue"] = {q["name"]: q["id"] for q in store.list_queues(row["id"])}[settings["default_queue"]]
        wanted = ProjectSettings.model_validate(settings)
        if wanted != ProjectSettings.model_validate(row["settings"]):
            service.update_project(row["id"], settings=wanted)

    def remove(self, name):
        from app.docintel import service
        row = _di_project(name)
        if row is not None:
            service.run_sync(service.delete_project(row["id"], row["name"]))


def _di_actions(body: dict[str, Any]) -> list[dict[str, Any]]:
    """Every action of a policy body, rules first, then the default actions. The order is what lets a body and its normalized form be compared action by action."""
    found = [a for rule in body.get("rules") or [] if isinstance(rule, dict) for a in rule.get("then") or []] + list(body.get("default") or [])
    return [a for a in found if isinstance(a, dict)]


def _di_params(action: dict[str, Any]) -> dict[str, Any]:
    params = action.get("params")
    return params if isinstance(params, dict) else {}


def _di_queue_slot(action: dict[str, Any]) -> str | None:
    """The parameter of an action that holds a review queue id."""
    if action.get("type") == "flag_review":
        return "queue"
    if action.get("type") == "route" and _di_params(action).get("to") == "queue":
        return "target"
    return None


def _di_policy_out(body: dict[str, Any]) -> dict[str, Any]:
    """A stored policy with queue and job ids written as `$ref`s by name (an id that no longer resolves stays as it is)."""
    out = copy.deepcopy(body)
    queues = {qid: name for name, qid in _di_queue_ids().items()}
    jobs = {r["id"]: n for n, r in _Jobs()._rows().items()}
    for action in _di_actions(out):
        params, slot = _di_params(action), _di_queue_slot(action)
        if slot and isinstance(params.get(slot), str) and params[slot] in queues:
            params[slot] = _ref(_DI_QUEUE, queues[params[slot]])
        if action.get("type") == "trigger_job" and isinstance(params.get("job_id"), int) and params["job_id"] in jobs:
            params["job"] = _ref("jobs", jobs[params.pop("job_id")])
    return out


def _di_policy_in(body: dict[str, Any]) -> dict[str, Any]:
    """The inverse of `_di_policy_out` for the target environment; a reference that does not resolve is an AssetError."""
    out = copy.deepcopy(body)
    queues = _di_queue_ids()
    jobs = {n: r["id"] for n, r in _Jobs()._rows().items()}
    for action in _di_actions(out):
        params, slot = _di_params(action), _di_queue_slot(action)
        if slot and _is_ref(params.get(slot), _DI_QUEUE):
            name = params[slot].get("name")
            if name not in queues:
                raise AssetError(f"the review queue '{name}' does not exist in this environment")
            params[slot] = queues[name]
        if _is_ref(params.get("job"), "jobs"):
            name = params.pop("job").get("name")
            if name not in jobs:
                raise AssetError(f"the job '{name}' does not exist in this environment")
            params["job_id"] = jobs[name]
    return out


def _di_policy_checked(body: dict[str, Any]) -> dict[str, Any]:
    """Validates a policy body that holds `$ref`s and returns it normalized, `$ref`s kept. The target may not have the queue or job yet (a bundle creates
    queues in the same apply), so the engine sees a placeholder queue and, for an action that starts a job, a harmless action in its place."""
    from app.docintel import configs
    check = copy.deepcopy(body)
    for action in _di_actions(check):
        params, slot = _di_params(action), _di_queue_slot(action)
        if slot and _is_ref(params.get(slot), _DI_QUEUE):
            params[slot] = "{{filename}}"
        if _is_ref(params.get("job"), "jobs"):
            action.clear()
            action.update({"type": "tag", "params": {"tags": ["job"]}})
    normalized = configs.validate_body("policy", check)
    for given, done in zip(_di_actions(body), _di_actions(normalized)):
        slot = _di_queue_slot(done)
        if _is_ref(_di_params(given).get("job"), "jobs"):
            done.clear()
            done.update(copy.deepcopy(given))
        elif slot and _is_ref(_di_params(given).get(slot), _DI_QUEUE):
            done["params"][slot] = given["params"][slot]
    return normalized


class _DocIntelConfigs(_Handler):
    """One handler per kind of configuration (schemas, taxonomies, policies)."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.config_kind = _DI_CONFIG_KIND[kind]

    def _row(self, name: str) -> dict[str, Any] | None:
        from app.docintel import access
        from app.stores import docintel as store
        project_name, config_name = _di_split(name)
        project_id = None
        if project_name is not None:
            project = _di_project(project_name)
            if project is None:
                return None
            project_id = project["id"]
        row = store.find_config(self.config_kind, config_name, project_id)
        return row if row and access.can(access.CONFIG_ACL[self.config_kind], row["id"], "CAN_VIEW") else None

    def names(self):
        return [(_di_name(r["project_name"], r["name"]), _iso_ms(r["updated_at"])) for r in _di_visible_configs(self.config_kind)]

    def get(self, name):
        from app.stores import docintel as store
        row = self._row(name)
        if row is None:
            return None
        out = _di_policy_out if self.config_kind == "policy" else _json
        return {"description": row["description"],
                "versions": [{"version": v["version"], "changelog": v["changelog"], "body": out(v["body"])}
                             for v in sorted(store.list_versions(row["id"], with_body=True), key=lambda v: v["seq"])]}

    def normalize(self, payload):
        from app.docintel import configs
        from app.docintel.errors import DocIntelError
        from app.docintel.models import SEMVER
        p = _obj(payload)
        raw = p.get("versions")
        if not isinstance(raw, list) or not raw:
            raise AssetError("a configuration needs at least one version")
        description = _text(p.get("description")).strip()
        if len(description) > 1000:
            raise AssetError("the description is limited to 1000 characters")
        versions, last = [], None
        for n, v in enumerate(raw, 1):
            v = _obj(v, f"version #{n}")
            number, changelog = _text(v.get("version")), _text(v.get("changelog")).strip()
            if not SEMVER.match(number):
                raise AssetError(f"version #{n} is '{number}': versions are semver, such as 1.2.0")
            key = tuple(int(x) for x in number.split("."))
            if (n == 1 and number != "1.0.0") or (last is not None and key <= last):
                raise AssetError("versions start at 1.0.0 and must be listed in ascending order")
            if len(changelog) > 2000:
                raise AssetError(f"the changelog of version {number} is limited to 2000 characters")
            last = key
            body = _obj(v.get("body"), f"body of version {number}")
            try:
                body = _di_policy_checked(body) if self.config_kind == "policy" else configs.validate_body(self.config_kind, body)
            except DocIntelError as e:
                raise AssetError(f"version {number}: {e.message}") from e
            versions.append({"version": number, "changelog": changelog, "body": body})
        return {"description": description, "versions": versions}

    def put(self, name, p, existing, actor):
        self._write(name, p, restoring=False)

    def restore(self, name, p, existing, actor):
        """Undoing a promotion: the previous history is part of what is stored now. A version is never deleted, so the previous latest content comes back as a new version."""
        self._write(name, p, restoring=True)

    def _write(self, name: str, p: dict[str, Any], restoring: bool) -> None:
        from app.docintel import configs, service
        from app.docintel.models import ConfigIn, VersionIn
        from app.stores import docintel as store
        project_name, config_name = _di_split(name)
        project_id = None
        if project_name is not None:
            project = _di_project(project_name)
            if project is None:
                raise AssetError(f"the project '{project_name}' does not exist in this environment; apply the project together with its configurations")
            project_id = project["id"]
        versions = p["versions"]
        bodies = [_di_policy_in(v["body"]) if self.config_kind == "policy" else v["body"] for v in versions]
        row = self._row(name)
        if row is None:
            config_id = service.create_config(self.config_kind, ConfigIn(name=config_name, description=p["description"], project_id=project_id, body=bodies[0],
                                                                         changelog=versions[0]["changelog"] or "Initial version")).id
            to_add = list(zip(versions[1:], bodies[1:]))
        else:
            config_id = row["id"]
            stored = {s["version"]: s for s in store.list_versions(config_id, with_body=True)}
            for v, body in zip(versions, bodies):
                if v["version"] in stored and configs.canonical(stored[v["version"]]["body"]) != configs.canonical(body):
                    raise AssetError(f"'{name}' has diverged: version {v['version']} has other content in the target, and a version is never rewritten. "
                                     "Apply from the environment that has the newer history, or roll the target back first")
            to_add = [(v, b) for v, b in zip(versions, bodies) if v["version"] not in stored]
            newest = max(stored, key=lambda n: tuple(int(x) for x in n.split(".")))
            for v, _ in to_add:
                if tuple(int(x) for x in v["version"].split(".")) <= tuple(int(x) for x in newest.split(".")):
                    raise AssetError(f"'{name}': version {v['version']} cannot be added because the target is already at {newest}, and a version is never inserted below it. "
                                     f"Give the source a version above {newest} (`lakehouse docintel ... push --version`) or roll the target back first")
            if row["description"] != p["description"]:
                service.update_config(config_id, description=p["description"])
            if restoring and not to_add and configs.canonical(stored[newest]["body"]) != configs.canonical(bodies[-1]):
                service.rollback_config(config_id, versions[-1]["version"], "Undo of a promotion")
        for v, body in to_add:
            service.add_config_version(config_id, VersionIn(body=body, changelog=v["changelog"], version=v["version"]))

    def remove(self, name):
        from app.docintel import service
        row = self._row(name)
        if row is not None:
            service.delete_config(row["id"])


# ---------------------------------------------------------------------- AI governance
# ai_governance_templates   custom templates (built-ins exist in every environment and are never exported) with every version, matched by name. A version is never
#                           rewritten: versions the target has must match in content, missing ones are appended, so a repeat import changes nothing.
# ai_governance_assignments `<scope kind>:<scope>` where the scope is `*` for the workspace, a Vyx space name, an agent name or a gateway endpoint alias. The payload names its
#                           template (`$ref`), the Vyx space or agent (`$ref`) and the pinned version (null follows the latest). Needs the template, space, agent or endpoint
#                           to exist in the target.

_GOV_TEMPLATES, _GOV_ASSIGNMENTS = "ai_governance_templates", "ai_governance_assignments"
_GOV_PAGE = 200


def _gov_error(e: BaseException) -> AssetError:
    detail = getattr(e, "detail", None)
    if isinstance(detail, list):
        detail = "; ".join(f"{d.get('path') or 'policy'}: {d['msg']}" for d in detail)
    return AssetError(str(detail or e))


class _AiGovernanceTemplates(_Handler):
    kind = _GOV_TEMPLATES

    def names(self):
        from app.ai.governance import templates
        return [(r["name"], _iso_ms(r["updated_at"])) for r in templates.promotable()]

    def get(self, name):
        from app.ai.governance import templates
        return templates.export_versions(name)

    def normalize(self, payload):
        from app.ai.governance import templates
        p = _obj(payload)
        raw = p.get("versions")
        if not isinstance(raw, list) or not raw:
            raise AssetError("a template needs at least one version")
        description = _text(p.get("description")).strip()
        if len(description) > templates.DESCRIPTION_MAX:
            raise AssetError(f"the description is limited to {templates.DESCRIPTION_MAX} characters")
        versions = []
        for n, v in enumerate(raw, 1):
            v = _obj(v, f"version #{n}")
            if v.get("version") != n:
                raise AssetError(f"versions are numbered 1, 2, 3 in order; entry #{n} is {v.get('version')!r}")
            note = _text(v.get("note")).strip()
            if len(note) > templates.NOTE_MAX:
                raise AssetError(f"the note of version {n} is limited to {templates.NOTE_MAX} characters")
            try:
                body = templates.canonical(v.get("body"), ("versions", str(n), "body"))
            except templates.TemplateError as e:
                raise _gov_error(e) from e
            versions.append({"version": n, "note": note, "body": body})
        return {"description": description, "versions": versions}

    def _apply(self, name, p, actor, restoring):
        from app.ai.governance import templates
        if not 1 <= len(name) <= templates.NAME_MAX:
            raise AssetError(f"a template name has 1 to {templates.NAME_MAX} characters")
        try:
            templates.apply_versions(name, p["description"], p["versions"], actor=actor, restoring=restoring)
        except templates.TemplateError as e:
            raise _gov_error(e) from e

    def put(self, name, p, existing, actor):
        self._apply(name, p, actor, False)

    def restore(self, name, p, existing, actor):
        """Undoing a promotion: a version is never deleted, so the previous newest content comes back as a new version."""
        self._apply(name, p, actor, True)

    def remove(self, name):
        from app.ai.governance import templates
        try:
            templates.retire(name)  # archived, because versions are never deleted; refused while a scope still uses it
        except templates.TemplateError as e:
            raise _gov_error(e) from e

    def excluded(self):
        from app.ai.governance import templates
        return [{"kind": self.kind, "name": n, "reason": "Built-in templates exist in every environment and cannot be changed."} for n in templates.BUILTIN_NAMES.values()]


class _AiGovernanceAssignments(_Handler):
    kind = _GOV_ASSIGNMENTS
    SCOPE_KINDS = ("workspace", "space", "agent", "endpoint")

    @_scan_cached
    def _spaces(self) -> dict[str, str]:
        """Space name -> id; when a name repeats the oldest space wins, like `vyx_spaces`."""
        from app.stores import vyx
        rows = _first_by_name(sorted(vyx.list_spaces(), key=lambda s: (s["created_at"], s["id"])))
        return {name: s["id"] for name, s in rows.items()}

    @_scan_cached
    def _rows(self) -> dict[str, dict[str, Any]]:
        from app.ai.governance import templates
        space_names = {space_id: name for name, space_id in self._spaces().items()}
        rows: dict[str, dict[str, Any]] = {}
        offset = 0
        while True:
            items, total = templates.list_assignments(limit=_GOV_PAGE, offset=offset)
            for a in items:
                scope = space_names.get(a["scope_id"]) if a["scope_kind"] == "space" else a["scope_id"]
                if scope is not None:  # an assignment to a space that was deleted has nothing to promote
                    rows[f"{a['scope_kind']}:{scope}"] = a
            offset += _GOV_PAGE
            if offset >= total:
                return rows

    def names(self):
        return [(n, _iso_ms(r["set_at"])) for n, r in self._rows().items()]

    def get(self, name):
        row = self._rows().get(name)
        if row is None:
            return None
        kind, _, scope = name.partition(":")
        return {"scope_kind": kind, "scope": self._scope_value(kind, scope), "template": _ref(_GOV_TEMPLATES, row["template_name"]), "pinned_version": row["pinned_version"]}

    @staticmethod
    def _scope_value(kind: str, scope: str) -> Any:
        return _ref("vyx_spaces", scope) if kind == "space" else _ref("agents", scope) if kind == "agent" else scope

    def normalize(self, payload):
        p = _obj(payload)
        kind = _text(p.get("scope_kind"))
        if kind not in self.SCOPE_KINDS:
            raise AssetError(f"scope_kind is one of {', '.join(self.SCOPE_KINDS)}")
        scope = p.get("scope")
        if kind in ("space", "agent"):
            want = "vyx_spaces" if kind == "space" else "agents"
            if not _is_ref(scope, want) or not scope.get("name"):
                raise AssetError(f"a {kind} assignment names its {kind} as a reference")
            scope = self._scope_value(kind, scope["name"])
        elif not isinstance(scope, str) or not scope or (kind == "workspace") != (scope == "*"):
            raise AssetError("the workspace scope is '*' and an endpoint scope is its alias")
        template = p.get("template")
        if not _is_ref(template, _GOV_TEMPLATES) or not template.get("name"):
            raise AssetError("an assignment names its template as a reference")
        pinned = p.get("pinned_version")
        if pinned is not None and (not isinstance(pinned, int) or isinstance(pinned, bool) or pinned < 1):
            raise AssetError("pinned_version is a version number or null")
        return {"scope_kind": kind, "scope": scope, "template": _ref(_GOV_TEMPLATES, template["name"]), "pinned_version": pinned}

    def _scope_id(self, name: str) -> tuple[str, str]:
        """(scope kind, the id the scope has in this environment); AssetError when the space, agent or endpoint is not here."""
        from app.stores import agents, ai
        kind, _, scope = name.partition(":")
        if kind == "space":
            if scope not in self._spaces():
                raise AssetError(f"the Vyx space '{scope}' does not exist in this environment")
            return kind, self._spaces()[scope]
        if kind == "agent" and _try(agents.get_agent, scope) is None:
            raise AssetError(f"the agent '{scope}' does not exist in this environment")
        if kind == "endpoint" and ai.get_model_by_alias(scope) is None:
            raise AssetError(f"the gateway endpoint '{scope}' does not exist in this environment")
        return kind, scope

    def put(self, name, p, existing, actor):
        from app.ai.governance import templates
        kind, scope_id = self._scope_id(name)
        if kind != p["scope_kind"] or f"{kind}:{p['scope'] if isinstance(p['scope'], str) else p['scope']['name']}" != name:
            raise AssetError(f"the name '{name}' does not match the scope in the payload")
        template_id = templates.template_id_by_name(p["template"]["name"])
        if template_id is None:
            raise AssetError(f"the template '{p['template']['name']}' does not exist in this environment")
        try:
            templates.set_assignment(scope_kind=kind, scope_id=scope_id, template_id=template_id, pinned_version=p["pinned_version"], actor=actor)
        except templates.TemplateError as e:
            raise _gov_error(e) from e

    def remove(self, name):
        from app.ai.governance import templates
        kind, _, scope = name.partition(":")
        scope_id = self._spaces().get(scope) if kind == "space" else scope
        if scope_id is not None:
            templates.delete_assignment(kind, scope_id)


_HANDLERS: dict[str, _Handler] = {h.kind: h for h in (
    _Queries(), _Notebooks(), _Dashboards(), _Alerts(), _Jobs(), _VyxSpaces(), _Agents(), _Skills(), _DbtFiles(), _Ingestion(), _PrepFlows(), _RoleAssignments(), _ComputePolicies(),
    _DocIntelProjects(), *(_DocIntelConfigs(kind) for kind in _DI_CONFIG_KIND), _AiGovernanceTemplates(), _AiGovernanceAssignments())}


def _handler(kind: str) -> _Handler:
    h = _HANDLERS.get(kind)
    if h is None:
        raise AssetError(f"unknown asset kind '{kind}'")
    return h


def _kinds(kinds: list[str]) -> list[str]:
    for k in kinds:
        _handler(k)
    return [k for k in KIND_IDS if k in kinds]


# ====================================================================== public API

def _for_viewer(fn):
    """Lets a caller pass `viewer=<principal>` to the functions below: what they read or change is then limited to what that person may (see `_viewer`)."""
    @functools.wraps(fn)
    def run(*args, viewer: dict[str, Any] | None = None, **kwargs):
        token = _viewer.set(viewer)
        try:
            return fn(*args, **kwargs)
        finally:
            _viewer.reset(token)
    return run


@_for_viewer
def list_assets(kinds: list[str]) -> list[dict[str, Any]]:
    """[{kind, name, hash, updated_at}] of every asset of the given kinds (kind order as in KINDS, then by name)."""
    out = []
    token = _scan.set({})
    try:
        for kind in _kinds(kinds):
            h = _handler(kind)
            for name, updated in sorted(h.names()):
                payload = h.get(name)
                if payload is not None:
                    out.append({"kind": kind, "name": name, "hash": payload_hash(payload), "updated_at": updated})
    finally:
        _scan.reset(token)
    return out


@_for_viewer
def export_assets(kinds: list[str], names: dict[str, list[str]] | None = None) -> list[dict[str, Any]]:
    """[{kind, name, hash, payload}]; with `names[kind]` only those assets of that kind (names that do not exist are skipped)."""
    out = []
    token = _scan.set({})
    try:
        for kind in _kinds(kinds):
            h = _handler(kind)
            wanted = None if names is None or kind not in names else set(names[kind])
            for name, _updated in sorted(h.names()):
                if wanted is not None and name not in wanted:
                    continue
                payload = h.get(name)
                if payload is not None:
                    out.append({"kind": kind, "name": name, "hash": payload_hash(payload), "payload": payload})
    finally:
        _scan.reset(token)
    return out


def excluded_assets(kinds: list[str]) -> list[dict[str, str]]:
    """[{kind, name, reason}] of what promotion leaves out of the given kinds on purpose (see `_Handler.excluded`)."""
    token = _scan.set({})
    try:
        return [e for kind in _kinds(kinds) for e in _handler(kind).excluded()]
    finally:
        _scan.reset(token)


def _result(item: dict[str, Any], status: str, h: str | None, error: str | None, previous: dict[str, Any] | None) -> dict[str, Any]:
    return {"kind": item["kind"], "name": item["name"], "status": status, "hash": h, "error": error, "previous": previous}


def _sequence(items: list[dict[str, Any]]) -> list[int]:
    """Indexes of `items` in the order they must be applied: by kind, and jobs after the jobs they run."""
    rank = {k: i for i, k in enumerate(_ORDER)}
    order = sorted(range(len(items)), key=lambda i: (rank.get(items[i]["kind"], len(rank)), i))
    jobs = [i for i in order if items[i]["kind"] == "jobs"]
    if len(jobs) > 1:
        names = {items[i]["name"]: i for i in jobs}
        done: list[int] = []
        state: dict[int, int] = {}

        def visit(i: int) -> None:
            if state.get(i):
                return
            state[i] = 1
            payload = items[i].get("payload")
            needs = _HANDLERS["jobs"].dependencies(payload) if isinstance(payload, dict) else set()
            for n in sorted(needs):
                if n in names:
                    visit(names[n])
            done.append(i)

        for i in jobs:
            visit(i)
        first = order.index(jobs[0])
        order = order[:first] + done + [i for i in order[first:] if items[i]["kind"] != "jobs"]
    return order


def _finish(items: list[dict[str, Any]], payloads: dict[int, dict[str, Any]], results: list[dict[str, Any] | None]) -> None:
    """Second pass over what was written, once every asset of the bundle exists: handlers whose assets point at each other (a Document Intelligence
    project and its configurations) finish them here. A failure replaces the asset's result and the hash is refreshed from what is stored."""
    for i, payload in payloads.items():
        item, h = items[i], _handler(items[i]["kind"])
        try:
            h.finish(item["name"], payload)
            stored = h.get(item["name"])
            if stored is not None and results[i] is not None:
                results[i] = {**results[i], "hash": payload_hash(stored)}
        except Exception as e:  # noqa: BLE001 - see import_assets
            results[i] = _result(item, "failed", results[i]["hash"] if results[i] else None, _message(e), None)


@_for_viewer
def import_assets(items: list[dict[str, Any]], mapping: dict[str, Any] | None, *, dry_run: bool, actor: str) -> list[dict[str, Any]]:
    """Idempotent upsert by (kind, name): [{kind, name, status created|updated|unchanged|failed, hash, error, previous}].

    `mapping` is applied first (see apply_mapping). With `dry_run` nothing is written but the status is what a real import would report
    (reference and store validation only happens when writing). `previous` is the target's payload before the change, to hand to
    restore_assets; None when the asset did not exist. The reported hash is the hash of what is stored afterwards."""
    mapped = apply_mapping(items, mapping)
    results: list[dict[str, Any] | None] = [None] * len(mapped)
    normalized: dict[int, dict[str, Any]] = {}
    for i, item in enumerate(mapped):
        try:
            normalized[i] = _handler(item["kind"]).normalize(item.get("payload"))
            if not isinstance(item.get("name"), str) or not item["name"]:
                raise AssetError("the asset needs a name")
        except (AssetError, KeyError, TypeError, ValueError, AttributeError) as e:
            results[i] = _result(item, "failed", None, f"invalid {item.get('kind')} payload: {_message(e)}", None)
    ready = [i for i in range(len(mapped)) if results[i] is None]
    written: list[int] = []
    for pos in _sequence([{**mapped[i], "payload": normalized[i]} for i in ready]):
        i = ready[pos]
        item, payload = mapped[i], normalized[i]
        h = _handler(item["kind"])
        new_hash = payload_hash(payload)
        try:
            current = h.get(item["name"])
            if current is not None and payload_hash(current) == new_hash:
                results[i] = _result(item, "unchanged", new_hash, None, current)
                continue
            status = "created" if current is None else "updated"
            if dry_run:
                results[i] = _result(item, status, new_hash, None, current)
                continue
            h.put(item["name"], payload, current, actor)
            stored = h.get(item["name"])
            results[i] = _result(item, status, payload_hash(stored) if stored is not None else new_hash, None, current)
            written.append(i)
        except Exception as e:  # noqa: BLE001 - every store raises its own error types; the message is what the operator needs
            results[i] = _result(item, "failed", new_hash, _message(e), None)
    _finish(mapped, {i: normalized[i] for i in written}, results)
    return [r for r in results if r is not None]


@_for_viewer
def restore_assets(items: list[dict[str, Any]], actor: str) -> list[dict[str, Any]]:
    """Puts assets back to `previous` (an exported payload) or deletes them when `previous` is None.

    [{kind, name, status, hash, error, previous}] with status updated (restored or deleted), unchanged (already as asked) or failed;
    `hash` is None for a deleted asset and `previous` is what was there before this restore."""
    results: list[dict[str, Any] | None] = [None] * len(items)
    upserts = [i for i, it in enumerate(items) if it.get("previous") is not None]
    deletes = [i for i, it in enumerate(items) if it.get("previous") is None]
    for pos in _sequence([{**items[i], "payload": items[i]["previous"]} for i in upserts]):
        i = upserts[pos]
        item = items[i]
        try:
            h = _handler(item["kind"])
            payload = h.normalize(item["previous"])
            current = h.get(item["name"])
            if current is not None and payload_hash(current) == payload_hash(payload):
                results[i] = _result(item, "unchanged", payload_hash(current), None, current)
                continue
            h.restore(item["name"], payload, current, actor)
            stored = h.get(item["name"])
            results[i] = _result(item, "updated", payload_hash(stored) if stored is not None else payload_hash(payload), None, current)
        except Exception as e:  # noqa: BLE001 - see import_assets
            results[i] = _result(item, "failed", None, _message(e), None)
    _finish(items, {i: _handler(items[i]["kind"]).normalize(items[i]["previous"]) for i in upserts if results[i] and results[i]["status"] == "updated"}, results)
    # Dependents go first (a job that runs another job, an alert before its query); a delete that is blocked is retried after the others.
    acting = _acting.set(actor)
    pending = sorted(deletes, key=lambda i: (-_ORDER.index(items[i]["kind"]) if items[i]["kind"] in _ORDER else 1, i))
    while pending:
        blocked: list[int] = []
        errors: dict[int, str] = {}
        for i in pending:
            item = items[i]
            try:
                h = _handler(item["kind"])
                current = h.get(item["name"])
                if current is None:
                    results[i] = _result(item, "unchanged", None, None, None)
                else:
                    h.remove(item["name"])
                    results[i] = _result(item, "updated", None, None, current)
            except Exception as e:  # noqa: BLE001 - see import_assets
                blocked.append(i)
                errors[i] = _message(e)
        if len(blocked) == len(pending):
            for i in blocked:
                results[i] = _result(items[i], "failed", None, errors[i], None)
            break
        pending = blocked
    _acting.reset(acting)
    return [r for r in results if r is not None]
