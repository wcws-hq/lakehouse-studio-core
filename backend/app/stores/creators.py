# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Creators of the ML, AI and ingestion objects made before creators were recorded.

Every creation path records its creator with `ml.set_owner(kind, object, username)`. Objects made earlier have no record; `adopt` (run at startup, idempotent) finds the
creator in the audit log, in the row (`Legacy.native`: a column or tag the object's own store kept), in a weaker record of the same object (`Legacy.fallback`: the `run_as` of
an ingestion pipeline) or, when nobody can be named, records the placeholder
`workspace.UNASSIGNED_OWNER`, which no person holds: such an object is for administrators only until one of them shares it or hands it over, the same as the Unassigned folder.
"""
from dataclasses import dataclass
from typing import Callable

from app.stores import ml, settings as settings_store, workspace


@dataclass(frozen=True)
class Legacy:
    """How to find the creators of one kind: `ids()` lists every object of it now (the id the access list uses); `actions` are the audit actions that record its creation and
    `key` is the audit column that holds the id (`target_id` or `target_name`); `native` (optional) answers the creator from the object's own store, tried first;
    `fallback` (optional) answers when neither the store nor the audit log can, from a weaker record of the same object."""
    ids: Callable[[], list[str]]
    actions: tuple[str, ...]
    key: str = "target_id"
    native: Callable[[str], str | None] | None = None
    fallback: Callable[[str], str | None] | None = None


LEGACY: dict[str, Legacy] = {}


def _from_audit(kind: str, spec: Legacy) -> dict[str, str]:
    found: dict[str, str] = {}
    for action in spec.actions:
        for row in settings_store.iter_audit(action=action, outcome="success"):
            ident = row[spec.key]
            if ident and row["actor"] and row["actor"] not in workspace.PLACEHOLDER_OWNERS and ident not in found:
                found[str(ident)] = row["actor"]  # oldest first: the first create is the creator
    return found


def _adopt_parts() -> None:
    """Feature entities and services have no kind of their own: their creator is a column of their own table, filled from the audit log for rows made before it existed."""
    for table, action in (("feast_entities", "feature.entity.create"), ("feast_services", "feature.service.create")):
        ml.adopt_part_creators(table, _from_audit(table, Legacy(list, (action,))))


def adopt() -> int:
    """Record the creator of every object that has none. A record that exists is never changed. Returns how many were added."""
    have = ml.all_owners()
    rows: list[tuple[str, str, str]] = []
    for kind, spec in LEGACY.items():
        audited = _from_audit(kind, spec)
        for ident in spec.ids():
            if (kind, ident) in have:
                continue
            who = (spec.native(ident) if spec.native else None) or audited.get(ident) or (spec.fallback(ident) if spec.fallback else None)
            rows.append((kind, ident, who if who and who not in workspace.PLACEHOLDER_OWNERS else workspace.UNASSIGNED_OWNER))
    added = ml.adopt_owners(rows)
    _adopt_parts()
    return added


def _docintel_projects() -> list[dict]:
    from app.stores import docintel
    return docintel.list_projects()


def _docintel_configs(kind: str) -> list[dict]:
    from app.stores import docintel
    return docintel.list_configs(kind, None, None, True, 1_000_000, 0)[0]


def _docintel_queues() -> list[dict]:
    from app.stores import docintel
    return docintel.list_queues(None)


def _row_creator(rows: Callable[[], list[dict]]) -> tuple[Callable[[], list[str]], Callable[[str], str | None]]:
    """The ids lister and the creator lookup of a kind whose own rows keep `created_by`."""
    def ids() -> list[str]:
        return [r["id"] for r in rows()]

    def native(ident: str) -> str | None:
        return next((r.get("created_by") for r in rows() if r["id"] == ident), None)

    return ids, native


for _kind, _rows, _actions in (
    ("docintel-project", _docintel_projects, ("docintel.project.create",)),
    ("docintel-schema", lambda: _docintel_configs("schema"), ("docintel.schema.create",)),
    ("docintel-taxonomy", lambda: _docintel_configs("taxonomy"), ("docintel.taxonomy.create",)),
    ("docintel-policy", lambda: _docintel_configs("policy"), ("docintel.policy.create",)),
    ("docintel-queue", _docintel_queues, ("docintel.queue.create",)),
):
    _ids, _native = _row_creator(_rows)
    LEGACY[_kind] = Legacy(_ids, _actions, native=_native)


# ------------------------------------------------------------------------------------------------------------ experiments, registered models, endpoints, feature views

_experiment_rows: dict[str, tuple[str, str | None]] = {}
_model_rows: dict[str, str | None] = {}


def _experiment_ids() -> list[str]:
    """Read from MLflow's own metadata file: a startup migration must not start the tracking server."""
    from app.ml import tracking
    _experiment_rows.clear()
    _experiment_rows.update(tracking.stored_experiments())
    return list(_experiment_rows)


def _experiment_creator(ident: str) -> str | None:
    """The owner tag the experiment was made with (`me`, from before users were recorded, is the workspace owner); an `agents/<agent>` experiment belongs to its agent's creator."""
    name, tag = _experiment_rows.get(ident, ("", None))
    if tag == "me":
        try:
            return settings_store.owner()["username"]
        except settings_store.StoreError:
            return None
    if tag:
        return tag
    return (ml.owner_of("agent", agent) or _agent_creator(agent)) if name.startswith("agents/") and (agent := name.removeprefix("agents/")) else None


def _model_ids() -> list[str]:
    from app.ml import tracking
    _model_rows.clear()
    _model_rows.update(tracking.stored_models())
    return list(_model_rows)


LEGACY["experiment"] = Legacy(_experiment_ids, ("experiment.create",), native=_experiment_creator)
LEGACY["registered-model"] = Legacy(_model_ids, ("model.create", "model.version.create"), native=lambda ident: _model_rows.get(ident))
LEGACY["serving-endpoint"] = Legacy(lambda: [e["name"] for e in ml.list_endpoints()], ("serving.create",), native=lambda ident: (ml.get_endpoint(ident) or {}).get("created_by"))
LEGACY["feature-view"] = Legacy(lambda: [v["name"] for v in ml.list_views()], ("feature.view.create",))


# ------------------------------------------------------------------------------------------------------------ agents, MCP servers, gateway endpoints, skills, AI Search, evaluations

def _agent_names() -> list[str]:
    from app.stores import agents
    return [a["name"] for a in agents.list_agents()]


def _agent_creator(name: str) -> str | None:
    """Versions come newest first: the last one is the first version, written by the person who created the agent."""
    from app.stores import agents
    versions = agents.agent_versions(name)
    return versions[-1]["updated_by"] if versions else None


def _skill_names() -> list[str]:
    from app.stores import agents
    return [s["name"] for s in agents.list_skills()]


def _skill_creator(name: str) -> str | None:
    from app.stores import agents
    versions = agents.skill_versions(name)
    return versions[-1]["updated_by"] if versions else None


def _mcp_server_ids() -> list[str]:
    from app.stores import mcp
    return [s["id"] for s in mcp.list_servers()]


def _gateway_aliases() -> list[str]:
    from app.stores import ai
    return [m["alias"] for m in ai.list_models()]


def _gateway_creator(alias: str) -> str | None:
    from app.stores import ai
    return (ai.get_model_by_alias(alias) or {}).get("created_by")


def _index_names() -> list[str]:
    from app.stores import vector
    return [i["name"] for i in vector.list_indexes()]


def _index_creator(name: str) -> str | None:
    from app.stores import vector
    return (vector.get_index(name) or {}).get("created_by")


def _eval_set_ids() -> list[str]:
    from app.stores import agents
    return [s["id"] for s in agents.list_sets()]


LEGACY["agent"] = Legacy(_agent_names, ("agent.create",), "target_id", _agent_creator)
LEGACY["skill"] = Legacy(_skill_names, ("skill.create", "skill.import"), "target_id", _skill_creator)
LEGACY["mcp-server"] = Legacy(_mcp_server_ids, ("mcp.server.create",))
LEGACY["gateway-endpoint"] = Legacy(_gateway_aliases, ("gateway.model.create",), "target_name", _gateway_creator)
LEGACY["vector-index"] = Legacy(_index_names, ("vector.index.create",), "target_id", _index_creator)
LEGACY["eval-set"] = Legacy(_eval_set_ids, ("eval.set.create", "eval.set.import"))


# ------------------------------------------------------------------------------------------------------------ ingestion pipelines

def _pipeline_ids() -> list[str]:
    from app.stores import ingest
    return [str(p["id"]) for p in ingest.list_pipelines()]


def _pipeline_run_as(ident: str) -> str | None:
    """The person who last saved the pipeline: weaker than the audit log (it names the last editor, not the creator), but the only record a pipeline made before its audit
    rows were kept has."""
    from app.stores import ingest
    return ingest.get_pipeline(int(ident))["run_as"]


LEGACY["ingestion-pipeline"] = Legacy(_pipeline_ids, ("ingestion.create",), "target_id", fallback=_pipeline_run_as)
