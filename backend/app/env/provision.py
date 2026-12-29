# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Creating and deleting environments (workspaces). Shared by `/api/environments` (Settings > Environments) and `/api/account/workspaces`
(account console) so both paths provision, record the owner and audit the same way. Callers check who may do it first."""
import asyncio
import logging
import os
import shutil
import signal
import time
from pathlib import Path
from typing import Any, Callable

from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.account import metastores as metastore_service
from app.aiprotect import keyring as aiprotect_keyring
from app.auth import rbac_admin
from app.env import clone
from app.env.manager import Manager
from app.paths import DEFAULT_DATA_ROOT
from app.stores import account as account_store
from app.stores import environments as control

_create_lock = asyncio.Lock()
POSTGRES_STOP_SECONDS = 30  # how long deleting an environment waits for its PostgreSQL clusters to shut down
POSTGRES_POLL_SECONDS = 0.2
POSTMASTER_PIDFILES = ("postgres/cluster/postmaster.pid", "lakebase/clones/*/cluster/postmaster.pid")  # the primary cluster and every Managed PostgreSQL clone of an environment
log = logging.getLogger("uvicorn.error")


def _stop_postgres_clusters(root: Path) -> None:
    """Fast shutdown (SIGINT to the postmaster) of every managed PostgreSQL cluster under an environment's data root. The clusters run detached from the
    environment's process, so stopping the environment does not stop them; without this a deleted environment would leave a server running on its port."""
    pids: list[int] = []
    for pattern in POSTMASTER_PIDFILES:
        for pidfile in root.glob(pattern):
            try:
                pids.append(int(pidfile.read_text().splitlines()[0]))
            except (OSError, ValueError, IndexError):
                continue
    for pid in pids:
        try:
            os.kill(pid, signal.SIGINT)
        except ProcessLookupError:
            continue
    deadline = time.monotonic() + POSTGRES_STOP_SECONDS
    for pid in pids:
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(POSTGRES_POLL_SECONDS)
        else:
            log.warning("PostgreSQL (pid %s) of a deleted environment did not stop within %s seconds", pid, POSTGRES_STOP_SECONDS)


class CreateBody(BaseModel):
    name: str
    slug: str | None = None
    description: str = ""
    color: str = "gray"
    protected: bool = False
    template: str = Field("empty", pattern="^(empty|clone)$")
    clone_from: str | None = None
    exclude_secrets: bool = False
    run_schedulers: bool = True
    port_offset: int | None = None


def slugify(name: str) -> str:
    out = "".join(c if c.isalnum() else "-" for c in name.lower()).strip("-")
    while "--" in out:
        out = out.replace("--", "-")
    return out


def typed_confirmation(env: dict[str, Any], given: str | None, what: str) -> None:
    if (given or "").strip().lower() not in (env["name"].lower(), env["slug"]):
        raise HTTPException(status_code=428, detail=f"{what} {env['name']} needs confirmation: type the environment name to continue.")


async def create(manager: Manager, body: CreateBody, actor: str, *, region: str = "", label: str = "",
                 populate: Callable[[Path, Path, Path, int], None] | None = None, audit_extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Provision an environment (empty or a snapshot of another), record `actor` as its owner and start it when it runs schedulers.

    `populate(data_root, duckdb_file, dbt_dir, port_offset)` fills the new directories in place of the template (restoring a backup does);
    `audit_extra` is added to the audit details."""
    slug = body.slug or slugify(body.name)
    async with _create_lock:
        if control.find_env(slug):
            raise HTTPException(status_code=409, detail=f"an environment with slug '{slug}' already exists")
        source = None
        if body.template == "clone":
            if not body.clone_from:
                raise HTTPException(status_code=422, detail="choose the environment to clone")
            source = control.get_env(body.clone_from)
        paths = control.env_paths(slug)
        # Validates every field and reserves the name, ports and offset before any data is copied.
        control.validate_slug(slug)
        control.validate_name(body.name)
        listening = {manager.proxy_port, *(e["instance_port"] for e in control.list_envs())}
        offset = control.next_port_offset(listening) if body.port_offset is None else body.port_offset
        if (clash := control.offset_clash(offset, listening)) is not None:
            raise HTTPException(status_code=409, detail=f"Port offset {offset} would put a managed service on port {clash}, which the control plane itself uses. Choose another offset.")
        port = control.next_instance_port(manager.instance_base_port)
        dst_root, dst_duckdb, dst_dbt = Path(paths["data_root"]), Path(paths["duckdb_file"]), Path(paths["dbt_dir"])
        if dst_root.exists() and any(dst_root.iterdir()):
            raise HTTPException(status_code=409, detail=f"{dst_root} already holds data; remove it or choose another slug")
        try:
            if populate is not None:
                await run_in_threadpool(populate, dst_root, dst_duckdb, dst_dbt, offset)
            elif source is not None:
                await run_in_threadpool(clone.snapshot, Path(source["data_root"]), Path(source["duckdb_file"]), Path(source["dbt_dir"]),
                                        dst_root, dst_duckdb, dst_dbt, exclude_secrets=body.exclude_secrets,
                                        port_shift=offset - source["port_offset"])
            else:
                await run_in_threadpool(clone.provision_empty, dst_root, dst_duckdb, dst_dbt)
            keys_from = source["slug"] if source is not None else (audit_extra or {}).get("source_environment")
            if keys_from:  # after the data copy: sealed AI content of the clone opens with a copy of the source's keys, re-wrapped for the new workspace
                await run_in_threadpool(aiprotect_keyring.clone_keyring, keys_from, slug)
            env = control.create_env(slug=slug, name=body.name, instance_port=port, port_offset=offset, description=body.description, color=body.color,
                                     protected=body.protected, run_schedulers=body.run_schedulers, paths=paths)
        except Exception as e:
            if dst_root.exists() and DEFAULT_DATA_ROOT / "envs" in dst_root.parents:
                await run_in_threadpool(shutil.rmtree, dst_root, ignore_errors=True)  # a failed copy can hold gigabytes: never delete them on the event loop
            aiprotect_keyring.delete_keyring(slug)
            if isinstance(e, clone.CloneError):
                raise HTTPException(status_code=409, detail=str(e)) from e
            raise
    details = {"template": body.template, "clone_from": body.clone_from, "exclude_secrets": body.exclude_secrets, "protected": body.protected, **(audit_extra or {})}
    control.audit(actor, "environment.create", slug, details)
    account_store.set_workspace_state(slug, owner=actor, **({"region": region} if region else {}), **({"label": label} if label else {}))
    account_store.audit(actor, "workspace.create", "workspace", slug, {**details, "name": env["name"], "region": region or "local", "label": label})
    if env["run_schedulers"]:
        await manager.start(slug)
    return env


async def delete(manager: Manager, env: dict[str, Any], actor: str, *, delete_data: bool) -> None:
    """Stop an environment and remove its definition and account state; its data stays on disk unless `delete_data`."""
    slug = env["slug"]
    if env["is_default"]:
        raise HTTPException(status_code=409, detail="the default environment cannot be deleted; make another environment the default first")
    await manager.stop(slug)
    control.delete_env(slug)
    aiprotect_keyring.delete_keyring(slug)  # the environment's AI encryption keys go with it
    account_store.forget_workspace(slug)
    rbac_admin.forget_workspace(slug)
    metastore_service.on_workspace_deleted(slug)
    root = Path(env["data_root"])
    if delete_data and DEFAULT_DATA_ROOT / "envs" in root.parents:
        await run_in_threadpool(_stop_postgres_clusters, root)
        await run_in_threadpool(shutil.rmtree, root, True)
    control.audit(actor, "environment.delete", slug, {"delete_data": delete_data})
    account_store.audit(actor, "workspace.delete", "workspace", slug, {"name": env["name"], "delete_data": delete_data})
