# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Builds and refreshes the persisted knowledge graph.

`run()` reads every source (see `app/kg/collect.py`), merges the result with what a source that could not be read last time still holds, adds the
people, Discover and similarity layers on top, and writes only the difference to `stores/kg.py`. One build runs at a time per environment; `start()`
runs it on a worker thread (the page polls `status()`), and `scheduler` starts one when the graph is older than the configured interval.
Builds run as the workspace owner: the graph holds everything, and every read is filtered for the person asking (`app/kg/access.py`).
"""
import json
import logging
import threading
import time
from contextlib import nullcontext
from typing import Any

from app import lineagegraph, workers
from app.governance import context as governance
from app.kg import collect, enrich, similar
from app.notify import emit
from app.stores import kg as store
from app.stores import settings as settings_store

log = logging.getLogger("uvicorn.error")

DEFAULT_INTERVAL_MINUTES = 360
INTERVALS = (0, 15, 60, 360, 1440)  # minutes; 0 switches the scheduled refresh off
LAYERS = {"people", "discover", "similarity"}  # sources built from the others, always rebuilt

_lock = threading.Lock()
_state: dict[str, Any] = {"running": False, "build_id": None, "step": None, "started_at": None}


class Busy(Exception):
    """A build is already running."""


def interval_minutes() -> int:
    raw = store.get_meta("interval_minutes")
    return DEFAULT_INTERVAL_MINUTES if raw is None else int(raw)


def set_interval(minutes: int) -> None:
    if minutes not in INTERVALS:
        raise ValueError(f"interval must be one of {', '.join(map(str, INTERVALS))} minutes")
    store.set_meta("interval_minutes", str(minutes))


def status() -> dict[str, Any]:
    last = store.last_build()
    return {"running": _state["running"], "step": _state["step"], "started_at": _state["started_at"], "build_id": _state["build_id"],
            "last": last, "interval_minutes": interval_minutes(), "intervals": list(INTERVALS), "generation": store.generation(),
            "similarity": _similarity_info()}


def _similarity_info() -> dict[str, Any] | None:
    raw = store.get_meta("similarity")
    return json.loads(raw) if raw else None


def _step(name: str) -> None:
    _state["step"] = name


def _glossary_columns() -> set[tuple[str, str]]:
    from app.kg.kinds import split_column_id
    return {c for link in store.all_links() if (c := split_column_id(link["asset_id"]))}


def _collect(ctx: collect.Ctx, sources: dict[str, collect.Result], errors: list[str], skipped: dict[str, str]) -> None:
    """Run every source collector; a failing one is reported and left out of `sources` so its previous rows stay."""
    def attempt(name: str, fn: Any) -> None:
        _step(name)
        try:
            result = fn()
        except collect.Skipped as e:
            skipped[name] = str(e)
            return
        except Exception as e:  # noqa: BLE001 - one unreadable store must not hide the others
            log.exception("knowledge graph source %s failed", name)
            errors.append(f"{name}: {e}")
            return
        if isinstance(result, dict):
            sources.update(result)
        else:
            sources[name] = result

    attempt("warehouse", lambda: collect.warehouse(ctx, _glossary_columns() | collect.dbt_test_columns(ctx)))
    attempt("dbt", lambda: collect.dbt(ctx))
    attempt("readers", lambda: collect.readers(ctx))
    attempt("jobs", lambda: collect.jobs(ctx))
    attempt("agents", lambda: collect.agents(ctx))
    attempt("serving", lambda: collect.serving(ctx))
    attempt("mlflow", lambda: collect.mlflow(ctx))
    attempt("vector", lambda: collect.vector(ctx))
    attempt("docintel", lambda: collect.docintel(ctx))


def _keep_lineage_edges(model: lineagegraph.Model, fresh: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """When lineage could not read one of its inputs (a broken dbt manifest, a failed view listing) its table edges are incomplete: keep the earlier
    `derives_from` edges that are not in this result rather than dropping lineage because one source hiccuped."""
    if not model.errors:
        return []
    have = {(e["source"], e["target"], e["kind"]) for e in fresh}
    return [e for e in store.all_edges() if e["origin"] == "warehouse" and e["kind"] == "derives_from" and (e["source"], e["target"], e["kind"]) not in have]


def _owner() -> dict[str, Any] | None:
    try:
        return settings_store.owner()
    except settings_store.StoreError:
        return None


def run(trigger: str = "manual", actor: str = "system") -> dict[str, Any]:
    """Build the graph now, on this thread. Raises Busy when a build is running."""
    if not _lock.acquire(blocking=False):
        raise Busy("A knowledge graph build is already running")
    try:
        build_id = store.start_build(trigger, actor)
    except BaseException:
        _lock.release()  # a build that never started must not leave the next one answering "already running" until a restart
        log.exception("knowledge graph build could not start")
        raise
    _state.update(running=True, build_id=build_id, step="lineage", started_at=store.now_ms())
    errors: list[str] = []
    skipped: dict[str, str] = {}
    try:
        owner = _owner()
        with governance.as_principal(owner) if owner else nullcontext():
            model = lineagegraph.get_model(force=True)
            errors += [f"lineage {e}" for e in model.errors]
            _step("history")
            lineagegraph.load_usage(model)
            people_nodes, people_edges, users = collect.people()
            ctx = collect.Ctx(model, users)
            sources: dict[str, collect.Result] = {}
            _collect(ctx, sources, errors, skipped)
            ran = {*sources, *LAYERS}
            existing = store.all_nodes()
            retained = {n["id"]: n for n in existing if n["source"] not in ran and n["source"] != store.GLOSSARY_SOURCE}
            glossary = {n["id"]: n for n in existing if n["source"] == store.GLOSSARY_SOURCE}
            fresh = [n for part in sources.values() for n in part[0]]
            fresh_edges = [e for part in sources.values() for e in part[1]]
            fresh_edges += _keep_lineage_edges(model, fresh_edges)
            # Rows of a source that was not read this time stay; the layers on top are computed over the union.
            nodes = {**retained, **glossary, **{n["id"]: n for n in [*fresh, *people_nodes]}}

            _step("discover")
            discover_nodes: list[dict[str, Any]] = []
            discover_edges: list[dict[str, Any]] = []
            try:
                discover_nodes, discover_edges = enrich.discover(nodes, set(users))
            except Exception as e:  # noqa: BLE001
                log.exception("knowledge graph discover layer failed")
                errors.append(f"discover: {e}")
                ran.discard("discover")
            nodes.update({n["id"]: n for n in discover_nodes})

            _step("similarity")
            sim_edges: list[dict[str, Any]] = []
            sim_info: dict[str, Any] = {"method": "none", "detail": ""}
            try:
                sim_edges, sim_info = similar.compute(list(nodes.values()))
                store.set_meta("similarity", json.dumps(sim_info))
            except Exception as e:  # noqa: BLE001
                log.exception("knowledge graph similarity layer failed")
                errors.append(f"similarity: {e}")
                ran.discard("similarity")

            _step("save")
            owner_edges = collect.owners(ctx, list(nodes.values()))
            write_nodes = [n for n in [*fresh, *people_nodes, *discover_nodes] if n["source"] in ran]
            write_edges = [e for e in [*fresh_edges, *people_edges, *owner_edges, *discover_edges, *sim_edges] if e["origin"] in ran]
            counts = store.replace_sources(ran, write_nodes, write_edges)
            store.sync_glossary()
        store.finish_build(build_id, status="partial" if errors else "success", errors=[*errors, *skipped.values()],
                           sources={"read": sorted(sources), "kept": sorted(skipped), "similarity": sim_info}, **counts)
        if trigger == "manual" or errors:  # a scheduled refresh only speaks up when something went wrong
            emit("graph.refreshed", {"title": "Knowledge graph refreshed" if not errors else "Knowledge graph refreshed with errors",
                                     "body": f"{counts['added']} added, {counts['updated']} updated, {counts['removed']} removed" + (f". {errors[0]}" if errors else ""),
                                     "kind": "warning" if errors else "success", "url": "/graph", "owner": actor if trigger == "manual" else None})
        return store.last_build() or {}
    except Exception as e:
        log.exception("knowledge graph build failed")
        store.finish_build(build_id, status="failed", added=0, updated=0, removed=0, errors=[*errors, str(e)], sources={})
        emit("graph.refreshed", {"title": "Knowledge graph refresh failed", "body": str(e)[:300], "kind": "failure", "url": "/graph", "owner": actor if trigger == "manual" else None})
        raise
    finally:
        _state.update(running=False, step=None)
        _lock.release()


def start(trigger: str, actor: str) -> dict[str, Any]:
    """Run a build on a worker thread. Raises Busy when one is running; the caller polls `status()`."""
    workers.require_primary("a knowledge graph build")
    if _state["running"]:
        raise Busy("A knowledge graph build is already running")

    def work() -> None:
        try:
            run(trigger, actor)
        except Exception:  # noqa: BLE001 - run() already logged it and recorded the failed build
            pass

    threading.Thread(target=work, daemon=True, name="kg-build").start()
    time.sleep(0.05)
    return status()


# ---------------------------------------------------------------- schedule

_scheduler_started = False
_scheduler_guard = threading.Lock()
TICK_SECONDS = 60
STARTUP_DELAY_SECONDS = 20


def _due() -> bool:
    minutes = interval_minutes()
    if minutes <= 0 or _state["running"]:
        return False
    last = store.last_build()
    if last is None or last["finished_at"] is None:
        return last is None or last["status"] != "running"
    return time.time() * 1000 - last["finished_at"] >= minutes * 60_000


def _loop() -> None:
    time.sleep(STARTUP_DELAY_SECONDS)
    while True:
        try:
            due = _due()
        except Exception:  # noqa: BLE001 - a store that cannot answer now may answer on the next tick
            log.exception("knowledge graph schedule check failed")
            due = False
        if due:
            try:
                run("schedule", "system")
            except Exception:  # noqa: BLE001 - run() logged it and recorded the failed build; the loop keeps its schedule
                pass
        time.sleep(TICK_SECONDS)


def start_scheduler() -> None:
    global _scheduler_started
    if not workers.is_primary():
        return
    with _scheduler_guard:
        if _scheduler_started:
            return
        _scheduler_started = True
    store.fail_stale_builds()  # a build left `running` by a process that died
    threading.Thread(target=_loop, daemon=True, name="kg-scheduler").start()
