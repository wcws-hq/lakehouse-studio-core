# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Managed PostgreSQL instances of this environment and where each keeps its files and ports.

    kind      engine name           what it is
    primary   postgres              the managed local cluster (slot 0, `data/postgres`)
    clone     postgres-<slug>       a managed local cluster restored from a backup of another instance (slots 1..MAX_CLONES, `data/lakebase/clones/<slug>`)
    remote    postgres:<host name>  a PostgreSQL server on a Lakehouse worker host, reached through an SSH tunnel (SQL-level features only)

Ports of a managed instance are its base number plus the slot plus the environment's offset (`app/paths.py::port`): PostgreSQL 54329+slot, PgBouncer
54360+slot, PostgREST 54390+slot. Managed instances share nothing but the machine; every feature keeps its files under `work_dir(instance, ...)`.
"""
import re
import threading
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app import workers
from app.engines import _registry, register
from app.engines.postgres_engine import PostgresEngine
from app.lakebase import store
from app.lakebase.errors import Conflict, LakebaseError, NotFound, Unsupported
from app.paths import data_dir, port

PRIMARY = "postgres"
CLONE_PREFIX = "postgres-"
MAX_CLONES = 15
POOLER_BASE_PORT = 54360
REST_BASE_PORT = 54390
SLUG = re.compile(r"^[a-z][a-z0-9]{0,23}(-[a-z0-9]{1,24}){0,2}$")

SCHEMA = """
create table if not exists clones (
  id text primary key, slug text not null unique, slot integer not null unique, source text not null, restore text not null,
  created_by text not null, created_at text not null);
"""
_lock = threading.Lock()


@dataclass(frozen=True)
class Ports:
    postgres: int
    pooler: int
    rest: int


@dataclass(frozen=True)
class Instance:
    id: str  # the engine name; also the `{instance}` of every /api/lakebase route
    kind: str  # primary | clone | remote
    engine: Any  # PostgresEngine (managed) or RemotePostgresEngine
    slot: int | None
    label: str

    @property
    def managed(self) -> bool:
        """True for a cluster this application starts, stops, backs up and fronts with PgBouncer and PostgREST."""
        return self.kind in ("primary", "clone") and bool(self.engine._cfg()["managed"])

    @property
    def cluster_dir(self) -> Path:
        return self.engine.cluster_dir

    @property
    def ports(self) -> Ports:
        assert self.slot is not None
        return Ports(self.engine._cfg()["port"], port("pgbouncer", POOLER_BASE_PORT + self.slot), port("postgrest", REST_BASE_PORT + self.slot))


def work_dir(inst: Instance | str, *parts: str) -> Path:
    """The instance's own directory for Managed PostgreSQL files (`data/lakebase/<id>/...`, owner-only, created). `:` of a remote id becomes `_`."""
    iid = inst if isinstance(inst, str) else inst.id
    return data_dir("lakebase", re.sub(r"[^A-Za-z0-9._-]", "_", iid), *parts)


def _kind(name: str) -> str:
    if name == PRIMARY:
        return "primary"
    return "remote" if name.startswith("postgres:") else "clone"


def _slot(name: str, engine: Any) -> int | None:
    return getattr(engine, "slot", None) if _kind(name) != "remote" else None


def get(instance_id: str) -> Instance:
    """The instance named by `instance_id`; raises NotFound (404) for an unknown one or any engine that is not PostgreSQL."""
    engine = _registry.get(instance_id)
    if engine is None or not instance_id.startswith("postgres") or getattr(engine, "kind", None) != "postgres":
        raise NotFound(f"unknown Managed PostgreSQL instance: {instance_id}")
    return Instance(instance_id, _kind(instance_id), engine, _slot(instance_id, engine), getattr(engine, "label", instance_id))


def list_all() -> list[Instance]:
    names = sorted(n for n in _registry if n.startswith("postgres") and getattr(_registry[n], "kind", None) == "postgres")
    names.sort(key=lambda n: (n != PRIMARY, n))
    return [get(n) for n in names]


def require_managed(inst: Instance, what: str) -> None:
    """Raise a truthful refusal when `what` needs a cluster this application runs."""
    if inst.kind == "remote":
        raise Unsupported(f"{what} is not available for {inst.label}: it runs on a worker host this application reaches over SSH and does not run services on. "
                          "Use the managed PostgreSQL instance, or set this up on the host itself.", code="remote_unsupported")
    if not inst.engine._cfg()["managed"]:
        raise Unsupported(f"{what} needs the managed local cluster. The instance {inst.id} is configured to use an external server.", code="external_unsupported")


# ---------------------------------------------------------------------------------------------------------------- clones

def _engine_for(row: Any) -> PostgresEngine:
    return PostgresEngine(row["id"], data_dir("lakebase", "clones", row["slug"]), row["slot"], f"PostgreSQL clone {row['slug']}")


def register_clones() -> None:
    """Register an engine for every clone in the store. Reads the local store only; called when the engines package loads."""
    with closing(store.connect(SCHEMA)) as c:
        rows = c.execute("select * from clones order by slot").fetchall()
    for row in rows:
        register(row["id"], _engine_for(row))


def clones() -> list[dict[str, Any]]:
    with closing(store.connect(SCHEMA)) as c:
        return [dict(r) for r in c.execute("select * from clones order by slot")]


def create_clone(slug: str, source: str, restore: str, actor: str) -> Instance:
    """Reserve a slot and the engine name for a new clone and register its engine. The cluster itself is created by the restore. Raises Conflict when the
    name is taken or all slots are used, Invalid (400) for a bad slug."""
    if not SLUG.match(slug):
        raise LakebaseError("Use a short lower-case name: letters and digits, with single dashes between parts (for example orders-before-incident).")
    iid = CLONE_PREFIX + slug
    with _lock, closing(store.connect(SCHEMA)) as c, c:
        if c.execute("select 1 from clones where id=?", (iid,)).fetchone() or iid in _registry:
            raise Conflict(f"An instance named {iid} already exists.", code="name_taken")
        used = {r["slot"] for r in c.execute("select slot from clones")}
        free = next((s for s in range(1, MAX_CLONES + 1) if s not in used), None)
        if free is None:
            raise Conflict(f"This environment already has {MAX_CLONES} clones. Delete one first.", code="clone_limit")
        c.execute("insert into clones (id, slug, slot, source, restore, created_by, created_at) values (?,?,?,?,?,?,?)",
                  (iid, slug, free, source, restore, actor, store.now()))
        row = c.execute("select * from clones where id=?", (iid,)).fetchone()
    register(iid, _engine_for(row))
    return get(iid)


def drop_clone(instance_id: str) -> None:
    """Unregister a clone and forget its rows. The caller stops the cluster and removes the directories first."""
    inst = get(instance_id)
    if inst.kind != "clone":
        raise Conflict("Only clones can be deleted; the primary instance and remote servers are managed elsewhere.", code="not_a_clone")
    with _lock, closing(store.connect(SCHEMA)) as c, c:
        c.execute("delete from clones where id=?", (instance_id,))
    _registry.pop(instance_id, None)
    store.forget_instance(instance_id)


__all__ = ["PRIMARY", "Instance", "Ports", "clones", "create_clone", "drop_clone", "get", "list_all", "register_clones", "require_managed", "work_dir"]


# ---------------------------------------------------------------------------------------------------------------- hooks
# Capabilities that run processes (PostgREST, PgBouncer) or threads (the backup scheduler) register here when their module is imported (the routers
# import them at start-up), so the application can start them with the server, stop them with it, and clean up when a clone is deleted.

_startup: list[Any] = []
_shutdown: list[Any] = []
_drop: list[Any] = []


def on_startup(fn: Any) -> None:
    """`fn()` runs once when the application starts (after the lifespan hook ran migrations). Must not raise for a missing binary; log and carry on."""
    if fn not in _startup:
        _startup.append(fn)


def on_shutdown(fn: Any) -> None:
    """`fn()` runs when the application stops: terminate the processes this capability started."""
    if fn not in _shutdown:
        _shutdown.append(fn)


def on_drop(fn: Any) -> None:
    """`fn(instance)` runs before a clone is deleted: stop its processes and remove its files and secrets."""
    if fn not in _drop:
        _drop.append(fn)


def run_startup() -> None:
    if not workers.is_primary():
        return
    _run(_startup, "start")


def run_shutdown() -> None:
    if not workers.is_primary():
        return
    _run(_shutdown, "stop")


def run_drop(inst: Instance) -> None:
    _run(_drop, "clean up", inst)


def _run(fns: list[Any], what: str, *args: Any) -> None:
    import logging

    for fn in fns:
        try:
            fn(*args)
        except Exception:  # noqa: BLE001 - one capability failing must not stop the others from starting, stopping or cleaning up
            logging.getLogger("uvicorn.error").exception("Managed PostgreSQL: could not %s (%s)", what, getattr(fn, "__module__", fn))


try:
    register_clones()
except Exception:  # noqa: BLE001 - an unreadable store must not stop the API from starting; the other engines still register
    import logging

    logging.getLogger("uvicorn.error").exception("Managed PostgreSQL clone engines were not registered")
