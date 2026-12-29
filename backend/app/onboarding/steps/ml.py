# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Phase 9, ML and serving: experiments, the feature store, the model registry, model serving and evaluations. Every step applies to workspaces that chose the ML goal.

The MLflow tracking server is started on demand by the app, and a check must never start it. So the checks that count experiments, runs and registered models read
MLflow's own metadata file (`data/ml/mlflow.db`) read-only, and the actions talk to the managed server through the same client the routers use."""
from __future__ import annotations

import re
import sqlite3
from typing import Any, Callable

from app.auth import rbac
from app.ml import ML_DIR
from app.onboarding.model import Action, ActionResult, Check, Ctx, Field, Step, StepError, Where, check, item, plural
from app.stores import agents as agents_store
from app.stores import ml as ml_store

GOALS = ("ml",)
# The gate every write route sits behind (objects then have their own access lists, which an admin always passes).
WRITERS = ("catalog.write", "sql.execute", "admin.manage")
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,62}$")  # the feature store's rule for entity names and join keys


# ------------------------------------------------------------------------------------------------------------------------------------------------ helpers

def _link(id: str, label: str, href: str, description: str) -> Action:
    return Action(id, label, "link", href=href, description=description)


def _mlflow_count(sql: str) -> int:
    """One number from MLflow's metadata file, opened read-only. 0 while the file or its table does not exist yet (nothing was ever tracked)."""
    path = ML_DIR / "mlflow.db"
    if not path.exists():
        return 0
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
    try:
        return int(conn.execute(sql).fetchone()[0])
    except sqlite3.OperationalError as e:
        if "no such table" in str(e):
            return 0
        raise
    finally:
        conn.close()


def _text(params: dict[str, Any], key: str, limit: int, required: bool = False) -> str:
    value = params.get(key)
    if value is None or value == "":
        if required:
            raise StepError(422, f"{key} is required.")
        return ""
    if not isinstance(value, str) or len(value) > limit:
        raise StepError(422, f"{key} must be text of at most {limit} characters.")
    return value.strip()


def _mlflow(fn: Callable[[], Any]) -> Any:
    """Run a call against the managed MLflow server and turn its refusals into plain step errors."""
    from mlflow.exceptions import MlflowException

    from app.ml.errors import _plain
    from app.ml.procs import ProcessError
    try:
        return fn()
    except MlflowException as e:
        raise StepError(422, _plain(e.message)) from e
    except ProcessError as e:
        raise StepError(503, str(e)) from e


# ------------------------------------------------------------------------------------------------------------------------------------------------ experiments

def _experiments() -> int:
    return _mlflow_count("select count(*) from experiments where lifecycle_stage = 'active' and name != 'Default'")


def _experiment_check() -> Check:
    n = _experiments()
    return check(item("experiments", "An experiment exists", n > 0, plural(n, "experiment") if n else "None yet"))


def _create_experiment(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    from app.routers.experiments import NOTE_TAG, OWNER_TAG, PRIVATE_TRACE_PREFIXES, TYPE_TAG
    from app.ml import tracking
    ctx.require(*WRITERS)
    name = _text(params, "name", 256, required=True)
    if name.startswith(PRIVATE_TRACE_PREFIXES):
        raise StepError(422, "Names starting with " + " or ".join(PRIVATE_TRACE_PREFIXES) + " are kept for the platform's own traces.")
    description = _text(params, "description", 5000)

    def go() -> ActionResult:
        c = tracking.client(wait_for_startup=True)
        found = c.get_experiment_by_name(name)
        if found is not None and found.lifecycle_stage == "active":
            return ActionResult(changed=False, message="Already created.")
        if found is not None:
            if not rbac.can_object(ctx.pid, "experiment", str(found.experiment_id), "CAN_MANAGE"):
                raise StepError(403, "That experiment was deleted and belongs to someone else. Pick another name.", "forbidden")
            c.restore_experiment(found.experiment_id)
            ctx.audit("experiment.restore", "experiment", found.experiment_id, name)
            return ActionResult(message=f"Experiment {name} was restored.")
        tags = {TYPE_TAG: "machine_learning", OWNER_TAG: ctx.username}
        if description:
            tags[NOTE_TAG] = description
        eid = c.create_experiment(name, tags=tags)
        ml_store.set_owner("experiment", str(eid), ctx.username)
        ctx.audit("experiment.create", "experiment", eid, name)
        return ActionResult(message=f"Experiment {name} was created.", data={"experiment_id": eid})

    return _mlflow(go)


def _delete_experiment(ctx: Ctx, params: dict[str, Any]) -> None:
    from app.ml import tracking
    ctx.require(*WRITERS)

    def go() -> None:
        c = tracking.client(wait_for_startup=True)
        found = c.get_experiment_by_name(_text(params, "name", 256, required=True))
        if found is not None and found.lifecycle_stage == "active" and rbac.can_object(ctx.pid, "experiment", str(found.experiment_id), "CAN_MANAGE"):
            c.delete_experiment(found.experiment_id)  # only what this person manages: an experiment someone else made under that name stays

    _mlflow(go)


_EXPERIMENT = Step(
    "ml.experiment", "ml", "Create an experiment",
    "An experiment is a folder for training runs. It keeps parameters, metrics and files so you can compare attempts.",
    ("Open Experiments and choose Create experiment.", "Give it a clear name, such as churn-model.", "Add a short description of what you try."),
    _experiment_check, Where("/experiments", "nav:/experiments"),
    (Action("create_experiment", "Create an experiment", "form", _create_experiment, WRITERS,
            (Field("name", "Name", "text", required=True, default="my-first-experiment"), Field("description", "Description", "text")),
            description="Creates an experiment in the managed MLflow tracking server. This starts the server if it is not running.",
            example={"name": "onboarding-experiment"}, undo=_delete_experiment),
     _link("open_experiments", "Open Experiments", "/experiments", "Browse experiments and runs.")),
    WRITERS, goals=GOALS, minutes=2)


def _runs_check() -> Check:
    n = _mlflow_count("select count(*) from runs where lifecycle_stage = 'active'")
    return check(item("runs", "A training run is logged", n > 0, plural(n, "run") if n else "None yet"))


_FIRST_RUN = Step(
    "ml.first_run", "ml", "Log a first training run",
    "A run records one attempt: its settings, its scores and the model it produced. Everything later in this phase builds on a run.",
    ("Open Experiments and use Train a sample model, or log a run from a notebook with MLflow.", "Open the run and check its metrics.", "Log the model so it can be registered."),
    _runs_check, Where("/experiments", "nav:/experiments"),
    (_link("open_experiments", "Open Experiments", "/experiments", "Train a sample model or see your runs."),),
    WRITERS, depends_on=("ml.experiment",), goals=GOALS, minutes=5)


# ------------------------------------------------------------------------------------------------------------------------------------------------ feature store

def _entity_check() -> Check:
    n = len(ml_store.list_entities())
    return check(item("entities", "An entity is defined", n > 0, plural(n, "entity", "entities") if n else "None yet"))


def _sync() -> None:
    from app.ml import feast_repo as fr
    try:
        fr.apply(ml_store.list_entities(), ml_store.list_views(), ml_store.list_services())
    except RuntimeError as e:
        raise StepError(422, str(e)) from e


def _create_entity(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*WRITERS)
    name, key = _text(params, "name", 63, required=True), _text(params, "join_key", 63, required=True)
    value_type = _text(params, "value_type", 10) or "INT64"
    if not _NAME.match(name):
        raise StepError(422, "name must start with a letter and use only letters, digits and underscores (at most 63).")
    if not _NAME.match(key):
        raise StepError(422, "join_key must start with a letter and use only letters, digits and underscores.")
    if value_type not in ("INT64", "STRING"):
        raise StepError(422, "value_type must be INT64 or STRING.")
    if ml_store.get_entity(name):
        return ActionResult(changed=False, message="Already created.")
    ml_store.put_entity(name, key, value_type, _text(params, "description", 500) or None, ctx.username)
    try:
        _sync()
    except StepError:
        ml_store.delete_entity(name)
        raise
    ctx.audit("feature.entity.create", "entity", name, name)
    return ActionResult(message=f"Entity {name} was defined.")


def _delete_entity(ctx: Ctx, params: dict[str, Any]) -> None:
    ctx.require(*WRITERS)
    name = _text(params, "name", 63, required=True)
    entity = ml_store.get_entity(name)
    if entity and (entity["created_by"] == ctx.username or ctx.holds("admin.manage")) and not any(v["entity"] == name for v in ml_store.list_views()):
        ml_store.delete_entity(name)
        _sync()
        ctx.audit("feature.entity.delete", "entity", name, name)


_FEATURES_ENTITY = Step(
    "ml.features_entity", "ml", "Define a feature entity",
    "An entity is the thing features describe, such as a customer or a device, and the column that identifies it.",
    ("Open Features and choose Entities.", "Name the entity, for example customer.", "Give its join key, for example customer_id, and its type."),
    _entity_check, Where("/features", "nav:/features"),
    (Action("create_entity", "Define an entity", "form", _create_entity, WRITERS,
            (Field("name", "Entity name", "text", required=True, default="customer"), Field("join_key", "Join key column", "text", required=True, default="customer_id"),
             Field("value_type", "Key type", "select", (("INT64", "Whole number"), ("STRING", "Text")), False, "INT64"), Field("description", "Description", "text")),
            description="Defines the entity and applies it to the Feast repository.", example={"name": "customer", "join_key": "customer_id", "value_type": "INT64"},
            undo=_delete_entity),
     _link("open_features", "Open Features", "/features", "Entities, views and services.")),
    WRITERS, goals=GOALS, minutes=2)


def _view_check() -> Check:
    views = ml_store.list_views()
    exported = sum(1 for v in views if v.get("exported_at"))
    return check(item("views", "A feature view exists", bool(views), plural(len(views), "feature view") if views else "None yet"),
                 item("exported", "Its data is copied for Feast", bool(views) and exported == len(views),
                      f"{exported} of {len(views)} copied" if views else "Not required yet"))


_FEATURES_VIEW = Step(
    "ml.features_view", "ml", "Create a feature view from a table",
    "A feature view turns columns of a warehouse table into named features that models can read the same way in training and in production.",
    ("Open Features, Feature views, Create.", "Choose the table, the key column and the feature columns.", "Add a timestamp column if the values change over time.", "Save. The data is copied for Feast."),
    _view_check, Where("/features", "nav:/features"),
    (_link("open_features", "Open Features", "/features", "A view reads a table you choose, so you create it there."),),
    WRITERS, depends_on=("ml.features_entity",), goals=GOALS, minutes=4)


def _serve_check() -> Check:
    services = ml_store.list_services()
    running = ml_store.get_flag("feast_server") == "running"
    return check(item("services", "A feature service groups features", bool(services), plural(len(services), "service") if services else "None yet"),
                 item("server", "The online feature server is set to run", running, "Set to run" if running else "Stopped"))


_FEATURES_SERVE = Step(
    "ml.features_serve", "ml", "Group and serve features",
    "A feature service bundles the features one model needs. The online server then answers lookups in milliseconds.",
    ("Open Features, Feature services, and create one from your views.", "Run Materialize so the online store has values.", "Open the Server tab and start it."),
    _serve_check, Where("/features", "nav:/features"),
    (_link("open_features", "Open Features", "/features", "Create a service, materialize and start the server."),),
    WRITERS, depends_on=("ml.features_view",), goals=GOALS, optional=True, minutes=5)


# ------------------------------------------------------------------------------------------------------------------------------------------------ registry and serving

def _model_check() -> Check:
    n = _mlflow_count("select count(*) from registered_models")
    return check(item("models", "A registered model exists", n > 0, plural(n, "registered model") if n else "None yet"))


def _create_model(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    from app.ml import registry, tracking
    from app.routers.models import OWNER_TAG
    ctx.require(*WRITERS)
    name = _text(params, "name", 256, required=True)
    if not registry.valid_name(name):
        raise StepError(422, registry.NAME_RULES)

    def go() -> ActionResult:
        from mlflow.exceptions import MlflowException
        c = tracking.client(wait_for_startup=True)
        try:
            c.get_registered_model(name)
            return ActionResult(changed=False, message="Already created.")
        except MlflowException:
            pass
        m = c.create_registered_model(name, description=_text(params, "description", 5000) or None, tags={OWNER_TAG: ctx.username})
        ml_store.set_owner("registered-model", m.name, ctx.username)
        ctx.audit("model.create", "model", m.name, m.name)
        return ActionResult(message=f"Registered model {m.name} was created.")

    return _mlflow(go)


def _delete_model(ctx: Ctx, params: dict[str, Any]) -> None:
    from mlflow.exceptions import MlflowException
    from app.ml import tracking
    ctx.require(*WRITERS)

    def go() -> None:
        c = tracking.client(wait_for_startup=True)
        name = _text(params, "name", 256, required=True)
        try:
            c.get_registered_model(name)
        except MlflowException:
            return
        if rbac.can_object(ctx.pid, "registered-model", name, "CAN_MANAGE"):
            c.delete_registered_model(name)
            ml_store.delete_acl("registered-model", name)

    _mlflow(go)


_REGISTRY_MODEL = Step(
    "ml.registry_model", "ml", "Create a registered model",
    "The model registry is the shelf where approved models live, with versions, owners and labels such as Production.",
    ("Open Models and choose Register model.", "Name the model after the problem it solves.", "Add a description and an owner."),
    _model_check, Where("/models", "nav:/models"),
    (Action("create_model", "Create a registered model", "form", _create_model, WRITERS,
            (Field("name", "Model name", "text", required=True, default="my-first-model"), Field("description", "Description", "text")),
            description="Creates an empty registered model. Versions come from runs.", example={"name": "onboarding-model"}, undo=_delete_model),
     _link("open_models", "Open Models", "/models", "Browse the registry.")),
    WRITERS, depends_on=("ml.first_run",), goals=GOALS, minutes=2)


def _version_check() -> Check:
    n = _mlflow_count("select count(*) from model_versions where current_stage != 'Deleted_Internal'")
    return check(item("versions", "A model version is registered", n > 0, plural(n, "model version") if n else "None yet"))


_REGISTRY_VERSION = Step(
    "ml.registry_version", "ml", "Register a model version",
    "A version is a frozen copy of a logged model. Serving and approvals always point at a version or an alias.",
    ("Open a run that logged a model.", "Choose Register model and pick your registered model.", "Give the version an alias such as champion."),
    _version_check, Where("/models", "nav:/models"),
    (_link("open_experiments", "Open Experiments", "/experiments", "Open a run and register its model."), _link("open_models", "Open Models", "/models", "See versions.")),
    WRITERS, depends_on=("ml.registry_model",), goals=GOALS, minutes=3)


def _serving_check() -> Check:
    endpoints = ml_store.list_endpoints()
    wanted = sum(1 for e in endpoints if e["desired_state"] == "running")
    return check(item("endpoints", "A serving endpoint exists", bool(endpoints), plural(len(endpoints), "endpoint") if endpoints else "None yet"),
                 item("running", "An endpoint is set to run", wanted > 0, plural(wanted, "endpoint") + " set to run" if wanted else "None set to run"),
                 note="Serving starts a scoring process on this machine for each running endpoint.")


_SERVING = Step(
    "ml.serving", "ml", "Serve a model",
    "A serving endpoint runs a registered model behind a URL, so apps and SQL can ask it for predictions.",
    ("Open Serving and choose Create endpoint.", "Pick the model and a version or alias.", "Start it, then use the Example tab to send a test request."),
    _serving_check, Where("/serving", "nav:/serving"),
    (_link("open_serving", "Open Serving", "/serving/new", "Create an endpoint. It starts a process, so you do it there."),),
    WRITERS, depends_on=("ml.registry_version",), goals=GOALS, optional=True, minutes=5)


# ------------------------------------------------------------------------------------------------------------------------------------------------ evaluations

def _evals_check() -> Check:
    sets = agents_store.list_sets()
    runs = agents_store.list_eval_runs()
    done = sum(1 for r in runs if r.get("status") == "done")
    return check(item("sets", "An evaluation set exists", bool(sets), plural(len(sets), "set") if sets else "None yet"),
                 item("runs", "An evaluation run finished", done > 0, plural(done, "finished run") if done else "None finished"))


def _create_eval_set(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*WRITERS)
    name = _text(params, "name", 120, required=True)
    raw = _text(params, "inputs", 20000, required=True)
    rows = [{"id": None, "input": line.strip(), "expected": None, "rubric": None} for line in raw.splitlines() if line.strip()]
    if not rows or len(rows) > 500:
        raise StepError(422, "inputs must hold 1 to 500 lines, one test input per line.")
    if any(len(r["input"]) > 20000 for r in rows):
        raise StepError(422, "inputs lines must be at most 20000 characters.")
    if any(s["name"] == name for s in agents_store.list_sets()):
        return ActionResult(changed=False, message="Already created.")
    try:
        s = agents_store.create_set(name, _text(params, "description", 1000), rows)
    except agents_store.Conflict as e:
        raise StepError(409, str(e)) from e
    ml_store.set_owner("eval-set", s["id"], ctx.username)
    ctx.audit("eval.set.create", "eval-set", s["id"], s["name"])
    return ActionResult(message=f"Evaluation set {name} was created with {plural(len(rows), 'input')}.")


def _delete_eval_set(ctx: Ctx, params: dict[str, Any]) -> None:
    ctx.require(*WRITERS)
    name = _text(params, "name", 120, required=True)
    for s in agents_store.list_sets():
        if s["name"] == name and rbac.can_object(ctx.pid, "eval-set", s["id"], "CAN_MANAGE"):
            agents_store.delete_set(s["id"])
            ml_store.delete_acl("eval-set", s["id"])
            ctx.audit("eval.set.delete", "eval-set", s["id"], name)


_EVALS = Step(
    "ml.evals", "ml", "Evaluate an agent or model",
    "An evaluation set is a list of test inputs. A judge model grades the answers of an agent or model, so you can compare versions before you ship.",
    ("Create an evaluation set with a few real test inputs.", "Start a run against an agent or a model and pick a judge.", "Compare runs and keep the better one."),
    _evals_check, Where("/ai-gateway?tab=evals", "nav:/ai-gateway"),
    (Action("create_eval_set", "Create an evaluation set", "form", _create_eval_set, WRITERS,
            (Field("name", "Set name", "text", required=True, default="my-first-set"), Field("inputs", "Test inputs", "multiline", required=True, help="One input per line."),
             Field("description", "Description", "text")),
            description="Creates a set from the lines you type. Expected answers can be added on the set page.",
            example={"name": "onboarding-set", "inputs": "What is 2 plus 2?\nName the capital of France."}, undo=_delete_eval_set),
     _link("open_evals", "Open evaluations", "/ai-gateway?tab=evals", "Start a run and compare results.")),
    WRITERS, goals=GOALS, optional=True, minutes=6)


STEPS: tuple[Step, ...] = (_EXPERIMENT, _FIRST_RUN, _FEATURES_ENTITY, _FEATURES_VIEW, _FEATURES_SERVE, _REGISTRY_MODEL, _REGISTRY_VERSION, _SERVING, _EVALS)
