# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`Client.docintel`: Document Intelligence from Python.

    with Client.from_config() as lh:
        run = lh.docintel.process("Invoices", path="invoice.pdf")
        print(run["extraction"]["values"], run["decision"]["outcome"])

Every method returns the server's JSON as plain dicts and lists (the shapes are in `backend/app/docintel/README.md`); the fully typed
generated client for the same routes is `Client.api`. Projects, schemas, taxonomies, policies, queues and evaluation sets can be named instead
of given by id. Errors are the SDK's usual ones; the server's stable error `code` is in `ApiError.body["code"]`.
"""
from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from .errors import LakehouseError, NotFound

if TYPE_CHECKING:
    from .client import Client

BASE = "/api/docintel"
KINDS = {"schema": "schemas", "taxonomy": "taxonomies", "policy": "policies"}
RUN_ACTIVE = {"queued", "running"}
EVAL_ACTIVE = {"queued", "running"}
BATCH_ACTIVE = {"queued", "running", "cancelling"}  # a paused batch waits for a person, so waiting for it would never end
GATE_METRICS = ("min_field_f1", "min_field_accuracy", "min_label_accuracy", "max_ece", "min_citation_precision", "max_p95_latency_ms")


def _seg(value: str) -> str:
    return quote(value, safe="")


def canonical(value: Any) -> str:
    """The text two configuration bodies are compared by."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _not_found(what: str, ref: str) -> NotFound:
    return NotFound(404, f"no {what} '{ref}'")


class DocIntel:
    def __init__(self, client: "Client") -> None:
        self._c = client

    def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        return self._c.call(method, BASE + path, **kwargs)

    def _all(self, path: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Every item of a paged list."""
        out: list[dict[str, Any]] = []
        while True:
            page = self._call("GET", path, params={**(params or {}), "limit": 500, "offset": len(out)})
            out.extend(page["items"])
            if not page["items"] or len(out) >= page["total"]:
                return out

    # ------------------------------------------------------------------ server

    def meta(self) -> dict[str, Any]:
        """Engines, supported formats, limits, model availability."""
        return self._call("GET", "/meta")

    def stats(self, project: str | None = None, *, days: int = 30) -> dict[str, Any]:
        return self._call("GET", "/stats", params={"project_id": self.project_id(project) if project else None, "days": days})

    # ------------------------------------------------------------------ projects

    def projects(self) -> list[dict[str, Any]]:
        return self._c.list_all(BASE + "/projects", items="items")

    def find_project(self, ref: str) -> dict[str, Any]:
        """By id or by exact name."""
        for p in self.projects():
            if ref in (p["id"], p["name"]):
                return p
        raise _not_found("project", ref)

    def project_id(self, ref: str) -> str:
        return self.find_project(ref)["id"]

    def create_project(self, name: str, *, description: str = "", settings: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._call("POST", "/projects", json={"name": name, "description": description, "settings": settings or {}})

    def update_project(self, project: str, *, name: str | None = None, description: str | None = None, settings: dict[str, Any] | None = None) -> dict[str, Any]:
        body = {k: v for k, v in (("name", name), ("description", description), ("settings", settings)) if v is not None}
        return self._call("PUT", f"/projects/{_seg(self.project_id(project))}", json=body)

    def set_defaults(self, project: str, *, schema: str | None = None, taxonomy: str | None = None, policy: str | None = None, queue: str | None = None,
                     label_schemas: dict[str, str] | None = None) -> dict[str, Any]:
        """Sets what `process` uses when a call names nothing: the default schema, taxonomy, policy and review queue, and the schema per classification label
        (`label_schemas={"finance/invoice": "invoice"}`). Configurations are given by name or id and always follow their latest version; what is not given is kept."""
        found = self.find_project(project)
        settings = dict(found["settings"])

        def latest(kind: str, ref: str) -> dict[str, Any]:
            return {"id": self.find_config(kind, ref, project=found["id"])["id"], "version": None}

        for key, kind, ref in (("default_schema", "schema", schema), ("default_taxonomy", "taxonomy", taxonomy), ("default_policy", "policy", policy)):
            if ref:
                settings[key] = latest(kind, ref)
        if queue:
            settings["default_queue"] = self._queue_id(found["id"], queue)
        if label_schemas:
            settings["label_schemas"] = {**(settings.get("label_schemas") or {}), **{label: latest("schema", ref) for label, ref in label_schemas.items()}}
        return self.update_project(found["id"], settings=settings)

    def delete_project(self, project: str, *, confirm: str) -> dict[str, Any]:
        """Deletes the project with everything in it. `confirm` must be the project's exact name."""
        return self._call("DELETE", f"/projects/{_seg(self.project_id(project))}", params={"confirm": confirm})

    # ------------------------------------------------------------------ documents

    def documents(self, project: str, *, q: str | None = None, status: str | None = None, label: str | None = None, needs_review: bool | None = None,
                  outcome: str | None = None) -> list[dict[str, Any]]:
        return self._all(f"/projects/{_seg(self.project_id(project))}/documents", {"q": q, "status": status, "label": label, "needs_review": needs_review, "outcome": outcome})

    def document(self, document_id: str) -> dict[str, Any]:
        return self._call("GET", f"/documents/{_seg(document_id)}")

    def upload(self, project: str, path: str | Path, *, metadata: dict[str, Any] | None = None, labels: list[str] | None = None) -> dict[str, Any]:
        """Stores a file as a document of the project. The same content twice returns the existing document."""
        file = Path(path)
        data = {"project_id": self.project_id(project)}
        if metadata:
            data["metadata"] = json.dumps(metadata)
        if labels:
            data["labels"] = ",".join(labels)
        with file.open("rb") as f:
            return self._c.request("POST", BASE + "/documents", data=data, files={"file": (file.name, f)}).json()

    def register(self, project: str, source: dict[str, Any], *, metadata: dict[str, Any] | None = None, labels: list[str] | None = None) -> dict[str, Any]:
        """Registers a document from a catalog volume path, a URL, base64 bytes or a workspace file: `source={"kind": "volume", "path": "cat.schema.vol/a.pdf"}`."""
        return self._call("POST", "/documents/register", json={"project_id": self.project_id(project), "source": source, "metadata": metadata or {}, "labels": labels or []})

    def delete_document(self, document_id: str) -> dict[str, Any]:
        return self._call("DELETE", f"/documents/{_seg(document_id)}")

    def read_document(self, document_id: str, view: str = "markdown") -> str:
        """The parsed document as `markdown` or `text`."""
        if view not in ("markdown", "text"):
            raise LakehouseError("view is markdown or text")
        return self._c.request("GET", f"{BASE}/documents/{_seg(document_id)}/{view}").text

    def download(self, document_id: str, dest: str | Path) -> Path:
        """Saves the original file. The file is written under a temporary name and renamed when complete."""
        data = self._c.request("GET", f"{BASE}/documents/{_seg(document_id)}/original").content
        target = Path(dest)
        tmp = target.with_name(target.name + ".part")
        tmp.write_bytes(data)
        tmp.replace(target)
        return target

    # ------------------------------------------------------------------ operations

    @staticmethod
    def _subject(document: str | None, source: dict[str, Any] | None) -> dict[str, Any]:
        if bool(document) == bool(source):
            raise LakehouseError("give either a document id or a source")
        return {"document_id": document} if document else {"source": source}

    def parse(self, document: str, *, options: dict[str, Any] | None = None, include_document: bool = False) -> dict[str, Any]:
        """The parse summary (and the whole parsed document with `include_document`). Cached by file content, parser and options."""
        return self._call("POST", "/parse", json={"document_id": document, "options": options, "include_document": include_document})

    def extract(self, document: str, schema: Any, *, options: dict[str, Any] | None = None, reuse: bool = True) -> dict[str, Any]:
        """`schema` is a stored schema ("<id>" or "<id>@1.2.0") or an inline body (a dict)."""
        return self._call("POST", "/extract", json={"document_id": document, "schema": schema, "options": options, "reuse": reuse})

    def classify(self, document: str, taxonomy: Any, *, options: dict[str, Any] | None = None, reuse: bool = True) -> dict[str, Any]:
        return self._call("POST", "/classify", json={"document_id": document, "taxonomy": taxonomy, "options": options, "reuse": reuse})

    def decide(self, policy: Any, *, facts: dict[str, Any] | None = None, run: str | None = None, document: str | None = None, project: str | None = None,
               execute: bool = False) -> dict[str, Any]:
        """Applies a policy to facts, a run's results or a document's latest run. Nothing is executed unless `execute=True`."""
        return self._call("POST", "/decide", json={"policy": policy, "facts": facts, "run_id": run, "document_id": document,
                                                    "project_id": self.project_id(project) if project else None, "dry_run": not execute})

    def process(self, project: str, *, document: str | None = None, path: str | Path | None = None, source: dict[str, Any] | None = None,
                options: dict[str, Any] | None = None, wait: bool = True, poll_interval: float = 1.0,
                on_update: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
        """Parse, classify, extract and decide with the project's defaults. Give a document id, a local file (uploaded first) or a source.
        Large documents are queued by the server; with `wait` the run is followed until it ends."""
        given = [x for x in (document, path, source) if x]
        if len(given) != 1:
            raise LakehouseError("give exactly one of document, path or source")
        if path is not None:
            document = self.upload(project, path)["id"]
        opts = dict(options or {})
        if not wait:
            opts["wait"] = False
        run = self._call("POST", "/process", json={"project_id": self.project_id(project), **self._subject(document, source), "options": opts or None})
        if wait and run["status"] in RUN_ACTIVE:
            run = self.wait_run(run["id"], poll_interval=poll_interval, on_update=on_update)
        return run

    # ------------------------------------------------------------------ runs

    def runs(self, project: str, *, document: str | None = None, kind: str | None = None, status: str | None = None, batch: str | None = None) -> list[dict[str, Any]]:
        return self._all("/runs", {"project_id": self.project_id(project), "document_id": document, "kind": kind, "status": status, "batch_id": batch})

    def run(self, run_id: str) -> dict[str, Any]:
        return self._call("GET", f"/runs/{_seg(run_id)}")

    def cancel_run(self, run_id: str) -> dict[str, Any]:
        return self._call("POST", f"/runs/{_seg(run_id)}/cancel")

    def wait_run(self, run_id: str, *, poll_interval: float = 1.0, on_update: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
        while True:
            run = self.run(run_id)
            if on_update:
                on_update(run)
            if run["status"] not in RUN_ACTIVE:
                return run
            time.sleep(poll_interval)

    # ------------------------------------------------------------------ schemas, taxonomies, policies

    @staticmethod
    def _plural(kind: str) -> str:
        if kind not in KINDS:
            raise LakehouseError(f"kind is one of {', '.join(KINDS)}")
        return KINDS[kind]

    def configs(self, kind: str, *, project: str | None = None, q: str | None = None) -> list[dict[str, Any]]:
        """Configurations of one kind. With a project: its own and the workspace level ones."""
        return self._all(f"/{self._plural(kind)}", {"project_id": self.project_id(project) if project else None, "q": q})

    def config(self, kind: str, config_id: str) -> dict[str, Any]:
        return self._call("GET", f"/{self._plural(kind)}/{_seg(config_id)}")

    def lookup_config(self, kind: str, ref: str, *, project: str | None = None, fallback: bool = False) -> dict[str, Any] | None:
        """A configuration by id or by name; None when there is none. With a project, a name is looked up in that project (and, with `fallback`, among the
        workspace level ones). Without one it is looked up among the workspace level ones, then in the one project that has it."""
        if ref.startswith("cfg_"):
            try:
                return self.config(kind, ref)
            except NotFound:
                return None
        pid = self.project_id(project) if project else None
        rows = [c for c in self.configs(kind, q=ref) if c["name"] == ref]
        exact = next((c for c in rows if c.get("project_id") == pid), None)
        if exact is not None:
            return exact
        if project:
            return next((c for c in rows if not c.get("project_id")), None) if fallback else None
        if len(rows) > 1:
            raise LakehouseError(f"several projects have a {kind} named '{ref}': say which one with --project")
        return rows[0] if rows else None

    def find_config(self, kind: str, ref: str, *, project: str | None = None) -> dict[str, Any]:
        """`lookup_config` for something to use or read: a project's own configuration, else a workspace level one. Raises NotFound."""
        found = self.lookup_config(kind, ref, project=project, fallback=True)
        if found is None:
            raise _not_found(kind, ref)
        return found

    def versions(self, kind: str, config_id: str) -> list[dict[str, Any]]:
        return self._call("GET", f"/{self._plural(kind)}/{_seg(config_id)}/versions")["items"]

    def version(self, kind: str, config_id: str, version: str) -> dict[str, Any]:
        return self._call("GET", f"/{self._plural(kind)}/{_seg(config_id)}/versions/{_seg(version)}")

    def create_config(self, kind: str, name: str, body: dict[str, Any], *, project: str | None = None, description: str = "", changelog: str = "Initial version") -> dict[str, Any]:
        return self._call("POST", f"/{self._plural(kind)}", json={"name": name, "description": description, "project_id": self.project_id(project) if project else None,
                                                                  "body": body, "changelog": changelog})

    def add_version(self, kind: str, config_id: str, body: dict[str, Any], *, changelog: str = "", bump: str = "auto", version: str | None = None) -> dict[str, Any]:
        return self._call("POST", f"/{self._plural(kind)}/{_seg(config_id)}/versions", json={"body": body, "changelog": changelog, "bump": bump, "version": version})

    def rollback(self, kind: str, config_id: str, version: str, *, changelog: str = "") -> dict[str, Any]:
        """Creates a new version that carries the body of an earlier one. History is never rewritten."""
        return self._call("POST", f"/{self._plural(kind)}/{_seg(config_id)}/rollback", json={"version": version, "changelog": changelog})

    def diff(self, kind: str, config_id: str, from_version: str, to_version: str) -> dict[str, Any]:
        return self._call("GET", f"/{self._plural(kind)}/{_seg(config_id)}/diff", params={"from": from_version, "to": to_version})

    def validate(self, kind: str, body: dict[str, Any]) -> dict[str, Any]:
        """The body as the server would store it (defaults filled in); raises when it is invalid."""
        return self._call("POST", f"/{self._plural(kind)}/validate", json={"body": body})["body"]

    def delete_config(self, kind: str, config_id: str) -> dict[str, Any]:
        return self._call("DELETE", f"/{self._plural(kind)}/{_seg(config_id)}")

    # Configuration as code: a document is {kind, name, project, description, version, changelog, body}.

    @staticmethod
    def _actions(body: dict[str, Any]) -> list[dict[str, Any]]:
        """The actions of a policy body that carry parameters, rules first, then the default actions."""
        found = [a for rule in body.get("rules") or [] if isinstance(rule, dict) for a in rule.get("then") or []] + list(body.get("default") or [])
        return [a for a in found if isinstance(a, dict) and isinstance(a.get("params"), dict)]

    @staticmethod
    def _queue_slot(action: dict[str, Any]) -> str | None:
        if action.get("type") == "flag_review":
            return "queue"
        return "target" if action.get("type") == "route" and action["params"].get("to") == "queue" else None

    def _policy_ids(self, body: dict[str, Any], project_id: str | None) -> dict[str, Any]:
        """A policy file names review queues and jobs (`queue: manual-review`, `job: nightly-refresh`); the server wants their ids. A value that is already an id,
        or holds a {{placeholder}}, is kept."""
        out = json.loads(json.dumps(body))
        queues: dict[str, str] | None = None
        for action in self._actions(out):
            params, slot = action["params"], self._queue_slot(action)
            ref = params.get(slot) if slot else None
            if isinstance(ref, str) and not ref.startswith("que_") and "{{" not in ref:
                if project_id is None:
                    raise LakehouseError(f"the queue '{ref}' can only be found through a project: say which one with --project or `project:` in the file")
                queues = queues if queues is not None else {q["name"]: q["id"] for q in self.queues(project_id)}
                if ref not in queues:
                    raise NotFound(404, f"no review queue '{ref}' in the project")
                params[slot] = queues[ref]
            if action.get("type") == "trigger_job" and isinstance(params.get("job"), str):
                params["job_id"] = self._c.find_job(params.pop("job"))["id"]
        return out

    def _policy_names(self, body: dict[str, Any], project_id: str | None) -> dict[str, Any]:
        """The inverse of `_policy_ids`, for a file: ids become names wherever the name can be found."""
        out = json.loads(json.dumps(body))
        queues = {q["id"]: q["name"] for q in self.queues(project_id)} if project_id else {}
        for action in self._actions(out):
            params, slot = action["params"], self._queue_slot(action)
            if slot and params.get(slot) in queues:
                params[slot] = queues[params[slot]]
            if action.get("type") == "trigger_job" and isinstance(params.get("job_id"), int):
                try:
                    params["job"] = self._c.job_get(params["job_id"])["name"]
                    del params["job_id"]
                except NotFound:
                    pass
        return out

    def pull_config(self, kind: str, ref: str, *, project: str | None = None, version: str | None = None) -> dict[str, Any]:
        """A configuration (the latest version, or `version`) as a document that `push_config` accepts. In a policy, queues and jobs are named, not numbered."""
        cfg = self.find_config(kind, ref, project=project)
        v = self.version(kind, cfg["id"], version or cfg["latest"]["version"])
        owner = self._call("GET", f"/projects/{_seg(cfg['project_id'])}")["name"] if cfg.get("project_id") else None
        body = self._policy_names(v["body"], cfg.get("project_id")) if kind == "policy" else v["body"]
        return {"kind": kind, "name": cfg["name"], "project": owner, "description": cfg.get("description", ""), "version": v["version"], "changelog": v.get("changelog", ""),
                "body": self._lean(kind, body, cfg.get("project_id"))}

    def _lean(self, kind: str, body: dict[str, Any], project_id: str | None) -> dict[str, Any]:
        """The body without the keys that hold nothing (null, empty text, list or object), so a file shows what was chosen and not every default. Only when the server
        stores exactly the same thing from the shorter body (an empty value is not always the default); otherwise the body as stored."""
        def prune(x: Any) -> Any:
            if isinstance(x, dict):
                return {k: p for k, v in x.items() if (p := prune(v)) not in (None, "", [], {})}
            return [prune(i) for i in x] if isinstance(x, list) else x

        def stored(b: dict[str, Any]) -> str:
            return canonical(self.validate(kind, self._policy_ids(b, project_id) if kind == "policy" else b))

        lean = prune(body)
        try:
            return lean if stored(lean) == stored(body) else body
        except LakehouseError:  # an invalid or unresolvable body is reported when it is pushed, not when it is pulled
            return body

    def push_config(self, document: dict[str, Any], *, project: str | None = None, bump: str = "auto", version: str | None = None, changelog: str | None = None,
                    dry_run: bool = False) -> dict[str, Any]:
        """Creates the configuration, or adds a version when the body changed. Pushing an unchanged body does nothing, so it is safe to run on every commit.
        Returns {action: created|updated|unchanged, kind, name, id, version}; with `dry_run` nothing is written (and `version` is None for a new version)."""
        kind, body = document.get("kind"), document.get("body")
        if kind not in KINDS or not isinstance(body, dict):
            raise LakehouseError("a configuration file needs `kind` (schema, taxonomy or policy) and a `body`")
        name = document.get("name") or body.get("name")
        if not isinstance(name, str) or not name:
            raise LakehouseError("a configuration file needs a `name`")
        scope = project or document.get("project") or None
        description = str(document.get("description") or "")
        note = changelog if changelog is not None else str(document.get("changelog") or "")
        normalized = self.validate(kind, self._policy_ids(body, self.project_id(scope) if scope else None) if kind == "policy" else body)
        existing = self.lookup_config(kind, name, project=scope) if scope else self._shared_config(kind, name)
        out = {"kind": kind, "name": name, "project": scope}
        if existing is None:
            if dry_run:
                return {**out, "action": "created", "id": None, "version": "1.0.0"}
            rec = self.create_config(kind, name, normalized, project=scope, description=description, changelog=note or "Initial version")
            return {**out, "action": "created", "id": rec["id"], "version": rec["latest"]["version"]}
        latest = self.version(kind, existing["id"], existing["latest"]["version"])
        changed = canonical(latest["body"]) != canonical(normalized)
        redescribed = bool(description) and description != existing.get("description", "")
        if not changed:
            if redescribed and not dry_run:
                self._call("PUT", f"/{self._plural(kind)}/{_seg(existing['id'])}", json={"description": description})
            return {**out, "action": "updated" if redescribed else "unchanged", "id": existing["id"], "version": latest["version"]}
        if dry_run:
            return {**out, "action": "updated", "id": existing["id"], "version": None}
        if redescribed:
            self._call("PUT", f"/{self._plural(kind)}/{_seg(existing['id'])}", json={"description": description})
        added = self.add_version(kind, existing["id"], normalized, changelog=note, bump=bump, version=version)
        return {**out, "action": "updated", "id": existing["id"], "version": added["version"]}

    def _shared_config(self, kind: str, name: str) -> dict[str, Any] | None:
        """A workspace level configuration (one that belongs to no project) by name."""
        return next((c for c in self.configs(kind, q=name) if c["name"] == name and not c.get("project_id")), None)

    # ------------------------------------------------------------------ review

    def queues(self, project: str) -> list[dict[str, Any]]:
        return self._call("GET", "/queues", params={"project_id": self.project_id(project)})["items"]

    def create_queue(self, project: str, name: str, *, description: str = "", sla_hours: int | None = None, default_priority: str = "normal",
                     assignees: list[str] | None = None) -> dict[str, Any]:
        return self._call("POST", "/queues", json={"project_id": self.project_id(project), "name": name, "description": description, "sla_hours": sla_hours,
                                                   "default_priority": default_priority, "assignees": assignees or []})

    def review_items(self, project: str, *, queue: str | None = None, status: str | None = None, open_only: bool = False, mine: bool = False,
                     overdue: bool | None = None, limit: int = 50) -> list[dict[str, Any]]:
        """Review items in the order a reviewer should take them: priority, then due date, then age."""
        qid = self._queue_id(project, queue) if queue else None
        return self._call("GET", "/review/items", params={"project_id": self.project_id(project), "queue_id": qid, "status": status, "open_only": open_only, "mine": mine,
                                                          "overdue": overdue, "limit": limit})["items"]

    def _queue_id(self, project: str, ref: str) -> str:
        for q in self.queues(project):
            if ref in (q["id"], q["name"]):
                return q["id"]
        raise _not_found("queue", ref)

    def review_item(self, item_id: str) -> dict[str, Any]:
        """{item, actions, document, run}."""
        return self._call("GET", f"/review/items/{_seg(item_id)}")

    def review_next(self, project: str, *, queue: str | None = None, mine: bool = False, claim: bool = False) -> dict[str, Any] | None:
        """The item to review next, or None when nothing is waiting. With `claim` it is assigned to you first."""
        items = self.review_items(project, queue=queue, open_only=True, mine=mine, limit=1)
        if not items:
            return None
        if claim:
            self._call("POST", f"/review/items/{_seg(items[0]['id'])}/claim", json={"expected_version": items[0]["version"]})
        return self.review_item(items[0]["id"])

    def review_action(self, item_id: str, action: str, *, expected_version: int | None = None, **fields: Any) -> dict[str, Any]:
        """`action` is accept, correct_value, correct_label, reject, escalate, assign, comment or reopen; `fields` are the action's own (field, value, corrections, labels,
        assignee, queue_id, comment). The item's current version is used unless `expected_version` is given; a stale one raises a 409 `version_conflict`."""
        version = expected_version if expected_version is not None else self.review_item(item_id)["item"]["version"]
        return self._call("POST", f"/review/items/{_seg(item_id)}/actions", json={"action": action, "expected_version": version, **{k: v for k, v in fields.items() if v is not None}})

    # ------------------------------------------------------------------ evaluation

    def eval_sets(self, project: str) -> list[dict[str, Any]]:
        return self._call("GET", "/eval/sets", params={"project_id": self.project_id(project)})["items"]

    def find_eval_set(self, project: str, ref: str) -> dict[str, Any]:
        for s in self.eval_sets(project):
            if ref in (s["id"], s["name"]):
                return s
        raise _not_found("evaluation set", ref)

    def eval_run_start(self, set_id: str, **options: Any) -> dict[str, Any]:
        """Starts an evaluation run (options: name, schema_ref, taxonomy_ref, extract, classify, parse, log_to_mlflow, sample)."""
        return self._call("POST", f"/eval/sets/{_seg(set_id)}/runs", json={k: v for k, v in options.items() if v is not None})

    def eval_run(self, run_id: str) -> dict[str, Any]:
        return self._call("GET", f"/eval/runs/{_seg(run_id)}")

    def eval_wait(self, run_id: str, *, poll_interval: float = 2.0, on_update: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
        while True:
            run = self.eval_run(run_id)
            if on_update:
                on_update(run)
            if run["status"] not in EVAL_ACTIVE:
                return run
            time.sleep(poll_interval)

    def eval_gate(self, run_id: str, **overrides: float | int | None) -> dict[str, Any]:
        """{passed, checks: [{name, value, threshold, passed}]} of a finished run against the set's thresholds; `overrides` (see GATE_METRICS) replace them for this check."""
        unknown = set(overrides) - set(GATE_METRICS)
        if unknown:
            raise LakehouseError(f"unknown gate setting: {', '.join(sorted(unknown))}")
        return self._call("GET", f"/eval/runs/{_seg(run_id)}/gate", params=overrides)

    def eval_compare(self, a: str, b: str) -> dict[str, Any]:
        return self._call("GET", "/eval/compare", params={"a": a, "b": b})

    # ------------------------------------------------------------------ batches

    def batch_start(self, project: str, source: dict[str, Any], *, name: str = "", options: dict[str, Any] | None = None, **settings: Any) -> dict[str, Any]:
        """`source` is {"kind": "volume", "path": "cat.schema.vol/folder", "pattern": "*.pdf"}, or kind table, paths or documents. `settings`: concurrency, rate_per_minute,
        max_attempts, max_items, stop_on_error_rate, auto_resume."""
        return self._call("POST", "/batches", json={"project_id": self.project_id(project), "name": name, "source": source, **({"options": options} if options else {}),
                                                    **{k: v for k, v in settings.items() if v is not None}})

    def batches(self, project: str, *, status: str | None = None) -> list[dict[str, Any]]:
        return self._all("/batches", {"project_id": self.project_id(project), "status": status})

    def batch(self, batch_id: str) -> dict[str, Any]:
        return self._call("GET", f"/batches/{_seg(batch_id)}")

    def batch_items(self, batch_id: str, *, status: str | None = None) -> list[dict[str, Any]]:
        return self._all(f"/batches/{_seg(batch_id)}/items", {"status": status})

    def batch_action(self, batch_id: str, action: str) -> dict[str, Any]:
        """`action` is cancel, pause, resume or retry (retries the failed items)."""
        if action not in ("cancel", "pause", "resume", "retry"):
            raise LakehouseError("action is cancel, pause, resume or retry")
        return self._call("POST", f"/batches/{_seg(batch_id)}/{action}")

    def batch_wait(self, batch_id: str, *, poll_interval: float = 2.0, on_update: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
        while True:
            batch = self.batch(batch_id)
            if on_update:
                on_update(batch)
            if batch["status"] not in BATCH_ACTIVE:
                return batch
            time.sleep(poll_interval)

    # ------------------------------------------------------------------ results

    def results(self, project: str, *, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        """{columns, rows, ...} of the project's results table, read as you."""
        return self._call("GET", f"/projects/{_seg(self.project_id(project))}/results", params={"limit": limit, "offset": offset})

    def results_csv(self, project: str, *, limit: int = 100000) -> str:
        """The results table as CSV text."""
        return self._c.request("GET", f"{BASE}/projects/{_seg(self.project_id(project))}/results", params={"format": "csv", "limit": limit}).text

    def export_results(self, project: str, dest: str | Path, *, limit: int = 100000) -> Path:
        """Saves the results table as CSV. The file is written under a temporary name and renamed when complete."""
        target = Path(dest)
        tmp = target.with_name(target.name + ".part")
        tmp.write_text(self.results_csv(project, limit=limit), encoding="utf-8", newline="")
        tmp.replace(target)
        return target

