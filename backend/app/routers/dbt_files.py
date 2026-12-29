# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The dbt editor: list, read, create, change, check and delete the files of the environment's dbt project, and build the YAML of a source.

Reading follows the dbt explorer (the code of every model is already shown there). Anything that writes, and the check that compiles a model, needs `code.execute`, the
permission of starting dbt: a model or a macro is code that dbt runs on the server. Writes are refused in a read-only environment, as `dbt run` is. Paths, types, size
and concurrent edits are the business of `app/dbtfiles.py`; the YAML of a source is `app/dbtsources.py`; the check is `app/dbtvalidate.py`.
"""
from contextlib import contextmanager
from typing import Any, Iterator

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app import dbtfiles, dbtsources, dbtvalidate
from app.dbtfiles import FileProblem
from app.env import runtime as env_runtime
from app.pagination_routes import bounded, paged
from app.routers import dbt as dbt_router
from app.routers.settings import audit, current_principal, require

router = APIRouter(prefix="/api/dbt", tags=["dbt"])
_read = require("catalog.read")  # the dbt read scope (dbt.read) rests on catalog.read: a person with no permission cannot list or read the project files
_edit = require("code.execute")  # writing a model or a macro is writing code that dbt runs on the server


class NewFile(BaseModel):
    path: str = Field(max_length=dbtfiles.MAX_PATH, description="Project relative path, for example models/staging/stg_orders.sql")
    content: str = Field(max_length=dbtfiles.MAX_BYTES)


class ChangedFile(NewFile):
    etag: str = Field(min_length=8, max_length=64, description="The etag of the content this edit started from")


@contextmanager
def _refusals() -> Iterator[None]:
    try:
        yield
    except FileProblem as e:
        raise HTTPException(status_code=e.status, detail=e.message) from e


def _writable(what: str) -> None:
    reason = env_runtime.write_block_reason(what)
    if reason:
        raise HTTPException(status_code=403, detail=reason)


def _manifest() -> dict[str, Any] | None:
    """The parsed manifest, or None when the project does not parse right now (a half-written model is a normal state of editing)."""
    try:
        return dbt_router.manifest()
    except HTTPException:
        return None


def _defined_in(m: dict[str, Any], rel: str, patches: bool = True) -> list[str]:
    """unique_ids of what the file defines: its model, test, seed, snapshot or macros, the sources it declares, and with `patches` the models it only documents."""
    project = m["metadata"]["project_name"]
    out = []
    for section in ("nodes", "sources", "macros"):
        for uid, n in m[section].items():
            if n.get("package_name") == project and (n.get("original_file_path") == rel or (patches and n.get("patch_path") == f"{project}://{rel}")):
                out.append(uid)
    return out


def _ref(uid: str, m: dict[str, Any]) -> dict[str, Any]:
    n = m["nodes"].get(uid) or m["sources"].get(uid) or m["macros"].get(uid) or m.get("exposures", {}).get(uid) or {}
    name = n.get("name") or uid.rsplit(".", 1)[-1]
    kind = uid.split(".", 1)[0]
    return {"unique_id": uid, "name": f"{n.get('source_name')}.{name}" if kind == "source" else name, "resource_type": kind, "path": n.get("original_file_path")}


def _dependants(m: dict[str, Any], removed: set[str]) -> list[str]:
    """Everything that reads one of `removed` (directly or through other resources) and is not itself going away; for a macro, what calls it."""
    seen: set[str] = set()
    todo = list(removed)
    callers = {uid for uid in removed if uid.startswith("macro.")}
    if callers:
        for section in ("nodes", "macros"):
            for uid, n in m[section].items():
                if callers & set((n.get("depends_on") or {}).get("macros") or []) and uid not in removed:
                    seen.add(uid)
                    todo.append(uid)
    while todo:
        for child in m["child_map"].get(todo.pop(), []):
            if child not in seen and child not in removed:
                seen.add(child)
                todo.append(child)
    return sorted(seen)


def _result(written: dict[str, Any]) -> dict[str, Any]:
    """What a write answers: the file, and what the re-parsed project makes of it, so the page shows the new resource without a reload."""
    error = dbtfiles.refresh()
    m = None if error else _manifest()
    resources = [] if m is None else [_ref(uid, m) for uid in _defined_in(m, written["path"])]
    return {**written, "parse_error": error, "resources": resources}


def _free_name(rel: str) -> None:
    """A new model or seed may not take the name of another model, seed or snapshot of the project (a file, or anything the manifest knows)."""
    top, _, tail = rel.partition("/")
    stem, _, ext = tail.rsplit("/", 1)[-1].rpartition(".")
    if not ((top == "models" and ext.lower() == "sql") or (top == "seeds" and ext.lower() == "csv")):
        return
    m = _manifest()
    if m is None:
        return
    project = m["metadata"]["project_name"]
    for uid, n in m["nodes"].items():
        if n["resource_type"] in ("model", "seed", "snapshot") and n["name"].lower() == stem.lower() and n["package_name"] == project and n["original_file_path"].lower() != rel.lower():
            raise HTTPException(status_code=409, detail=f"dbt already has a {n['resource_type']} named '{n['name']}' ({n['original_file_path']}). Names must be unique in the project: choose another one.")


@router.get("/files", **paged("files", ident=("path",)), dependencies=[Depends(_read)])
def list_files():
    reason = env_runtime.write_block_reason("editing dbt files")
    return {"files": dbtfiles.list_files(), "read_only": reason, "max_bytes": dbtfiles.MAX_BYTES}


@router.get("/files/content", **bounded("one file of at most 1 MiB"), dependencies=[Depends(_read)])
def read_file(path: str = Query(max_length=dbtfiles.MAX_PATH)):
    with _refusals():
        return dbtfiles.read(path)


@router.get("/files/impact", **bounded("the resources one file defines and everything that depends on them, sized by the project"), dependencies=[Depends(_read)])
def impact(path: str = Query(max_length=dbtfiles.MAX_PATH)):
    """What deleting the file removes and what would stop working: the dependants named from the manifest."""
    with _refusals():
        rel = dbtfiles.normalize(path)
    m = _manifest()
    if m is None:
        return {"path": rel, "removes": [], "dependants": [], "known": False}
    removed = set(_defined_in(m, rel, patches=False))
    return {"path": rel, "removes": [_ref(u, m) for u in sorted(removed)], "dependants": [_ref(u, m) for u in _dependants(m, removed)], "known": True}


@router.post("/files", dependencies=[Depends(_edit)])
def create_file(body: NewFile, p: dict[str, Any] = Depends(current_principal)):
    _writable("editing dbt files")
    with _refusals():
        _free_name(dbtfiles.normalize(body.path))
        written = dbtfiles.create(body.path, body.content)
    audit(p, "dbt.file.create", "dbt_file", written["path"], written["path"], {"bytes": written["size"]})
    return _result(written)


@router.put("/files", dependencies=[Depends(_edit)])
def update_file(body: ChangedFile, p: dict[str, Any] = Depends(current_principal)):
    _writable("editing dbt files")
    with _refusals():
        written = dbtfiles.update(body.path, body.content, body.etag)
    if written["changed"]:
        audit(p, "dbt.file.update", "dbt_file", written["path"], written["path"], {"bytes": written["size"]})
    return _result(written) if written["changed"] else {**written, "parse_error": None, "resources": []}


@router.delete("/files", dependencies=[Depends(_edit)])
def delete_file(path: str = Query(max_length=dbtfiles.MAX_PATH), etag: str = Query(min_length=8, max_length=64),
                confirm_dependants: bool = False, p: dict[str, Any] = Depends(current_principal)):
    """Delete a file. When other resources depend on what it defines the call is refused (409) until `confirm_dependants=true`, which the page sends after showing them."""
    _writable("deleting dbt files")
    with _refusals():
        rel = dbtfiles.normalize(path)
        m = _manifest()
        affected = _dependants(m, set(_defined_in(m, rel, patches=False))) if m is not None else []
        if affected and not confirm_dependants:
            names = ", ".join(_ref(u, m)["name"] for u in affected[:8]) + (f" and {len(affected) - 8} more" if len(affected) > 8 else "")
            raise FileProblem(409, f"{rel} is used by {names}. Delete it anyway only after checking them.")
        dbtfiles.delete(rel, etag)
    audit(p, "dbt.file.delete", "dbt_file", rel, rel, {"dependants": len(affected)})
    error = dbtfiles.refresh()
    return {"path": rel, "deleted": True, "dependants": len(affected), "parse_error": error}


class CheckFile(BaseModel):
    path: str = Field(max_length=dbtfiles.MAX_PATH)
    content: str = Field(max_length=dbtfiles.MAX_BYTES)


@router.post("/files/validate", dependencies=[Depends(_edit)])
def validate_file(body: CheckFile):
    """Check `content` as the new text of `path` without saving it: YAML syntax, `dbt parse`, then compile and an EXPLAIN on the warehouse for a model or test."""
    with _refusals():
        return dbtvalidate.check(body.path, body.content)


@router.post("/sources/render", dependencies=[Depends(_edit)])
def render_source(spec: dbtsources.SourceSpec):
    """The YAML file that declares this source, built from the form and merged into the file that already declares it (or the file asked for). Nothing is written: the page
    shows the text and saves it with `POST /api/dbt/files` (new file) or `PUT /api/dbt/files` with the `etag` returned here."""
    with _refusals():
        m = _manifest()
        existing_path = None
        if m is not None:
            project = m["metadata"]["project_name"]
            existing_path = next((s["original_file_path"] for s in m["sources"].values() if s["source_name"] == spec.name and s["package_name"] == project), None)
        path = dbtfiles.normalize(spec.file or existing_path or f"models/sources/{spec.name}.yml")
        if not path.endswith((".yml", ".yaml")) or not path.startswith("models/"):
            raise FileProblem(422, "A source is declared in a YAML file under models/.")
        try:
            current = dbtfiles.read(path)
        except FileProblem as e:
            if e.status != 404:
                raise
            current = None
        content, added = dbtsources.render(spec, current["content"] if current else None, path)
    return {"path": path, "content": content, "etag": current["etag"] if current else None, "exists": current is not None, "added_tables": added}

