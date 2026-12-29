# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Git folders API: credentials, repositories, branches, status, staging, commits, push and pull, history, files, diffs,
conflicts, notebooks stored in repos, push webhooks and push triggers for jobs."""
from contextlib import contextmanager
from typing import Any, Iterator

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app import pagination as pg
from app.auth import config as auth_config
from app.auth import rbac
from app.git import credentials, ops, service
from app.git.vault import VaultError
from app.pagination_routes import bounded, paged
from app.routers.ml_permissions import require_level
from app.routers.settings import audit, current_principal
from app.stores import git as store
from app.stores import jobs as jobs_store


def _writer(request: Request, p: dict[str, Any] = Depends(current_principal)) -> dict[str, Any]:
    """Everything under /api/git that is not a read needs `catalog.write` (Git folders are workspace folders, and the `git.write` token scope already needs it), on top of
    the folder's access list that each route asks. A Git route makes the server run git against a URL or a working tree: cloning, fetching, pushing, saving a credential. A role
    that only runs SQL (Analyst) or only reads (Viewer, Auditor) cannot drive that. The answer names the permission and who grants it; the UI reads the same permission and
    disables the control first. The inbound push webhook is a different route (`/api/webhooks/git`), signed by the repository's secret."""
    if request.method not in rbac.SAFE_METHODS and not rbac.has_permission(p["id"], "catalog.write"):
        audit(p, "permission.denied", details={"permission": "catalog.write", "route": "git"}, outcome="denied")
        raise HTTPException(status_code=403, detail="You cannot change Git folders or their credentials: the catalog.write permission is missing from your role. A workspace administrator can grant it.")
    return p


router = APIRouter(prefix="/api/git", tags=["git"], dependencies=[Depends(_writer)])


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except (ops.GitError, store.GitStoreError) as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    except credentials.CredentialError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except VaultError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e.args[0]) if e.args else "Not found") from e
    except (ValueError, FileExistsError) as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


def _may(p: dict[str, Any], row: dict[str, Any], level: str) -> bool:
    return not row["folder_id"] or rbac.can_object(p["id"], "folder", row["folder_id"], level)


def _repo(rid: str, p: dict[str, Any], level: str = "CAN_VIEW") -> dict[str, Any]:
    """The repository row, once `p` holds `level` on its Git folder. The folder is a workspace folder, so its access list governs the repository like any other folder
    (an open folder gives every level to every signed-in person, as elsewhere in the workspace)."""
    row = ops.get_row(rid)
    if row["folder_id"]:
        require_level(p, "folder", row["folder_id"], level)
    return row


def _audit(p: dict[str, Any], action: str, row: dict[str, Any], **details: Any) -> None:
    audit(p, f"git.{action}", "git_repo", row["id"], row["name"], details or None)


@router.get("/meta", **bounded("fixed catalogue of git providers and auth types (credentials.PROVIDERS, AUTH_TYPES)"))
def meta(_: dict[str, Any] = Depends(current_principal)):
    return credentials.meta()


# ---------------------------------------------------------------- credentials

class CredentialIn(BaseModel):
    name: str
    provider: str = "generic"
    auth_type: str = "token"
    username: str = ""
    host: str = ""
    known_host: str = ""
    secret: str = Field(min_length=1)
    shared: bool = False


class CredentialPatch(BaseModel):
    name: str | None = None
    username: str | None = None
    host: str | None = None
    known_host: str | None = None
    secret: str | None = None
    shared: bool | None = None


def _is_admin(p: dict[str, Any]) -> bool:
    return rbac.has_permission(p["id"], "admin.manage")


def _can_change(p: dict[str, Any], cred: dict[str, Any]) -> None:
    if cred["owner"] != p["username"] and not _is_admin(p):
        raise HTTPException(status_code=403, detail="Only the owner of a credential or an admin can change it")


def _can_use(p: dict[str, Any], cred: dict[str, Any]) -> bool:
    """A credential is used by its owner, by admins, and by everyone once its owner has shared it."""
    return bool(cred["shared"]) or cred["owner"] == p["username"] or _is_admin(p)


def _use_credential(p: dict[str, Any], credential_id: str | None) -> None:
    """Attaching a credential to a repository lets that repository fetch and push with it: refuse unless the caller may use it."""
    if credential_id and not _can_use(p, store.get_credential(credential_id)):
        raise HTTPException(status_code=403, detail="This credential belongs to someone else. Ask its owner to share it, or use one of your own.")


@router.get("/credentials", **paged("items"))
def list_credentials(p: dict[str, Any] = Depends(current_principal)):
    return {"items": [c for c in credentials.list_all() if _can_use(p, c)]}


@router.post("/credentials", status_code=201)
def create_credential(body: CredentialIn, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        c = credentials.create(body.name, body.provider, body.auth_type, body.username, body.host, body.known_host, body.secret, p["username"], body.shared, by=p)
    audit(p, "git.credential.create", "git_credential", c["id"], c["name"], {"provider": c["provider"], "auth_type": c["auth_type"], "host": c["host"]})
    return c


@router.patch("/credentials/{cid}")
def update_credential(cid: str, body: CredentialPatch, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        _can_change(p, store.get_credential(cid))
        c = credentials.update(cid, body.name, body.username, body.host, body.known_host, body.secret, body.shared, by=p)
    audit(p, "git.credential.update", "git_credential", cid, c["name"], {"secret_changed": bool(body.secret), "shared": c["shared"]})
    return c


@router.delete("/credentials/{cid}")
def delete_credential(cid: str, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        cred = store.get_credential(cid)
        _can_change(p, cred)
        store.delete_credential(cid)
    audit(p, "git.credential.delete", "git_credential", cid, cred["name"])
    return {"ok": True}


# ---------------------------------------------------------------- repositories

class RepoIn(BaseModel):
    name: str | None = None
    url: str
    credential_id: str | None = None
    branch: str | None = None


class RepoPatch(BaseModel):
    name: str | None = None
    credential_id: str | None = None


@router.get("/repos", **paged("items"))
def list_repos(p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        return {"items": [service.describe(r) for r in store.list_repos() if _may(p, r, "CAN_VIEW")]}


@router.post("/repos", status_code=201)
def add_repo(body: RepoIn, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        if credentials.is_local(credentials.check_url(body.url)) and not _is_admin(p):
            raise HTTPException(status_code=403, detail="Only an admin can clone from a path or file:// URL on the server")
        _use_credential(p, body.credential_id)
        r = service.add_repo(body.name, body.url, body.credential_id, body.branch, p["username"])
    audit(p, "git.repo.clone", "git_repo", r["id"], r["name"], {"url": r["url"], "credential": r["credential_name"]})
    return r


@router.get("/repos/{rid}")
def get_repo(rid: str, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        return service.describe(_repo(rid, p))


@router.patch("/repos/{rid}")
def update_repo(rid: str, body: RepoPatch, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        _repo(rid, p, "CAN_MANAGE")
        if "credential_id" in body.model_fields_set:
            _use_credential(p, body.credential_id)
        r = service.update_repo(rid, body.name, body.credential_id, "credential_id" in body.model_fields_set)
    audit(p, "git.repo.update", "git_repo", rid, r["name"])
    return r


@router.delete("/repos/{rid}")
def delete_repo(rid: str, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        row = _repo(rid, p, "CAN_MANAGE")
        service.remove_repo(rid)
    audit(p, "git.repo.delete", "git_repo", rid, row["name"])
    return {"ok": True}


@router.get("/repos/{rid}/status", **paged("files", ident=("path",)))
def status(rid: str, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        _repo(rid, p)
        out = ops.status(rid)
        out["files"].sort(key=lambda f: (f["path"].lower(), f["path"]))  # a unique order: two paths that differ only in case must not swap between two requests
        return out


@router.get("/repos/{rid}/branches", **paged("remote"))
def branches(rid: str, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        _repo(rid, p)
        return ops.branches(rid)


class BranchIn(BaseModel):
    branch: str


class NewBranchIn(BaseModel):
    name: str
    start: str | None = None


@router.post("/repos/{rid}/checkout")
def checkout(rid: str, body: BranchIn, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        row = _repo(rid, p, "CAN_EDIT")
        ops.checkout(rid, body.branch)
        service.sync_links(rid)
    _audit(p, "checkout", row, branch=body.branch)
    return ops.status(rid)


@router.post("/repos/{rid}/branches", status_code=201)
def create_branch(rid: str, body: NewBranchIn, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        row = _repo(rid, p, "CAN_EDIT")
        ops.create_branch(rid, body.name, body.start)
    _audit(p, "branch.create", row, branch=body.name, start=body.start)
    return ops.status(rid)


@router.delete("/repos/{rid}/branches/{name:path}")
def delete_branch(rid: str, name: str, force: bool = False, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        row = _repo(rid, p, "CAN_EDIT")
        ops.delete_branch(rid, name, force)
    _audit(p, "branch.delete", row, branch=name, force=force)
    return {"ok": True}


@router.post("/repos/{rid}/fetch")
def fetch(rid: str, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        row = _repo(rid, p, "CAN_EDIT")
        ops.fetch(row)
    _audit(p, "fetch", row)
    return ops.status(rid)


@router.post("/repos/{rid}/pull")
def pull(rid: str, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        row = _repo(rid, p, "CAN_EDIT")
        out = ops.pull(row, service.identity_for(p))
        service.sync_links(rid)
    _audit(p, "pull", row, merged=out["merged"])
    return {**out, "status": ops.status(rid)}


@router.post("/repos/{rid}/push")
def push(rid: str, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        row = _repo(rid, p, "CAN_EDIT")
        message = ops.push(row)
        st = ops.status(rid)
    _audit(p, "push", row, branch=st["branch"], head=st["head"])
    return {"message": message, "status": st}


class MergeIn(BaseModel):
    branch: str


@router.post("/repos/{rid}/merge")
def merge(rid: str, body: MergeIn, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        row = _repo(rid, p, "CAN_EDIT")
        out = ops.merge(rid, body.branch, service.identity_for(p))
        service.sync_links(rid)
    _audit(p, "merge", row, branch=body.branch, merged=out["merged"])
    return {**out, "status": ops.status(rid)}


@router.post("/repos/{rid}/merge/abort")
def merge_abort(rid: str, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        row = _repo(rid, p, "CAN_EDIT")
        ops.merge_abort(rid)
        service.sync_links(rid)
    _audit(p, "merge.abort", row)
    return ops.status(rid)


class PathsIn(BaseModel):
    paths: list[str] | None = None


@router.post("/repos/{rid}/stage")
def stage(rid: str, body: PathsIn, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        _repo(rid, p, "CAN_EDIT")
        ops.stage(rid, body.paths)
        return ops.status(rid)


@router.post("/repos/{rid}/unstage")
def unstage(rid: str, body: PathsIn, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        _repo(rid, p, "CAN_EDIT")
        ops.unstage(rid, body.paths)
        return ops.status(rid)


@router.post("/repos/{rid}/discard")
def discard(rid: str, body: PathsIn, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        row = _repo(rid, p, "CAN_EDIT")
        ops.discard(rid, body.paths)
        service.sync_links(rid)
    _audit(p, "discard", row, paths=body.paths or "all")
    return ops.status(rid)


class CommitIn(BaseModel):
    message: str


@router.post("/repos/{rid}/commit")
def commit(rid: str, body: CommitIn, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        row = _repo(rid, p, "CAN_EDIT")
        out = ops.commit(rid, body.message, service.identity_for(p))
    _audit(p, "commit", row, sha=out["sha"], branch=out["branch"])
    return {**out, "status": ops.status(rid)}


# ---------------------------------------------------------------- history, files and diffs

@router.get("/repos/{rid}/log", **paged("items", mode="native", offset_param="skip", default=50, maximum=499))
def log(request: Request, rid: str, ref: str | None = None, limit: int = Query(50, ge=1, le=500), skip: int = Query(0, ge=0), path: str | None = None,
        p: dict[str, Any] = Depends(current_principal)):
    pager = pg.from_request(request, default=50, maximum=499, exclusive=("skip",))
    with _errors():
        _repo(rid, p)
        if pager.active:  # page_size / page_token: the token pins the commit the walk started from and the last commit shown, so new commits never shift a page
            after = (pager.state or {}).get("k")
            if pager.state is not None and not (isinstance(after, list) and len(after) == 2 and all(isinstance(s, str) for s in after)):
                raise pg.PageError("page_token is not valid for this request")
            tip, rows = ops.log_resumed(rid, ref, pager.size, path, (after[0], after[1]) if after else None)
            items, token = pg.keyset_finish(pager, rows, lambda c: [tip, c["sha"]])
            return {"items": items, **({pg.NEXT_TOKEN: token} if token else {})}
        return {"items": ops.log(rid, ref, limit, skip, path)}


@router.get("/repos/{rid}/commits/{sha}", **paged("files", ident=("path",)))
def commit_detail(rid: str, sha: str, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        _repo(rid, p)
        return ops.commit_detail(rid, sha)


@router.get("/repos/{rid}/tree", **paged("items", ident=("path",)))
def tree(rid: str, ref: str | None = None, path: str = "", p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        _repo(rid, p)
        entries = sorted(ops.list_tree(rid, ref, path), key=lambda e: (e["type"] != "dir", e["name"].lower(), e["name"]))  # names equal but for case keep one order
        return {"items": entries, "path": ops.safe_rel(path)}


@router.get("/repos/{rid}/file")
def read_file(rid: str, path: str, ref: str | None = None, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        _repo(rid, p)
        data = ops.read_file(rid, path, ref)
        if not ref and not data["binary"] and not data["too_large"]:
            data["notebook"] = service.looks_like_notebook(data["path"], data["content"])
        return data


class FileIn(BaseModel):
    path: str
    content: str = ""


@router.put("/repos/{rid}/file")
def write_file(rid: str, body: FileIn, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        _repo(rid, p, "CAN_EDIT")
        ops.write_file(rid, body.path, body.content)
        service.sync_links(rid)
        return ops.status(rid)


@router.post("/repos/{rid}/file", status_code=201)
def create_file(rid: str, body: FileIn, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        _repo(rid, p, "CAN_EDIT")
        ops.write_file(rid, body.path, body.content, create=True)
        return ops.status(rid)


@router.delete("/repos/{rid}/file")
def delete_file(rid: str, path: str, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        _repo(rid, p, "CAN_EDIT")
        ops.delete_file(rid, path)
        service.sync_links(rid)
        return ops.status(rid)


class MoveIn(BaseModel):
    source: str
    dest: str


@router.post("/repos/{rid}/file/move")
def move_file(rid: str, body: MoveIn, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        _repo(rid, p, "CAN_EDIT")
        ops.move_file(rid, body.source, body.dest)
        service.sync_links(rid)
        return ops.status(rid)


@router.get("/repos/{rid}/diff")
def diff(rid: str, path: str, mode: str = "worktree", sha: str | None = None, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        _repo(rid, p)
        return ops.diff_sides(rid, mode, path, sha)


@router.get("/repos/{rid}/conflict")
def conflict(rid: str, path: str, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        _repo(rid, p)
        return ops.conflict_sides(rid, path)


class ResolveIn(BaseModel):
    path: str
    content: str | None = None
    remove: bool = False


@router.post("/repos/{rid}/conflict/resolve")
def resolve(rid: str, body: ResolveIn, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        row = _repo(rid, p, "CAN_EDIT")
        ops.resolve(rid, body.path, body.content, body.remove)
        service.sync_links(rid)
    _audit(p, "conflict.resolve", row, path=body.path)
    return ops.status(rid)


# ---------------------------------------------------------------- notebooks in repos

class NotebookIn(BaseModel):
    path: str


@router.post("/repos/{rid}/notebook")
def open_notebook(rid: str, body: NotebookIn, p: dict[str, Any] = Depends(current_principal)):
    """The workspace notebook linked to a notebook file of the repo (created on first use); open /workspace/notebook/<node_id>."""
    with _errors():
        _repo(rid, p, "CAN_EDIT")
        return service.open_notebook(rid, body.path, p["username"])


@router.get("/links/node/{node_id}")
def link_of_node(node_id: str, p: dict[str, Any] = Depends(current_principal)):
    """Git details of a workspace notebook that mirrors a repo file; `null` for ordinary notebooks and for a repository the caller may not view."""
    with _errors():
        link = service.link_info(node_id)
        return {"link": link if link is not None and _may(p, store.get_repo(link["repo_id"]), "CAN_VIEW") else None}


# ---------------------------------------------------------------- push webhooks and triggers

class TriggerIn(BaseModel):
    branches: list[str] = []
    enabled: bool = True


def _api_base(request: Request) -> str:
    return auth_config.api_public_url(str(request.base_url))


def _trigger_out(t: dict[str, Any]) -> dict[str, Any]:
    job = jobs_store.get_job(t["job_id"])
    return {**t, "job_name": job["name"] if job else None}


@router.get("/repos/{rid}/webhook")
def webhook_info(rid: str, request: Request, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        row = _repo(rid, p)
        base = _api_base(request)
        d = service.describe(row, with_status=False)
        return {"secret_hint": d["webhook_secret_hint"],
                "urls": {k: f"{base}/api/webhooks/git/{k}/{rid}" for k in ("github", "gitlab", "generic")},
                "headers": {"github": "Content-type: application/json, Secret = the webhook secret (GitHub signs with X-Hub-Signature-256)",
                            "gitlab": "Secret token = the webhook secret (sent as X-Gitlab-Token)",
                            "generic": "Send X-Hub-Signature-256: sha256=<HMAC-SHA256 of the body with the secret>"}}


@router.post("/repos/{rid}/webhook/rotate")
def rotate_secret(rid: str, p: dict[str, Any] = Depends(current_principal)):
    """Generate a new webhook secret. It is returned once; afterwards only a masked hint is shown."""
    with _errors():
        row = _repo(rid, p, "CAN_MANAGE")
        secret = service.rotate_webhook_secret(rid)
    _audit(p, "webhook.rotate_secret", row)
    return {"secret": secret}


@router.get("/repos/{rid}/deliveries", **paged("items", mode="native", default=50, maximum=199))
def deliveries(request: Request, rid: str, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0), p: dict[str, Any] = Depends(current_principal)):
    pager = pg.from_request(request, default=50, maximum=199, exclusive=("offset",))
    with _errors():
        _repo(rid, p)
        if pager.active:  # page_size / page_token: newest first by the unique id, so deliveries recorded while someone pages never shift a page
            rows, token = pg.keyset_finish(pager, store.list_deliveries(rid, pager.size + 1, 0, after=pg.sql_after(["id"], pager)), lambda d: [d["id"]])
            return {"items": rows, **({pg.NEXT_TOKEN: token} if token else {})}
        return {"items": store.list_deliveries(rid, limit, offset)}


@router.get("/triggers", **paged("items"))
def list_triggers(repo_id: str | None = None, job_id: int | None = None, p: dict[str, Any] = Depends(current_principal)):
    return {"items": [{**_trigger_out(t), "repo_name": _repo_name(t["repo_id"])} for t in store.list_triggers(repo_id, job_id) if _may_see_trigger(p, t)]}


def _may_see_trigger(p: dict[str, Any], t: dict[str, Any]) -> bool:
    """A trigger is listed to people who may view its job and, while it exists, its repository."""
    try:
        if not _may(p, store.get_repo(t["repo_id"]), "CAN_VIEW"):
            return False
    except store.NotFound:
        pass
    return rbac.can_object(p["id"], "job", str(t["job_id"]), "CAN_VIEW")


def _repo_name(rid: str) -> str | None:
    try:
        return store.get_repo(rid)["name"]
    except store.NotFound:
        return None


@router.put("/repos/{rid}/triggers/{job_id}")
def put_trigger(rid: str, job_id: int, body: TriggerIn, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        row = _repo(rid, p, "CAN_EDIT")
        job = jobs_store.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        require_level(p, "job", str(job_id), "CAN_MANAGE")  # a trigger runs the job as its owner, like a schedule, so it is the job's managers who set one
        branches = [b.strip() for b in body.branches if b.strip()]
        if any(len(b) > 200 or b.startswith("-") for b in branches):
            raise HTTPException(status_code=422, detail="Invalid branch pattern")
        t = store.upsert_trigger(rid, job_id, branches, body.enabled)
    _audit(p, "trigger.set", row, job_id=job_id, branches=branches, enabled=body.enabled)
    return _trigger_out(t)


@router.delete("/repos/{rid}/triggers/{job_id}")
def delete_trigger(rid: str, job_id: int, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        row = _repo(rid, p, "CAN_EDIT")
        if jobs_store.get_job(job_id) is not None:
            require_level(p, "job", str(job_id), "CAN_MANAGE")  # removing a trigger changes when the job runs as its owner, like adding one
        store.delete_trigger(rid, job_id)
    _audit(p, "trigger.delete", row, job_id=job_id)
    return {"ok": True}
