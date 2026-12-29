# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The setup companion's self-test: real end to end probes (a query, the catalog, a job, the AI gateway, a notification, a backup).

Each probe runs in its own worker thread with a deadline, as the person who asked (so their permissions apply), and removes whatever it created, also when it fails.
Only counts, timings and short sentences leave a probe: never data, never secrets.
"""
from __future__ import annotations

import asyncio
import contextvars
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from app.onboarding import store
from app.onboarding.model import Ctx

DEFAULT_TIMEOUT = 8.0
JOB_TIMEOUT = 25.0
JOB_WAIT = 20.0


class _Skip(Exception):
    """The probe cannot run here; the message is the plain reason."""


@dataclass(frozen=True)
class Probe:
    id: str
    label: str
    run: Callable[[Ctx], str]  # returns the detail when it passes; raises _Skip to skip; anything else fails
    permissions: tuple[str, ...] = ()  # any of these lets the probe run
    timeout: float = DEFAULT_TIMEOUT


def _short(e: BaseException) -> str:
    text = " ".join(str(getattr(e, "detail", None) or e).split())
    return (text or type(e).__name__)[:160]


# ------------------------------------------------------------------------------------------------------------------------------------------- probes


def _sql(ctx: Ctx) -> str:
    from app.governance import context as governance
    from app.routers.sql import run_and_log

    t0 = time.perf_counter()
    with governance.as_principal(ctx.principal):
        one = run_and_log("select 1 as ok", engine=None, schema_name=None, row_limit=10, source="Setup companion")
        real = run_and_log("select count(*) as n from information_schema.tables", engine=None, schema_name=None, row_limit=10, source="Setup companion")
    if one["row_count"] != 1 or real["row_count"] != 1:
        raise RuntimeError("The query did not return the expected rows.")
    return f"Two statements ran in {round((time.perf_counter() - t0) * 1000)} ms."


def _catalog(ctx: Ctx) -> str:
    from app.engines import get_engine
    from app.governance import context as governance
    from app.routers import catalog as cr

    with governance.as_principal(ctx.principal):
        inv = cr._visible_inventory(get_engine(None), ctx.principal)
    schemas = sum(len(s) for s in inv.values())
    tables = sum(len(t) for s in inv.values() for t in s.values())
    return f"{_n(len(inv), 'catalog')}, {_n(schemas, 'schema')}, {_n(tables, 'table')} visible."


def _n(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _job(ctx: Ctx) -> str:
    from app.env import runtime
    from app.governance import context as governance
    from app.routers import jobs as jr
    from app.stores import jobs as js

    reason = runtime.write_block_reason("the job self-test")
    if reason:
        raise _Skip("This environment is read-only, so the job test cannot create a job.")
    p = ctx.principal
    name = f"onboarding-selftest-{uuid.uuid4().hex[:8]}"
    job_id: int | None = None
    run_id: int | None = None
    try:
        with governance.as_principal(p):
            body = jr.JobIn(name=name, description="Created and removed by the setup companion self-test.", tags={"selftest": "onboarding"},
                            tasks=[jr.TaskIn(task_key="ping", type="sql", config={"statement": "select 1 as ok"})])
            job = jr.create_job(body, p=p)
            job_id = job["id"]
            t0 = time.monotonic()
            run_id = jr.launch_run(js.get_job(job_id), "manual", started_by=p["username"], refuse_when_busy=True)
            while True:
                run = js.get_run(run_id)
                if run and run["status"] not in js.ACTIVE_RUN:
                    break
                if time.monotonic() - t0 > JOB_WAIT:
                    jr.request_cancel(run_id)
                    raise RuntimeError(f"The job did not finish within {int(JOB_WAIT)} seconds.")
                time.sleep(0.2)
        if run["status"] != "success":
            raise RuntimeError(f"The job ended with status {run['status']}.")
        return f"A job ran to success in {round(time.monotonic() - t0, 1)} s."
    finally:
        _cleanup_job(jr, js, job_id, run_id, p)


def _cleanup_job(jr: Any, js: Any, job_id: int | None, run_id: int | None, p: dict[str, Any]) -> None:
    if job_id is None:
        return
    deadline = time.monotonic() + 5
    while run_id is not None and time.monotonic() < deadline:  # a cancelled run needs a moment to stop
        run = js.get_run(run_id)
        if run is None or run["status"] not in js.ACTIVE_RUN:
            break
        time.sleep(0.2)
    if run_id is not None and js.get_run(run_id) is not None:
        js.delete_run(run_id)
    jr.delete_job(job_id, p=p)


def _gateway(ctx: Ctx) -> str:
    from app.ai import providers
    from app.routers import gateway as gw
    from app.stores import ai as ai_store

    models = [m for m in ai_store.list_models() if m["enabled"] and m["provider_enabled"] and m["kind"] == providers.CHAT]
    if not models:
        raise _Skip("No model provider is configured yet.")
    default = ai_store.get_kv("default_model")
    model = next((m for m in models if m["alias"] == default), models[0])
    out = asyncio.run(gw.test_model(model["id"]))
    if not out.get("ok"):
        raise RuntimeError("The model did not answer: " + gw._scrubbed(str(out.get("error") or "no reason given"))[:120])
    return f"The gateway answered in {out.get('latency_ms', 0)} ms."


def _notification(ctx: Ctx) -> str:
    from app.notify import service
    from app.stores import notify as ns

    pid = ctx.pid
    title = f"Setup self-test {uuid.uuid4().hex[:8]}"
    nid: int | None = None
    try:
        results = service.deliver(ctx.principal, "onboarding.selftest", title, "This message checks that the bell works. It is removed right away.", None, "test", ["in_app"])
        if not results or not all(r["ok"] for r in results):
            raise RuntimeError("The in-app notification could not be stored.")
        mine = ns.list_notifications(pid, False, 20, None)["items"]
        found = next((n for n in mine if n["title"] == title), None)
        if found is None:
            raise RuntimeError("The notification was stored but is not in your list.")
        nid = found["id"]
        if ns.mark_read(pid, nid) != 1:
            raise RuntimeError("The notification could not be marked as read.")
        return "A notification reached your bell."
    finally:
        if nid is None:  # find it again if the read back failed half way
            nid = next((n["id"] for n in ns.list_notifications(pid, False, 20, None)["items"] if n["title"] == title), None)
        if nid is not None:
            ns.delete_notification(pid, nid)


def _backup(ctx: Ctx) -> str:
    from app.ops import backups

    slug = backups.current().slug
    done = [m for m in backups.list_manifests(slug) if m.get("status") == "ok"]
    if not done:
        raise RuntimeError("No completed backup exists yet.")
    newest = done[0]
    if not backups.archive_path(slug, newest["id"]).exists():
        raise RuntimeError("The newest backup is listed but its file is missing.")
    return f"{_n(len(done), 'completed backup')}; the newest was made at {newest.get('finished_at') or newest.get('created_at')}."


PROBES: tuple[Probe, ...] = (
    Probe("sql", "A SQL query runs", _sql, ("sql.execute",)),
    Probe("catalog", "The catalog can be listed", _catalog, ("catalog.read",)),
    Probe("job", "A job runs end to end", _job, ("sql.execute",), JOB_TIMEOUT),
    Probe("ai_gateway", "The AI gateway answers", _gateway),
    Probe("notification", "A notification reaches the bell", _notification),
    Probe("backup", "A backup exists and is readable", _backup, ("admin.manage", "metrics.read")),
)


# ------------------------------------------------------------------------------------------------------------------------------------------- runner


def _run_one(probe: Probe, ctx: Ctx) -> dict[str, Any]:
    t0 = time.perf_counter()

    def done(ok: bool, detail: str, skipped: bool = False, skip_kind: str | None = None) -> dict[str, Any]:
        """`skip_kind` says why a probe was skipped: `permission` (the person cannot run it) or `setup` (something it needs is not configured yet)."""
        return {"id": probe.id, "label": probe.label, "ok": ok, "skipped": skipped, "skip_kind": skip_kind if skipped else None, "detail": detail, "ms": round((time.perf_counter() - t0) * 1000)}

    if probe.permissions and not ctx.holds(*probe.permissions):
        return done(False, f"You need the {' or '.join(probe.permissions)} permission.", True, "permission")
    box: dict[str, Any] = {}

    def work() -> None:
        try:
            box["detail"] = probe.run(ctx)
        except _Skip as e:
            box["skip"] = str(e)
        except BaseException as e:  # noqa: BLE001 - a probe reports any failure as its own result
            box["error"] = _short(e)

    thread = threading.Thread(target=contextvars.copy_context().run, args=(work,), daemon=True, name=f"selftest-{probe.id}")
    thread.start()
    thread.join(probe.timeout)
    if thread.is_alive():
        return done(False, f"It did not finish within {int(probe.timeout)} seconds.")
    if "skip" in box:
        return done(False, box["skip"], True, "setup")
    if "error" in box:
        return done(False, box["error"])
    return done(True, box["detail"])


def run(ctx: Ctx) -> dict[str, Any]:
    probes = [_run_one(p, ctx) for p in PROBES]
    passed = sum(1 for p in probes if p["ok"])
    skipped = sum(1 for p in probes if p["skipped"])
    result = {"ok": passed == len(probes), "passed": passed, "failed": len(probes) - passed - skipped, "skipped": skipped,
              "ran_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "probes": probes}
    store.selftest_save(result)
    return result
