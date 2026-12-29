# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The authorizing front of the managed MLflow tracking server: `/api/2.0/mlflow`, `/api/3.0/mlflow` and `/api/2.0/mlflow-artifacts` of the platform's own API.

The real `mlflow` client works against it unchanged (`MLFLOW_TRACKING_URI` = the workspace address, `MLFLOW_TRACKING_TOKEN` = an API token). The MLflow server itself listens
on loopback behind a credential only the platform holds (app/ml/guard.py), so this is the one way in for people and their code. Every request is
authenticated by the platform's middleware (session, API token or OAuth access token, token scopes, account rules), then authorized here, per object, with the decisions
the REST routers use (`experiments._need`, `models._need`, `rbac.visible`; creator CAN_MANAGE, grants, private by default):

  * `API_ROUTES` and `ARTIFACT_ROUTES` are the whole table. A path or method they do not list is refused (403), whatever MLflow would do with it: the AI gateway of MLflow,
    review queues, datasets, scorers, webhooks, prompt optimisation, workspaces, GraphQL, presigned and multipart artifact URLs and the OTLP intake are not served.
  * Each entry resolves the object a request names (experiment id, run id and the experiment it belongs to, logged model, trace, registered model name, artifact path) and
    asks for the level it needs: reading CAN_READ, changing runs, tags and artifacts CAN_EDIT, deleting, restoring and sharing CAN_MANAGE (stage changes
    CAN_MANAGE_STAGING_VERSIONS). A person who cannot read an object gets the answer a missing one gets (404). Every spelling of a field the server accepts is looked at
    (`experiment_id` and `experimentId`, repeated query values), so the id that is authorized is the id that is acted on.
  * Searches never show what the caller cannot read: experiment, registered model and model version searches are filtered with paging that stays correct (the page token is
    the platform's own: the server's token plus how many items of that page were consumed); every explicit experiment list of a run, trace or logged model search must be
    readable, as must every run, trace, logged model and model a request names.
  * Creating an experiment or a registered model records its creator (CAN_MANAGE) and the `lakehouse.owner` tag exactly as the REST routers do. Names of the platform's own
    trace experiments, custom artifact locations, `lakehouse.` tags and model versions whose source is not a run or logged model the caller can read are refused. What the
    REST routers protect (a model served by an endpoint cannot be renamed or deleted) is protected here too.

The platform's own code does not come through here: it reaches the server directly with `app.ml.SERVER_TOKEN`.
"""
from __future__ import annotations

import base64
import json
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import quote, unquote

import httpx
from fastapi import HTTPException
from mlflow.exceptions import _UnsupportedMultipartUploadException

from app.auth import rbac
from app.ml import MLFLOW_URI, server_headers, tracking
from app.ml.procs import ProcessError
from app.routers import experiments, models
from app.routers.ml_permissions import has_level, sees_all
from app.routers.settings import audit
from app.stores import ml as ml_store

READ, EDIT, MANAGE, STAGE = "CAN_READ", "CAN_EDIT", "CAN_MANAGE", "CAN_MANAGE_STAGING_VERSIONS"
EXPERIMENT, MODEL = experiments.KIND, models.KIND
RESERVED_TAGS = "lakehouse."
MAX_ROUNDS = 25  # server pages one filtered search reads before it hands back what it has, with a token to go on
LOOKUP_TIMEOUT = 15.0
_STATUS = {"RESOURCE_DOES_NOT_EXIST": 404, "INVALID_PARAMETER_VALUE": 400, "PERMISSION_DENIED": 403, "TEMPORARILY_UNAVAILABLE": 503, "RESOURCE_CONFLICT": 409}
_UNREACHABLE = "A managed ML service is not answering. It restarts on the next request; try again in a few seconds."
_EXP_ID = re.compile(r"^(0|[1-9][0-9]{0,17})$")
_RUN_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_OBJ_ID = re.compile(r"^[\w.:-]{1,200}$")


class Refusal(Exception):
    """An answer given here instead of forwarding: an MLflow style error body with the status of its code."""

    def __init__(self, code: str, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status or _STATUS.get(code, 400)

    def body(self) -> dict[str, str]:
        return {"error_code": self.code, "message": self.message}


def missing(what: str, key: str) -> Refusal:
    return Refusal("RESOURCE_DOES_NOT_EXIST", f"{what} '{key}' does not exist")


@dataclass
class Plan:
    """What to do with an authorized request: forward it (`path`, `query`, `body`), or answer it here (`reply`)."""
    path: str = ""
    query: list[tuple[str, str]] = field(default_factory=list)
    body: bytes | None = None
    stream_request: bool = False  # an artifact upload: the body is relayed as it arrives
    stream_reply: bool = False  # an artifact download: the answer is relayed as it arrives
    after: Callable[[int, bytes], tuple[int, bytes] | None] | None = None  # sees a buffered answer; may replace it (record a creator, hide an object)
    reply: tuple[int, dict[str, Any]] | None = None


@dataclass
class Call:
    p: dict[str, Any]
    method: str
    family: str  # "api": /api/{2.0,3.0}/mlflow, "artifacts": /api/2.0/mlflow-artifacts
    version: str
    rest: str
    query: list[tuple[str, str]]
    body: dict[str, Any] = field(default_factory=dict)
    raw: bytes = b""

    @property
    def src(self) -> dict[str, Any]:
        """Where the server reads the fields of this request from: a GET with a query string reads only that; anything else reads the JSON body (the query is ignored)."""
        if self.method == "GET" and self.query:
            out: dict[str, Any] = {}
            for k, v in self.query:
                out.setdefault(k, []).append(v)
            return out
        return self.body

    def vals(self, name: str, src: dict[str, Any] | None = None) -> list[str]:
        """Every value of a field (a scalar, a list, a repeated query value) as text; [] when absent. A camelCase spelling of the field is refused: the server accepts it, and the
        id that is authorized must be the id that is acted on."""
        data = self.src if src is None else src
        alias = _camel(name)
        if alias != name and alias in data:
            raise Refusal("INVALID_PARAMETER_VALUE", f"Use the field name '{name}', not '{alias}'")
        v = data.get(name)
        items = v if isinstance(v, list) else [] if v is None else [v]
        out = []
        for i in items:
            if isinstance(i, bool) or not isinstance(i, (str, int)):
                raise Refusal("INVALID_PARAMETER_VALUE", f"'{name}' must be text")
            out.append(str(i))
        return out

    def one(self, name: str, src: dict[str, Any] | None = None, required: bool = True) -> str | None:
        found = self.vals(name, src)
        if len(set(found)) > 1:
            raise Refusal("INVALID_PARAMETER_VALUE", f"'{name}' was given more than once")
        if not found and required:
            raise Refusal("INVALID_PARAMETER_VALUE", f"'{name}' is required")
        return found[0] if found else None

    def node(self, *names: str) -> dict[str, Any]:
        """The nested object at `names` of the body ({} when absent), with the same refusal of a camelCase spelling at every level."""
        cur: Any = self.body
        for n in names:
            alias = _camel(n)
            if isinstance(cur, dict) and alias != n and alias in cur:
                raise Refusal("INVALID_PARAMETER_VALUE", f"Use the field name '{n}', not '{alias}'")
            cur = cur.get(n) if isinstance(cur, dict) else None
        return cur if isinstance(cur, dict) else {}

    def forward(self) -> Plan:
        path = f"/api/{self.version}/mlflow/{self.rest}"
        return Plan(path, list(self.query) if self.method == "GET" else [], self.raw or None)


def _camel(name: str) -> str:
    head, *tail = name.split("_")
    return head + "".join(t.capitalize() for t in tail)


# ------------------------------------------------------------------------------------------------------------------------------ the server

_raw_client = httpx.Client(base_url=MLFLOW_URI, headers=server_headers(), timeout=httpx.Timeout(LOOKUP_TIMEOUT, connect=5.0))


def _raw(method: str, path: str, **kw: Any) -> httpx.Response:
    try:
        return _raw_client.request(method, path, **kw)
    except httpx.HTTPError as e:
        raise Refusal("TEMPORARILY_UNAVAILABLE", _UNREACHABLE) from e


def _json(r: httpx.Response) -> dict[str, Any]:
    try:
        out = r.json()
    except ValueError:
        return {}
    return out if isinstance(out, dict) else {}


_ready_at = 0.0


def ensure_server() -> None:
    """Start the tracking server when it is not running (the first request of a cold platform waits for it); a probe younger than three seconds is not repeated."""
    global _ready_at
    if time.monotonic() - _ready_at < 3.0:
        return
    try:
        tracking.ensure_server()
    except ProcessError as e:
        raise Refusal("TEMPORARILY_UNAVAILABLE", str(e)) from e
    _ready_at = time.monotonic()


class _Cache:
    """Facts that never change (the experiment a run, a trace or a logged model belongs to; whether an experiment is one of the platform's own): remembered, bounded."""

    def __init__(self, size: int = 20000) -> None:
        self.items: OrderedDict[tuple[str, str], Any] = OrderedDict()
        self.size, self.lock = size, threading.Lock()

    def get(self, key: tuple[str, str]) -> Any:
        with self.lock:
            if key in self.items:
                self.items.move_to_end(key)
                return self.items[key]
        return None

    def put(self, key: tuple[str, str], value: Any) -> None:
        with self.lock:
            self.items[key] = value
            self.items.move_to_end(key)
            while len(self.items) > self.size:
                self.items.popitem(last=False)


_cache = _Cache()


def _dig(data: Any, *names: str) -> Any:
    for n in names:
        data = data.get(n) if isinstance(data, dict) else None
    return data


def _owner_experiment(kind: str, key: str, path: str, dig: tuple[str, ...]) -> str:
    """The id of the experiment a run, trace or logged model belongs to, read from the server (a missing one is 404, the same answer an unreadable one gets)."""
    hit = _cache.get((kind, key))
    if hit is not None:
        return hit
    r = _raw("GET", path)
    if r.status_code >= 500:
        raise Refusal("TEMPORARILY_UNAVAILABLE", _UNREACHABLE)
    found = _dig(_json(r), *dig) if r.status_code == 200 else None
    if found is None or not _EXP_ID.match(str(found)):
        raise missing(kind, key)
    _cache.put((kind, key), str(found))
    return str(found)


def run_experiment(run_id: str) -> str:
    if not _RUN_ID.match(run_id):
        raise missing("Run", run_id)
    return _owner_experiment("Run", run_id, f"/api/2.0/mlflow/runs/get?run_id={quote(run_id, safe='')}", ("run", "info", "experiment_id"))


def trace_experiment(trace_id: str) -> str:
    if not _OBJ_ID.match(trace_id):
        raise missing("Trace", trace_id)
    return _owner_experiment("Trace", trace_id, f"/api/2.0/mlflow/traces/{quote(trace_id, safe='')}/info", ("trace_info", "experiment_id"))


def logged_model_experiment(model_id: str) -> str:
    if not _OBJ_ID.match(model_id):
        raise missing("Logged model", model_id)
    return _owner_experiment("Logged model", model_id, f"/api/2.0/mlflow/logged-models/{quote(model_id, safe='')}", ("model", "info", "experiment_id"))


def _private(experiment_id: str) -> bool:
    """Whether the experiment is one of the platform's own trace experiments (agents, Vyx), by its name."""
    hit = _cache.get(("private", experiment_id))
    if hit is not None:
        return hit
    r = _raw("GET", f"/api/2.0/mlflow/experiments/get?experiment_id={quote(experiment_id, safe='')}")
    if r.status_code != 200:
        raise missing("Experiment", experiment_id)
    value = str(_dig(_json(r), "experiment", "name") or "").startswith(experiments.PRIVATE_TRACE_PREFIXES)
    _cache.put(("private", experiment_id), value)
    return value


# ------------------------------------------------------------------------------------------------------------------------------ access


def _convert(fn: Callable[[], None]) -> None:
    """Run one of the routers' checks and turn the HTTPException it raises into an MLflow style answer."""
    try:
        fn()
    except HTTPException as e:
        code = {404: "RESOURCE_DOES_NOT_EXIST", 403: "PERMISSION_DENIED", 409: "RESOURCE_CONFLICT"}.get(e.status_code, "INVALID_PARAMETER_VALUE")
        raise Refusal(code, str(e.detail), e.status_code if e.status_code in (403, 404, 409) else 400) from e


def _withheld(p: dict[str, Any], experiment_id: str) -> bool:
    """A private trace experiment is for administrators, audit readers and the people who manage it; the REST routes show everyone else their own traces only, which an
    MLflow client cannot ask for, so everyone else gets nothing here."""
    return _private(experiment_id) and not (sees_all(p) or has_level(p, EXPERIMENT, experiment_id, MANAGE))


def need_experiment(c: Call, experiment_id: str, level: str = READ) -> None:
    if not _EXP_ID.match(experiment_id):
        raise missing("Experiment", experiment_id)
    _convert(lambda: experiments._need(c.p, experiment_id, level))  # noqa: SLF001 - the REST routers' own check: 404 without CAN_READ, 403 with the reason above it
    if _withheld(c.p, experiment_id):
        raise missing("Experiment", experiment_id)


def need_experiments(c: Call, name: str, level: str = READ, src: dict[str, Any] | None = None, required: bool = False) -> list[str]:
    ids = c.vals(name, src)
    if required and not ids:
        raise Refusal("INVALID_PARAMETER_VALUE", f"'{name}' is required")
    for i in ids:
        need_experiment(c, i, level)
    return ids


def need_run(c: Call, run_id: str, level: str = READ) -> str:
    experiment_id = run_experiment(run_id)
    need_experiment(c, experiment_id, level)
    return experiment_id


def need_trace(c: Call, trace_id: str, level: str = READ) -> str:
    experiment_id = trace_experiment(trace_id)
    need_experiment(c, experiment_id, level)
    return experiment_id


def need_logged_model(c: Call, model_id: str, level: str = READ) -> str:
    experiment_id = logged_model_experiment(model_id)
    need_experiment(c, experiment_id, level)
    return experiment_id


def need_model(c: Call, name: str, level: str = READ) -> None:
    _convert(lambda: models._need(c.p, name, level))  # noqa: SLF001


def _tags_ok(items: Any) -> None:
    """Tags are [{key, value}] (or a map, for traces): the keys the platform keeps for itself are refused."""
    keys = [t.get("key") for t in items if isinstance(t, dict)] if isinstance(items, list) else list(items) if isinstance(items, dict) else []
    if any(isinstance(k, str) and k.startswith(RESERVED_TAGS) for k in keys):
        raise Refusal("INVALID_PARAMETER_VALUE", f"Tag keys starting with {RESERVED_TAGS} are kept for the platform")


def _tag_key_ok(c: Call) -> None:
    _tags_ok([{"key": k} for k in c.vals("key") + c.vals("tag_key")])


def _check_model_tag(key: Any) -> None:
    if not isinstance(key, str) or not key.strip() or key.startswith(models.RESERVED):
        raise Refusal("INVALID_PARAMETER_VALUE", "Tag keys must not be empty or start with lakehouse. or mlflow.")


def _model_tags_ok(items: Any) -> None:
    for t in items if isinstance(items, list) else []:
        _check_model_tag(t.get("key") if isinstance(t, dict) else None)


def _audit(c: Call, action: str, kind: str, obj: str, name: str | None = None, details: dict[str, Any] | None = None) -> None:
    audit(c.p, action, kind, obj, name, details)


def _on_success(status: int, record: Callable[[], Any]) -> None:
    if status == 200:
        record()


# ------------------------------------------------------------------------------------------------------------------------------ searches


def _encode_token(raw: str | None, skip: int) -> str:
    return base64.urlsafe_b64encode(json.dumps({"t": raw, "s": skip}).encode()).decode()


def _decode_token(token: str | None) -> tuple[str | None, int]:
    if not token:
        return None, 0
    try:
        data = json.loads(base64.urlsafe_b64decode(token.encode()))
        raw, skip = data["t"], data["s"]
    except (ValueError, KeyError, TypeError):
        raise Refusal("INVALID_PARAMETER_VALUE", "Invalid page token") from None
    if (raw is not None and not isinstance(raw, str)) or not isinstance(skip, int) or isinstance(skip, bool) or skip < 0:
        raise Refusal("INVALID_PARAMETER_VALUE", "Invalid page token")
    return raw, skip


def _flat(params: dict[str, Any]) -> list[tuple[str, str]]:
    return [(k, str(x)) for k, v in params.items() for x in (v if isinstance(v, list) else [v])]


def _upstream(r: httpx.Response) -> Refusal:
    body = _json(r)
    return Refusal(str(body.get("error_code") or "INTERNAL_ERROR"), str(body.get("message") or "The ML service refused the request"), r.status_code)


def _filtered_search(c: Call, path: str, key: str, default_size: int, keep: Callable[[list[dict[str, Any]]], set[int]]) -> Plan:
    """A search the caller sees only the readable part of. `keep` returns the indexes of the page items they may see. Paging stays exact: the next token names the server's
    page and how many of its items were consumed, so a page is full whenever more readable items exist."""
    size = default_size
    if (asked := c.one("max_results", required=False)) is not None:
        if not asked.isdigit() or int(asked) < 1:
            raise Refusal("INVALID_PARAMETER_VALUE", "max_results must be a positive number")
        size = int(asked)
    raw_token, skip = _decode_token(c.one("page_token", required=False))
    base = {k: v for k, v in c.src.items() if k not in ("page_token", "max_results")}
    out: list[dict[str, Any]] = []
    next_token: str | None = None
    for _ in range(MAX_ROUNDS):
        params = {**base, "max_results": size, **({"page_token": raw_token} if raw_token else {})}
        r = _raw("GET", path, params=_flat(params)) if c.method == "GET" else _raw("POST", path, json=params)
        if r.status_code != 200:
            raise _upstream(r)
        page = _json(r)
        items = page.get(key) or []
        allowed = keep(items)
        for i in range(skip, len(items)):
            if i in allowed:
                if len(out) < size:
                    out.append(items[i])
                else:  # the first readable item after a full page: the next page starts exactly here, so the last page is never empty
                    next_token = _encode_token(raw_token, i)
                    break
        if next_token:
            break
        raw_token, skip = page.get("next_page_token") or None, 0
        if not raw_token:
            break
    else:
        next_token = _encode_token(raw_token, 0)
    return Plan(reply=(200, {key: out, **({"next_page_token": next_token} if next_token else {})}))


def _search_experiments(c: Call, m: re.Match[str]) -> Plan:
    def keep(items: list[dict[str, Any]]) -> set[int]:
        ids = [str(e.get("experiment_id")) for e in items]
        readable = rbac.visible(c.p["id"], EXPERIMENT, ids, READ)
        privileged = sees_all(c.p)
        return {i for i, e in enumerate(items) if ids[i] in readable and (privileged or not str(e.get("name") or "").startswith(experiments.PRIVATE_TRACE_PREFIXES)
                                                                     or has_level(c.p, EXPERIMENT, ids[i], MANAGE))}
    return _filtered_search(c, "/api/2.0/mlflow/experiments/search", "experiments", 1000, keep)


def _by_model_name(c: Call, path: str, key: str, default_size: int) -> Plan:
    def keep(items: list[dict[str, Any]]) -> set[int]:
        names = [str(x.get("name")) for x in items]
        readable = rbac.visible(c.p["id"], MODEL, names, READ)
        return {i for i, n in enumerate(names) if n in readable}
    return _filtered_search(c, path, key, default_size, keep)


def _search_models(c: Call, m: re.Match[str]) -> Plan:
    return _by_model_name(c, "/api/2.0/mlflow/registered-models/search", "registered_models", 100)


def _search_versions(c: Call, m: re.Match[str]) -> Plan:
    return _by_model_name(c, "/api/2.0/mlflow/model-versions/search", "model_versions", 10000)


# ------------------------------------------------------------------------------------------------------------------------------ experiments and runs


def _create_experiment(c: Call, m: re.Match[str]) -> Plan:
    name = (c.one("name") or "").strip()
    if not name or len(name) > 256:
        raise Refusal("INVALID_PARAMETER_VALUE", "The experiment name must have 1 to 256 characters")
    _convert(lambda: experiments._not_reserved(name))  # noqa: SLF001
    if c.one("artifact_location", required=False):
        raise Refusal("INVALID_PARAMETER_VALUE", "A custom artifact location is not supported here: artifacts are stored by the platform")
    tags = c.body.get("tags") or []
    _tags_ok(tags)
    body = {**c.body, "name": name, "tags": [*tags, {"key": experiments.TYPE_TAG, "value": "machine_learning"}, {"key": experiments.OWNER_TAG, "value": c.p["username"]}]}

    def after(status: int, data: bytes) -> None:
        if status == 200:
            made = str(_dig(json.loads(data or b"{}"), "experiment_id") or "")
            if made:
                ml_store.set_owner(EXPERIMENT, made, c.p["username"])  # the creator holds CAN_MANAGE before the client learns the id
                _audit(c, "experiment.create", "experiment", made, name)
    return Plan(f"/api/{c.version}/mlflow/experiments/create", body=json.dumps(body).encode(), after=after)


def _experiment_by_name(c: Call, m: re.Match[str]) -> Plan:
    name = c.one("experiment_name") or ""

    def after(status: int, data: bytes) -> tuple[int, bytes] | None:
        if status != 200:
            return None
        try:
            need_experiment(c, str(_dig(json.loads(data or b"{}"), "experiment", "experiment_id") or ""))
        except Refusal:
            return 404, json.dumps({"error_code": "RESOURCE_DOES_NOT_EXIST", "message": f"Could not find experiment with name '{name}'"}).encode()
        return None
    return Plan(f"/api/{c.version}/mlflow/experiments/get-by-name", list(c.query), after=after)


def _experiment(level: str, tag: bool = False) -> Callable[[Call, re.Match[str]], Plan]:
    def handle(c: Call, m: re.Match[str]) -> Plan:
        need_experiments(c, "experiment_id", level, required=True)
        if tag:
            _tag_key_ok(c)
        return c.forward()
    return handle


def _delete_or_restore(target: str, action: str) -> Callable[[Call, re.Match[str]], Plan]:
    """Deleting a deleted experiment, or restoring an active one, answers 200 again, as the REST routes do (MLflow itself answers 404 the second time)."""
    def handle(c: Call, m: re.Match[str]) -> Plan:
        need_experiments(c, "experiment_id", MANAGE, required=True)
        eid = c.one("experiment_id") or ""
        if _dig(_json(_raw("GET", f"/api/2.0/mlflow/experiments/get?experiment_id={quote(eid, safe='')}")), "experiment", "lifecycle_stage") == target:
            return Plan(reply=(200, {}))
        plan = c.forward()
        plan.after = lambda status, data: _on_success(status, lambda: _audit(c, action, "experiment", eid))
        return plan
    return handle


def _update_experiment(c: Call, m: re.Match[str]) -> Plan:
    ids = need_experiments(c, "experiment_id", EDIT, required=True)
    new = c.one("new_name", required=False)
    if new is not None:
        if any(_private(i) for i in ids):
            raise Refusal("INVALID_PARAMETER_VALUE", "The platform's own trace experiments cannot be renamed")
        if not new.strip():
            raise Refusal("INVALID_PARAMETER_VALUE", "The experiment name cannot be empty")
        _convert(lambda: experiments._not_reserved(new.strip()))  # noqa: SLF001
    plan = c.forward()
    plan.after = lambda status, data: _on_success(status, lambda: _audit(c, "experiment.rename", "experiment", ids[0], new))
    return plan


def _create_run(c: Call, m: re.Match[str]) -> Plan:
    need_experiments(c, "experiment_id", EDIT, required=True)
    _tags_ok(c.body.get("tags") or [])
    return c.forward()


def _run(level: str, tags: bool = False, with_models: bool = False) -> Callable[[Call, re.Match[str]], Plan]:
    """A request about one run. The server takes `run_id`, else the deprecated `run_uuid`: both are authorized when both are present."""
    def handle(c: Call, m: re.Match[str]) -> Plan:
        ids = c.vals("run_id") + c.vals("run_uuid")
        if not ids:
            raise Refusal("INVALID_PARAMETER_VALUE", "'run_id' is required")
        for rid in ids:
            need_run(c, rid, level)
        if tags:
            _tags_ok(c.body.get("tags") or [])
            _tag_key_ok(c)
        if with_models:
            for item in c.body.get("models") or []:
                if isinstance(item, dict) and "model_id" in item:
                    need_logged_model(c, str(item["model_id"]), READ)
        return c.forward()
    return handle


def _experiment_ids(c: Call, m: re.Match[str]) -> Plan:
    """Runs and logged models are searched in the experiments the request lists: each must be readable (an empty list finds nothing, as on the server)."""
    need_experiments(c, "experiment_ids", READ)
    return c.forward()


def _history_bulk(c: Call, m: re.Match[str]) -> Plan:
    ids = c.vals("run_ids")
    if not ids:
        raise Refusal("INVALID_PARAMETER_VALUE", "'run_ids' is required")
    for rid in ids:
        need_run(c, rid, READ)
    return c.forward()


def _run_artifacts(c: Call, m: re.Match[str]) -> Plan:
    need_run(c, c.one("run_id") or "", READ)
    _clean_artifact_path(c.one("path", required=False) or "")
    return c.forward()


def _create_logged_model(c: Call, m: re.Match[str]) -> Plan:
    need_experiments(c, "experiment_id", EDIT, required=True)
    if (rid := c.one("source_run_id", required=False)) is not None:
        need_run(c, rid, READ)
    _tags_ok(c.body.get("tags") or [])
    return c.forward()


def _logged_model(level: str) -> Callable[[Call, re.Match[str]], Plan]:
    def handle(c: Call, m: re.Match[str]) -> Plan:
        need_logged_model(c, m.group("id"), level)
        if level != READ:
            _tags_ok(c.body.get("tags") or [])
            if m.groupdict().get("key") is not None:
                _tags_ok([{"key": m.group("key")}])
        return c.forward()
    return handle


# ------------------------------------------------------------------------------------------------------------------------------ traces
# Version 3 names the experiment inside `trace.trace_info.trace_location.mlflow_experiment`, version 2 at the top; everything else goes by trace id.


def _start_trace(c: Call, m: re.Match[str]) -> Plan:
    if c.version == "3.0":
        ids = c.vals("experiment_id", c.node("trace", "trace_info", "trace_location", "mlflow_experiment"))
        _tags_ok(c.node("trace", "trace_info").get("tags") or {})
    else:
        ids = c.vals("experiment_id")
        _tags_ok(c.body.get("tags") or [])
    if not ids:
        raise Refusal("INVALID_PARAMETER_VALUE", "The trace must name an MLflow experiment")
    for i in ids:
        need_experiment(c, i, EDIT)
    return c.forward()


def _trace(level: str, tags: bool = False) -> Callable[[Call, re.Match[str]], Plan]:
    def handle(c: Call, m: re.Match[str]) -> Plan:
        ids = [m.groupdict()["id"]] if m.groupdict().get("id") else c.vals("trace_id") + c.vals("request_id")
        if not ids:
            raise Refusal("INVALID_PARAMETER_VALUE", "'trace_id' is required")
        for t in ids:
            need_trace(c, t, level)
        if tags:
            _tag_key_ok(c)
            _tags_ok(c.body.get("tags") or {})
        return c.forward()
    return handle


def _assessment(level: str) -> Callable[[Call, re.Match[str]], Plan]:
    def handle(c: Call, m: re.Match[str]) -> Plan:
        for t in [m.group("id"), *c.vals("trace_id", c.node("assessment"))]:
            need_trace(c, t, level)
        return c.forward()
    return handle


def _traces_in(*fields: str) -> Callable[[Call, re.Match[str]], Plan]:
    """A request that names traces and experiments by id (batch reads, metrics): every one must be readable."""
    def handle(c: Call, m: re.Match[str]) -> Plan:
        for f in fields:
            if f.startswith("experiment"):
                need_experiments(c, f, READ)
            else:
                for t in c.vals(f):
                    need_trace(c, t, READ)
        return c.forward()
    return handle


def _search_traces(c: Call, m: re.Match[str]) -> Plan:
    if c.version != "3.0":
        return _experiment_ids(c, m)
    locations = c.body.get("locations") or []
    if not isinstance(locations, list):
        raise Refusal("INVALID_PARAMETER_VALUE", "'locations' must be a list")
    for loc in locations:
        if not isinstance(loc, dict) or set(loc) - {"type", "mlflow_experiment"} or loc.get("type", "MLFLOW_EXPERIMENT") != "MLFLOW_EXPERIMENT":
            raise Refusal("INVALID_PARAMETER_VALUE", "Only MLflow experiments can be searched here")
        ids = c.vals("experiment_id", loc.get("mlflow_experiment") if isinstance(loc.get("mlflow_experiment"), dict) else {})
        if not ids:
            raise Refusal("INVALID_PARAMETER_VALUE", "Every location must name an MLflow experiment")
        for i in ids:
            need_experiment(c, i, READ)
    return c.forward()


def _delete_traces(c: Call, m: re.Match[str]) -> Plan:
    need_experiments(c, "experiment_id", EDIT, required=True)
    return c.forward()


def _link_traces(c: Call, m: re.Match[str]) -> Plan:
    need_run(c, c.one("run_id") or "", EDIT)
    for t in c.vals("trace_ids"):
        need_trace(c, t, EDIT)
    return c.forward()


# ------------------------------------------------------------------------------------------------------------------------------ registered models and versions


def _create_model(c: Call, m: re.Match[str]) -> Plan:
    name = (c.one("name") or "").strip()
    _convert(lambda: models._check_name(name))  # noqa: SLF001
    tags = c.body.get("tags") or []
    _model_tags_ok(tags)
    body = {**c.body, "name": name, "tags": [*tags, {"key": models.OWNER_TAG, "value": c.p["username"]}]}

    def after(status: int, data: bytes) -> None:
        if status == 200:
            made = str(_dig(json.loads(data or b"{}"), "registered_model", "name") or name)
            ml_store.set_owner(MODEL, made, c.p["username"])
            _audit(c, "model.create", "model", made, made)
    return Plan(f"/api/{c.version}/mlflow/registered-models/create", body=json.dumps(body).encode(), after=after)


def _not_served(c: Call, name: str) -> None:
    if models._serving_of(name):  # noqa: SLF001
        raise Refusal("RESOURCE_CONFLICT", "Serving endpoints still use this model; delete or re-point them first", 409)


def _alias_not_followed(c: Call, name: str) -> None:
    alias = c.one("alias", required=False)
    if any(e["model_name"] == name and e["ref_type"] == "alias" and e["ref"] == alias for e in ml_store.list_endpoints()):
        raise Refusal("RESOURCE_CONFLICT", "A serving endpoint follows this alias; delete or re-point it first", 409)


def _alias_move_needs_code(c: Call, name: str) -> None:
    """The REST route's rule (`models.check_alias_move`): moving an alias an endpoint follows needs code.execute."""
    _convert(lambda: models.check_alias_move(c.p, name, c.one("alias", required=False) or ""))


def _version_not_served(c: Call, name: str) -> None:
    version = c.one("version") or ""
    aliases = _dig(_json(_raw("GET", "/api/2.0/mlflow/model-versions/get", params={"name": name, "version": version})), "model_version", "aliases") or []
    for e in ml_store.list_endpoints():
        if e["model_name"] == name and (e["ref_type"] == "version" and e["ref"] == version or e["ref_type"] == "alias" and e["ref"] in aliases):
            raise Refusal("RESOURCE_CONFLICT", "A serving endpoint uses this version; delete or re-point it first", 409)


def _model(level: str, *, key: bool = False, guard: Callable[[Call, str], None] | None = None, action: str | None = None) -> Callable[[Call, re.Match[str]], Plan]:
    """A request about one registered model (`name`). `guard` is a rule of the REST routes the request must also meet: a model, version or alias an endpoint serves stays."""
    def handle(c: Call, m: re.Match[str]) -> Plan:
        name = c.one("name") or ""
        need_model(c, name, level)
        if key:
            for k in c.vals("key"):
                _check_model_tag(k)
        if guard:
            guard(c, name)
        plan = c.forward()
        if action:
            plan.after = lambda status, data: _on_success(status, lambda: _audit(c, action, "model", name, name, {"version": c.one("version", required=False)}))
        return plan
    return handle


def _rename_model(c: Call, m: re.Match[str]) -> Plan:
    name, new = c.one("name") or "", (c.one("new_name") or "").strip()
    need_model(c, name, MANAGE)
    _convert(lambda: models._check_name(new))  # noqa: SLF001
    _not_served(c, name)
    plan = c.forward()

    def renamed() -> None:
        ml_store.rename_acl(MODEL, name, new)
        _audit(c, "model.rename", "model", new, new, {"from": name})
    plan.after = lambda status, data: _on_success(status, renamed)
    return plan


def _delete_model(c: Call, m: re.Match[str]) -> Plan:
    name = c.one("name") or ""
    need_model(c, name, MANAGE)
    _not_served(c, name)
    plan = c.forward()

    def deleted() -> None:
        ml_store.delete_acl(MODEL, name)
        _audit(c, "model.delete", "model", name, name)
    plan.after = lambda status, data: _on_success(status, deleted)
    return plan


def _create_version(c: Call, m: re.Match[str]) -> Plan:
    name = c.one("name") or ""
    need_model(c, name, EDIT)
    run_ids, model_ids = c.vals("run_id"), c.vals("model_id")
    if not run_ids and not model_ids:
        raise Refusal("INVALID_PARAMETER_VALUE", "A model version must name the run (run_id) or the logged model (model_id) its source belongs to")
    for r in run_ids:
        need_run(c, r, READ)  # registering copies the run's model and lineage out of its experiment
    for mid in model_ids:
        need_logged_model(c, mid, READ)
    if not (c.one("source") or "").startswith(("runs:/", "models:/m-", "mlflow-artifacts:/")):
        raise Refusal("INVALID_PARAMETER_VALUE", "The model version source must be a run, a logged model or a path in the platform's artifact store")
    tags = c.body.get("tags") or []
    _model_tags_ok(tags)
    body = {**c.body, "tags": [*tags, {"key": models.CREATOR_TAG, "value": c.p["username"]}]}
    return Plan(f"/api/{c.version}/mlflow/model-versions/create", body=json.dumps(body).encode(),
                after=lambda status, data: _on_success(status, lambda: _audit(c, "model.version.create", "model", name, name, {"run_id": (run_ids or [None])[0]})))


# ------------------------------------------------------------------------------------------------------------------------------ artifacts
# The path starts with the experiment id: `<experiment>/<run>/artifacts/...`, `<experiment>/models/<model>/artifacts/...`, `<experiment>/traces/<trace>/artifacts/...`.


def _clean_artifact_path(path: str) -> str:
    """The path without surrounding slashes. Refused: dot segments (also once more percent-decoded), empty segments inside, backslashes and control characters."""
    if any(ord(ch) < 32 or ch == "\\" for ch in path):
        raise Refusal("INVALID_PARAMETER_VALUE", "Invalid artifact path")
    parts = path.strip("/").split("/") if path.strip("/") else []
    for part in parts:
        once = unquote(part)
        if part in ("", ".", "..") or once in (".", "..") or "/" in once or "\\" in once:
            raise Refusal("INVALID_PARAMETER_VALUE", "Invalid artifact path")
    return "/".join(parts)


def _artifact_experiment(path: str) -> str:
    first = path.split("/", 1)[0]
    if not _EXP_ID.match(first):
        raise missing("Artifact", path)
    return first


def _artifacts_list(c: Call, m: re.Match[str]) -> Plan:
    path = _clean_artifact_path(c.one("path", required=False) or "")
    if path:
        need_experiment(c, _artifact_experiment(path), READ)
        return Plan(f"/api/{c.version}/mlflow-artifacts/artifacts", [("path", path)])

    def after(status: int, data: bytes) -> tuple[int, bytes] | None:
        if status != 200:
            return None
        listing = json.loads(data or b"{}")
        files = listing.get("files") or []
        ids = [str(f.get("path")) for f in files]
        readable = rbac.visible(c.p["id"], EXPERIMENT, [i for i in ids if _EXP_ID.match(i)], READ)
        listing["files"] = [f for f, i in zip(files, ids) if i in readable and not _withheld(c.p, i)]
        return 200, json.dumps(listing).encode()
    return Plan(f"/api/{c.version}/mlflow-artifacts/artifacts", after=after)


def _artifact(level: str) -> Callable[[Call, re.Match[str]], Plan]:
    def handle(c: Call, m: re.Match[str]) -> Plan:
        path = _clean_artifact_path(m.group("path"))
        if not path:
            raise Refusal("INVALID_PARAMETER_VALUE", "Invalid artifact path")
        need_experiment(c, _artifact_experiment(path), level)
        return Plan(f"/api/{c.version}/mlflow-artifacts/artifacts/{quote(path)}", stream_request=c.method == "PUT", stream_reply=c.method == "GET")
    return handle


def _multipart(c: Call, m: re.Match[str]) -> Plan:
    """Multipart uploads need presigned URLs the platform's artifact store does not have: the client is told so and falls back to one request per file."""
    raise Refusal("INVALID_PARAMETER_VALUE", _UnsupportedMultipartUploadException.MESSAGE)


def _server_info(c: Call, m: re.Match[str]) -> Plan:
    return c.forward()


# ------------------------------------------------------------------------------------------------------------------------------ the table


@dataclass(frozen=True)
class Route:
    methods: frozenset[str]
    regex: re.Pattern[str]
    scope: str  # "read" or "write": the token scope level the route needs (scripts/check_mlflow_auth.py compares it with app.auth.scopes)
    handle: Callable[[Call, re.Match[str]], Plan]


def _r(methods: str, pattern: str, scope: str, handle: Callable[[Call, re.Match[str]], Plan]) -> Route:
    return Route(frozenset(methods.split("|")), re.compile(pattern), scope, handle)


_ID = r"(?P<id>[A-Za-z0-9_.:-]{1,200})"
API_ROUTES: tuple[Route, ...] = (
    _r("POST", r"experiments/create$", "write", _create_experiment),
    _r("GET", r"experiments/get$", "read", _experiment(READ)),
    _r("GET", r"experiments/get-by-name$", "read", _experiment_by_name),
    _r("GET|POST", r"experiments/search$", "read", _search_experiments),
    _r("POST", r"experiments/update$", "write", _update_experiment),
    _r("POST", r"experiments/delete$", "write", _delete_or_restore("deleted", "experiment.delete")),
    _r("POST", r"experiments/restore$", "write", _delete_or_restore("active", "experiment.restore")),
    _r("POST", r"experiments/(set-experiment-tag|delete-experiment-tag)$", "write", _experiment(EDIT, tag=True)),
    _r("POST", r"runs/create$", "write", _create_run),
    _r("GET", r"runs/get$", "read", _run(READ)),
    _r("POST", r"runs/search$", "read", _experiment_ids),
    _r("POST", r"runs/(update|delete|restore|log-metric|log-parameter|log-model)$", "write", _run(EDIT)),
    _r("POST", r"runs/(set-tag|delete-tag|log-batch)$", "write", _run(EDIT, tags=True)),
    _r("POST", r"runs/(log-inputs|outputs)$", "write", _run(EDIT, with_models=True)),
    _r("GET", r"metrics/get-history$", "read", _run(READ)),
    _r("GET", r"metrics/get-history-bulk-interval$", "read", _history_bulk),
    _r("GET", r"artifacts/list$", "read", _run_artifacts),
    _r("POST", r"logged-models$", "write", _create_logged_model),
    _r("POST", r"logged-models/search$", "read", _experiment_ids),
    _r("GET", rf"logged-models/{_ID}$", "read", _logged_model(READ)),
    _r("GET", rf"logged-models/{_ID}/artifacts/directories$", "read", _logged_model(READ)),
    _r("PATCH|DELETE", rf"logged-models/{_ID}$", "write", _logged_model(EDIT)),
    _r("POST", rf"logged-models/{_ID}/params$", "write", _logged_model(EDIT)),
    _r("PATCH", rf"logged-models/{_ID}/tags$", "write", _logged_model(EDIT)),
    _r("DELETE", rf"logged-models/{_ID}/tags/(?P<key>[^/]+)$", "write", _logged_model(EDIT)),
    _r("POST", r"traces$", "write", _start_trace),
    _r("GET", r"traces$", "read", _search_traces),
    _r("POST", r"traces/search$", "read", _search_traces),
    _r("POST", r"traces/(metrics|calculate-filter-correlation)$", "read", _traces_in("experiment_ids")),
    _r("POST", r"traces/batchGetInfos$", "read", _traces_in("trace_ids", "experiment_ids")),
    _r("GET", r"traces/batchGet$", "read", _traces_in("trace_ids", "experiment_ids")),
    _r("GET", r"traces/get$", "read", _trace(READ)),
    _r("POST", r"traces/delete-traces$", "write", _delete_traces),
    _r("POST", r"traces/link-to-run$", "write", _link_traces),
    _r("GET", rf"traces/{_ID}/info$", "read", _trace(READ)),
    _r("PATCH", rf"traces/{_ID}$", "write", _trace(EDIT, tags=True)),
    _r("GET", rf"traces/{_ID}$", "read", _trace(READ)),
    _r("PATCH|DELETE", rf"traces/{_ID}/tags$", "write", _trace(EDIT, tags=True)),
    _r("POST", rf"traces/{_ID}/assessments$", "write", _assessment(EDIT)),
    _r("GET", rf"traces/{_ID}/assessments/[A-Za-z0-9_.:-]{{1,200}}$", "read", _assessment(READ)),
    _r("PATCH|DELETE", rf"traces/{_ID}/assessments/[A-Za-z0-9_.:-]{{1,200}}$", "write", _assessment(EDIT)),
    _r("POST", r"registered-models/create$", "write", _create_model),
    _r("POST", r"registered-models/rename$", "write", _rename_model),
    _r("PATCH", r"registered-models/update$", "write", _model(EDIT)),
    _r("DELETE", r"registered-models/delete$", "write", _delete_model),
    _r("GET", r"registered-models/get$", "read", _model(READ)),
    _r("GET", r"registered-models/search$", "read", _search_models),
    _r("GET|POST", r"registered-models/get-latest-versions$", "read", _model(READ)),
    _r("POST", r"registered-models/set-tag$", "write", _model(EDIT, key=True)),
    _r("DELETE", r"registered-models/delete-tag$", "write", _model(EDIT, key=True)),
    _r("POST", r"registered-models/alias$", "write", _model(EDIT, guard=_alias_move_needs_code)),
    _r("DELETE", r"registered-models/alias$", "write", _model(EDIT, guard=_alias_not_followed)),
    _r("GET", r"registered-models/alias$", "read", _model(READ)),
    _r("POST", r"model-versions/create$", "write", _create_version),
    _r("PATCH", r"model-versions/update$", "write", _model(EDIT)),
    _r("POST", r"model-versions/transition-stage$", "write", _model(STAGE, action="model.version.stage")),
    _r("DELETE", r"model-versions/delete$", "write", _model(MANAGE, guard=_version_not_served, action="model.version.delete")),
    _r("GET", r"model-versions/get$", "read", _model(READ)),
    _r("GET", r"model-versions/search$", "read", _search_versions),
    _r("GET", r"model-versions/get-download-uri$", "read", _model(READ)),
    _r("POST", r"model-versions/set-tag$", "write", _model(EDIT, key=True)),
    _r("DELETE", r"model-versions/delete-tag$", "write", _model(EDIT, key=True)),
    _r("GET", r"server-info$", "read", _server_info),
)
ARTIFACT_ROUTES: tuple[Route, ...] = (
    _r("GET", r"artifacts$", "read", _artifacts_list),
    _r("GET", r"artifacts/(?P<path>.+)$", "read", _artifact(READ)),
    _r("PUT|DELETE", r"artifacts/(?P<path>.+)$", "write", _artifact(EDIT)),
    _r("POST", r"mpu/create/.+$", "write", _multipart),
)


def match(method: str, family: str, rest: str) -> tuple[Route, re.Match[str]] | None:
    for route in ARTIFACT_ROUTES if family == "artifacts" else API_ROUTES:
        if method in route.methods and (m := route.regex.match(rest)):
            return route, m
    return None


def prepare(c: Call) -> Plan:
    """Authorize one request and say what to do with it. Raises Refusal. Runs in a worker thread (the checks read SQLite and ask the server)."""
    found = match(c.method, c.family, c.rest)
    if found is None:
        raise Refusal("PERMISSION_DENIED", "This MLflow endpoint is not available on this server", 403)
    ensure_server()
    route, m = found
    return route.handle(c, m)
