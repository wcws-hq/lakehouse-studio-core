# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Setup companion, phase 4 (compute): engines, SQL warehouses, serverless pools, remote hosts, compute policies and environments.

Checks read stores and files only. They never start an engine, a subprocess or a network call, and they are the same for every caller.
Actions call the same store and service functions the feature's routers call."""
from __future__ import annotations

import importlib.util
import os
import shutil
from pathlib import Path
from typing import Any

from app.auth import permissions as perms
from app.cloud import hosts as cloud_hosts
from app.engines import EngineError, default_engine_name, engine_names
from app.engines.admin import admin_for
from app.env import runtime as env_runtime
from app.governance import compute_policy
from app.onboarding.model import Action, ActionResult, Check, Ctx, Doc, Field, Step, StepError, Where, check, item, plural
from app.stores import cloud as cloud_store
from app.stores import compute as warehouse_store
from app.stores import environments as env_store
from app.stores import policies as policy_store
from app.stores import serverless as pool_store
from app.stores import settings as settings_store
from app.stores.settings import StoreError

_ENGINES_DOC = Doc("concepts", "Engines and compute", "engines-and-compute")


# ---------------------------------------------------------------------------------------------------------------------------------- helpers


def _text(params: dict[str, Any], key: str, label: str, *, default: str | None = None, max_len: int = 120) -> str:
    raw = params.get(key, default)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        if default is not None:
            raw = default
        else:
            raise StepError(422, f"{label} is required")
    if not isinstance(raw, str):
        raise StepError(422, f"{label} must be text")
    raw = raw.strip()
    if not raw or len(raw) > max_len:
        raise StepError(422, f"{label} must be 1 to {max_len} characters")
    return raw


def _whole(params: dict[str, Any], key: str, label: str, low: int, high: int) -> int | None:
    raw = params.get(key)
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or int(raw) != raw:
        raise StepError(422, f"{label} must be a whole number")
    if not low <= int(raw) <= high:
        raise StepError(422, f"{label} must be between {low} and {high}")
    return int(raw)


def _store_failure(e: StoreError) -> StepError:
    return StepError(e.status if 400 <= e.status < 600 else 422, str(e))


def _pid_alive(path: Path) -> bool:
    """True when the pid in `path` (first line) is a live process. No subprocess, no network."""
    try:
        pid = int(path.read_text().splitlines()[0].strip())
        os.kill(pid, 0)
    except (OSError, ValueError, IndexError):
        return False
    return True


# ---------------------------------------------------------------------------------------------------------------------------------- DuckDB


def _check_duckdb() -> Check:
    health = admin_for("duckdb").health()
    ready = health["status"] == "ready"
    version = health["version"] or "unknown version"
    return check(
        item("ready", "DuckDB answers queries", ready, f"Ready, version {version}" if ready else health["detail"][:120]),
        item("default", "A default engine is chosen", default_engine_name() in engine_names(), f"Default engine: {default_engine_name()}"),
    )


def _test_duckdb(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("engines.manage")
    health = admin_for("duckdb").health()
    ok = health["status"] == "ready"
    return ActionResult(ok=ok, changed=False, message=f"DuckDB is ready ({health['latency_ms']} ms)." if ok else f"DuckDB did not answer: {health['detail'][:160]}")


# ---------------------------------------------------------------------------------------------------------------------------------- chDB


def _chdb_installed() -> bool:
    return importlib.util.find_spec("chdb") is not None


def _check_chdb() -> Check:
    installed = _chdb_installed()
    registered = "chdb" in engine_names()
    running = installed and registered and admin_for("chdb").is_ready()
    return check(
        item("installed", "chDB is installed", installed and registered, "Installed" if installed else "The chdb package is missing"),
        item("session", "The chDB session is open", running, "Open" if running else "It opens on the first query or when you start it"),
    )


def _engine_lifecycle(ctx: Ctx, name: str, verb: str) -> ActionResult:
    ctx.require("engines.manage")
    if name not in engine_names():
        raise StepError(422, f"The {name} engine is not available on this machine")
    adm = admin_for(name)
    ready = adm.is_ready()
    if (verb == "start") == ready:
        return ActionResult(changed=False, message=f"Already {'running' if ready else 'stopped'}.")
    try:
        getattr(adm, verb)()
    except EngineError as e:
        ctx.audit(f"engine.{verb}", "engine", name, name, {"error": str(e)[:200]}, outcome="failed")
        raise StepError(400, str(e)) from e
    ctx.audit(f"engine.{verb}", "engine", name, name)
    return ActionResult(message=f"{name} {'started' if verb == 'start' else 'stopped'}.")


def _start_chdb(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    return _engine_lifecycle(ctx, "chdb", "start")


def _stop_chdb(ctx: Ctx, params: dict[str, Any]) -> None:
    _engine_lifecycle(ctx, "chdb", "stop")


# ---------------------------------------------------------------------------------------------------------------------------------- Unity Catalog


def _uc_target():
    from app.lake import uc_server  # local: the module reads data paths when used
    return uc_server


def _check_uc() -> Check:
    uc = _uc_target()
    target = uc.target()
    installed = uc.installed()
    running = _pid_alive(target.pid_path)
    detail = f"Shared metastore {target.metastore['name']}" if target.metastore else "Own server on this machine"
    return check(
        item("installed", "The Unity Catalog server is installed", installed, "Installed" if installed else "Not installed yet. It needs Java 17 or newer and a download (about 1 minute)."),
        item("running", "The server is running", running, detail if running else "Stopped"),
    )


def _install_uc(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("engines.manage")
    uc = _uc_target()
    if uc.installed():
        return ActionResult(changed=False, message="Already installed.")
    uc.install_in_background()
    ctx.audit("uc.install", "unity-catalog", f"unitycatalog-server {uc.VERSION}", f"unitycatalog-server {uc.VERSION}")
    return ActionResult(message="The download started. It takes about a minute. Open this step again to see it finish.")


def _start_uc(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("engines.manage")
    uc = _uc_target()
    if _pid_alive(uc.target().pid_path):
        return ActionResult(changed=False, message="Already running.")
    try:
        uc.start()
    except EngineError as e:
        ctx.audit("uc.start", "unity-catalog", "unity-catalog", "unity-catalog", {"error": str(e)[:200]}, outcome="failed")
        raise StepError(400, str(e)) from e
    ctx.audit("uc.start", "unity-catalog", "unity-catalog", "unity-catalog")
    return ActionResult(message="Unity Catalog is running.")


def _stop_uc(ctx: Ctx, params: dict[str, Any]) -> None:
    ctx.require("engines.manage")
    uc = _uc_target()
    if uc.attached():
        raise StepError(409, "This workspace uses a shared metastore. Stop it in the account console.")
    uc.stop()
    ctx.audit("uc.stop", "unity-catalog", "unity-catalog", "unity-catalog")


# ---------------------------------------------------------------------------------------------------------------------------------- PostgreSQL and Spark


def _postgres_cluster_dir() -> Path:
    from app.engines.postgres_engine import DATA_ROOT
    return DATA_ROOT / "cluster"


def _check_postgres() -> Check:
    from app.engines import postgres_engine
    cfg = warehouse_store.get_engine_config("postgres")
    managed = True if cfg is None else bool(cfg["managed"])
    if managed:
        binaries = bool(postgres_engine.bin_path("initdb") and postgres_engine.bin_path("pg_ctl"))
        running = _pid_alive(_postgres_cluster_dir() / "postmaster.pid")
        return check(
            item("binaries", "PostgreSQL server programs are installed", binaries,
                 "Found" if binaries else "Not found. Install PostgreSQL, for example brew install postgresql@17."),
            item("running", "The local cluster is running", running, "Running" if running else "Stopped"),
        )
    saved = bool(cfg and cfg.get("host"))
    return check(item("external", "An external server is saved", saved, f"Server {cfg['host']}:{cfg['port']}" if saved else "No server saved"),
                 note="The connection itself is not tried here. Use Test connection.")


def _test_postgres(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("engines.manage")
    health = admin_for("postgres").health()
    ok = health["status"] == "ready"
    return ActionResult(ok=ok, changed=False, message=f"PostgreSQL is ready ({health['version']})." if ok else f"PostgreSQL says {health['status']}: {health['detail'][:200]}")


def _start_postgres(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    return _engine_lifecycle(ctx, "postgres", "start")


def _stop_postgres(ctx: Ctx, params: dict[str, Any]) -> None:
    _engine_lifecycle(ctx, "postgres", "stop")


def _check_spark() -> Check:
    packages = importlib.util.find_spec("pyspark") is not None and importlib.util.find_spec("delta") is not None
    java = bool(os.environ.get("JAVA_HOME") or shutil.which("java") or any(Path("/").glob("Library/Java/JavaVirtualMachines/*")) or any(Path("/usr/lib/jvm").glob("*")))
    return check(
        item("packages", "Spark and Delta Lake packages are installed", packages, "Installed" if packages else "Run: uv add pyspark delta-spark"),
        item("java", "A Java runtime is on this machine", java, "Found (version 17 or newer is checked when Spark starts)" if java else "Install a JDK, for example brew install --cask temurin@17"),
        note="Spark starts on its first query and takes several seconds. It is not started here.",
    )


# ---------------------------------------------------------------------------------------------------------------------------------- SQL warehouses


def _check_warehouse() -> Check:
    rows = warehouse_store.list_warehouses()
    on_default = [w for w in rows if w["engine"] == default_engine_name()]
    return check(
        item("exists", "A SQL warehouse exists", bool(rows), plural(len(rows), "warehouse") if rows else "None yet"),
        item("default_engine", "A warehouse uses the default engine", bool(on_default), plural(len(on_default), "warehouse") if on_default else "None yet"),
    )


def _create_warehouse(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("warehouses.manage")
    name = _text(params, "name", "Name", default="Starter warehouse")
    engine = _text(params, "engine", "Engine", default=default_engine_name(), max_len=80)
    if engine not in engine_names():
        raise StepError(422, f"Engine must be one of: {', '.join(engine_names())}")
    defaults = settings_store.get_settings()
    size = _text(params, "size", "Size", default=defaults["warehouse_default_size"], max_len=20)
    if size not in warehouse_store.SIZE_NAMES:
        raise StepError(422, f"Size must be one of: {', '.join(warehouse_store.SIZE_NAMES)}")
    auto_stop = _whole(params, "auto_stop_minutes", "Auto stop", 0, 10080)
    if auto_stop is None:
        auto_stop = defaults["warehouse_default_auto_stop_minutes"]
    wtype = _text(params, "type", "Type", default="Serverless", max_len=20)
    if wtype not in warehouse_store.TYPES:
        raise StepError(422, f"Type must be one of: {', '.join(warehouse_store.TYPES)}")
    if any(w["name"].lower() == name.lower() for w in warehouse_store.list_warehouses()):
        return ActionResult(changed=False, message=f"Already there: a warehouse named {name} exists.")
    attrs = {"name": name, "engine": engine, "type": wtype, "size": size, "min_clusters": 1, "max_clusters": 1, "auto_stop_minutes": auto_stop}
    compute_policy.enforce("warehouse.create", compute_policy.warehouse_attrs(attrs))
    try:
        w = warehouse_store.create_warehouse(name, engine, wtype, size, 1, 1, auto_stop, ctx.username, None)
    except StoreError as e:
        raise _store_failure(e) from e
    ctx.audit("warehouse.create", "warehouse", w["id"], w["name"], {k: w[k] for k in ("engine", "type", "size", "min_clusters", "max_clusters", "auto_stop_minutes")})
    return ActionResult(message=f"Created the warehouse {w['name']}. It starts by itself when you run a query on it.", data={"id": w["id"]})


def _undo_warehouse(ctx: Ctx, params: dict[str, Any]) -> None:
    ctx.require("warehouses.manage")
    name = _text(params, "name", "Name", default="Starter warehouse").lower()
    for w in warehouse_store.list_warehouses():
        if w["name"].lower() == name and w["state"] == "Stopped" and not w["active_queries"]:
            warehouse_store.delete_warehouse(w["id"])
            ctx.audit("warehouse.delete", "warehouse", w["id"], w["name"])


_OLD_DEFAULTS: dict[str, dict[str, Any]] = {}  # previous workspace defaults per person, kept for the undo of this process only


def _check_warehouse_defaults() -> Check:
    s = settings_store.get_settings()
    size, minutes = s["warehouse_default_size"], s["warehouse_default_auto_stop_minutes"]
    small = warehouse_store.SIZE_NAMES.index(size) <= 3
    return check(
        item("auto_stop", "Idle warehouses stop on their own", 1 <= minutes <= 120, f"Stops after {minutes} minutes" if minutes else "Auto stop is off"),
        item("size", "New warehouses start small (Medium or smaller)", bool(small), f"Default size: {size}"),
    )


def _set_warehouse_defaults(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    size = params.get("size")
    values: dict[str, Any] = {}
    if size not in (None, ""):
        if size not in warehouse_store.SIZE_NAMES:
            raise StepError(422, f"Size must be one of: {', '.join(warehouse_store.SIZE_NAMES)}")
        values["warehouse_default_size"] = size
    minutes = _whole(params, "auto_stop_minutes", "Auto stop", 0, 10080)
    if minutes is not None:
        values["warehouse_default_auto_stop_minutes"] = minutes
    if not values:
        raise StepError(422, "Choose a size or an auto stop time")
    try:
        _, changes = settings_store.update_settings(values)
    except StoreError as e:
        raise _store_failure(e) from e
    if not changes:
        return ActionResult(changed=False, message="Already set.")
    _OLD_DEFAULTS[ctx.pid] = {k: v["from"] for k, v in changes.items()}
    ctx.audit("settings.update", "workspace", details=changes)
    return ActionResult(message="Saved the warehouse defaults.")


def _undo_warehouse_defaults(ctx: Ctx, params: dict[str, Any]) -> None:
    ctx.require("admin.manage")
    previous = _OLD_DEFAULTS.pop(ctx.pid, None)
    if previous:
        _, changes = settings_store.update_settings(previous)
        if changes:
            ctx.audit("settings.update", "workspace", details=changes)


# ---------------------------------------------------------------------------------------------------------------------------------- serverless pools


def _check_local_pool() -> Check:
    pools = pool_store.list_pools()
    local = [p for p in pools if p["kind"] == "local"]
    return check(item("pool", "A local serverless pool exists", bool(local), plural(len(local), "local pool") if local else "None yet"),
                 item("idle", "Pools scale to zero when idle", all(float(p["config"].get("idle_minutes") or 0) > 0 for p in local) and bool(local),
                      "Idle workers stop by themselves" if local else "No pool yet"))


def _create_pool(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("engines.manage")
    from app.serverless import engine as serverless_engine
    from app.serverless import service
    name = _text(params, "name", "Name", default="local-pool", max_len=63)
    if any(p["name"].lower() == name.lower() for p in pool_store.list_pools()):
        return ActionResult(changed=False, message=f"Already there: a pool named {name} exists.")
    config: dict[str, Any] = {}
    minutes = params.get("idle_minutes")
    if minutes not in (None, ""):
        config["idle_minutes"] = minutes
    try:
        pool_name, connection_id, cfg = service.normalize_pool(name, "local", None, config)
        pool = pool_store.create_pool(pool_name, "local", connection_id, cfg, ctx.username)
    except StoreError as e:
        raise _store_failure(e) from e
    serverless_engine.sync()
    pool_store.add_event(pool["id"], None, "pool.created", f"Pool {pool_name} created by {ctx.username}", {"kind": "local"})
    ctx.audit("serverless.pool_create", "serverless_pool", pool["id"], pool_name,
              {"kind": "local", "connection": None, "max_workers": cfg["max_workers"], "idle_minutes": cfg["idle_minutes"], "max_daily_spend": cfg["max_daily_spend"]})
    return ActionResult(message=f"Created the pool {pool_name}. A worker starts on the first run and stops when idle.", data={"id": pool["id"]})


def _undo_pool(ctx: Ctx, params: dict[str, Any]) -> None:
    ctx.require("engines.manage")
    from app.serverless import engine as serverless_engine
    from app.serverless import service
    name = _text(params, "name", "Name", default="local-pool", max_len=63).lower()
    for p in pool_store.list_pools():
        if p["name"].lower() == name and p["kind"] == "local" and not any(w["engine"] == f"serverless:{p['name']}" for w in warehouse_store.list_warehouses()):
            service.delete_pool(p["id"], ctx.username)
    serverless_engine.sync()


def _cloud_accounts() -> list[dict[str, Any]]:
    return [c for c in cloud_store.list_connections() if c["provider"] != "custom"]


def _check_cloud_pool() -> Check:
    pools = [p for p in pool_store.list_pools() if p["kind"] != "local"]
    accounts = _cloud_accounts()
    hosts = cloud_store.list_connections("custom")
    have_source = bool(accounts or hosts)
    return check(
        item("source", "A cloud account or SSH host is connected", have_source, f"{plural(len(accounts), 'account')}, {plural(len(hosts), 'host')}" if have_source else "None yet"),
        item("pool", "A cloud or host pool exists", bool(pools), plural(len(pools), "pool") if pools else "None yet"),
        needs_input=not have_source,
        note="Cloud pools need credentials that only you have." if not have_source else "",
    )


# ---------------------------------------------------------------------------------------------------------------------------------- remote hosts and instances


def _check_hosts() -> Check:
    rows = cloud_hosts.list_hosts()
    pinned = [h for h in rows if h["state"] != "key_unpinned"]
    online = [h for h in rows if h["state"] == "online"]
    workers = [h for h in rows if any(c.get("installed") for c in ((h["worker"] or {}).get("components") or {}).values())]
    return check(
        item("host", "An SSH host is registered", bool(rows), plural(len(rows), "host") if rows else "None yet"),
        item("pinned", "Host keys are pinned", bool(rows) and len(pinned) == len(rows), f"{len(pinned)} of {len(rows)} pinned"),
        item("online", "A host passed a connection test", bool(online), plural(len(online), "host") + " online" if online else "Not tested yet"),
        item("worker", "A host runs the Lakehouse worker", bool(workers), plural(len(workers), "host") if workers else "No worker set up"),
        needs_input=not rows,
        note="Adding a host needs its address and an SSH key or password." if not rows else "",
    )


def _test_host(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("engines.manage")
    wanted = _text(params, "host", "Host", max_len=120).lower()
    match = next((c for c in cloud_store.list_connections("custom") if wanted in (c["id"].lower(), c["name"].lower())), None)
    if match is None:
        raise StepError(404, "No SSH host has that name")
    from app.cloud import ssh
    try:
        result = cloud_hosts.test(match["id"])
    except (ssh.SSHError, StoreError, ValueError) as e:
        return ActionResult(ok=False, changed=False, message=f"Could not test the host: {str(e)[:200]}")
    ctx.audit("host.test", "connection", match["id"], match["name"], {"ok": result["ok"], "code": result["code"], "latency_ms": result["latency_ms"]},
              outcome="success" if result["ok"] else "failed")
    return ActionResult(ok=bool(result["ok"]), changed=False, message=result["detail"][:240])


def _check_instances() -> Check:
    accounts = [c for c in _cloud_accounts() if c["provider"] in ("aws", "gcp", "azure", "digitalocean", "hetzner", "linode", "vultr")]
    launched = [c for c in cloud_store.list_connections("custom") if c.get("source")]
    return check(
        item("account", "A cloud account is connected", bool(accounts), plural(len(accounts), "account") if accounts else "None yet"),
        item("instance", "An instance was launched from it", bool(launched), plural(len(launched), "instance") if launched else "None yet"),
        needs_input=not accounts,
        note="Launching instances needs a cloud account and creates machines that cost money." if not accounts else "",
    )


# ---------------------------------------------------------------------------------------------------------------------------------- compute policies


def _check_policies() -> Check:
    rows = policy_store.list_compute_policies()
    enabled = [p for p in rows if p["enabled"]]
    permits = [p for p in enabled if "permit" in p["cedar"]]
    return check(item("allowed", "Compute actions are allowed", bool(permits), "An enabled policy permits them" if permits else "No enabled policy permits anything: nobody can create compute"),
                 item("policies", "Compute policies are in place", bool(enabled), plural(len(enabled), "enabled policy", "enabled policies")))


def _enable_baseline(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    try:
        before = policy_store.get_compute_policy(policy_store.BASELINE_ID)
        if before["enabled"]:
            return ActionResult(changed=False, message="Already enabled.")
        updated = policy_store.update_compute_policy(policy_store.BASELINE_ID, None, None, None, False, True)
    except StoreError as e:
        raise _store_failure(e) from e
    ctx.audit("compute_policy.update", "compute_policy", updated["id"], updated["name"], {"enabled": {"from": False, "to": True}, "text_changed": False})
    return ActionResult(message="The baseline policy is on. Compute actions are allowed unless a rule forbids them.")


# ---------------------------------------------------------------------------------------------------------------------------------- environments


def _check_environments() -> Check:
    if not env_runtime.managed():
        return check(item("managed", "Environments are enabled", False, "Start the platform with backend/run.sh to use environments"),
                     note="Without the launcher this is a single workspace.")
    envs = env_store.list_envs()
    return check(
        item("managed", "Environments are enabled", True, "Enabled"),
        item("several", "There is more than one environment", len(envs) > 1, plural(len(envs), "environment")),
    )


def _check_env_protection() -> Check:
    if not env_runtime.managed():
        return check(item("managed", "Environments are enabled", False, "Start the platform with backend/run.sh to use environments"))
    envs = env_store.list_envs()
    prod = [e for e in envs if e["slug"].startswith("prod") or e["name"].lower().startswith("prod")]
    guarded = [e for e in prod if e["protected"] or e["require_confirm"] or e["read_only"] or e["deploy_freeze"]]
    return check(
        item("production", "A production environment exists", bool(prod), plural(len(prod), "production environment") if prod else "None yet"),
        item("protected", "Production has protection on", bool(prod) and len(guarded) == len(prod), f"{len(guarded)} of {len(prod)} protected"),
    )


def _protect_production(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    if not env_runtime.managed():
        raise StepError(409, "Environments are not enabled. Start the platform with backend/run.sh.")
    slug = _text(params, "slug", "Environment", max_len=31).lower()
    try:
        env = env_store.get_env(slug)
    except StoreError as e:
        raise _store_failure(e) from e
    if not env_runtime.is_settings_editor(ctx.principal, env):
        raise StepError(403, f"Only the people listed as settings editors may change {env['name']}.")
    if env["protected"] and env["require_confirm"]:
        return ActionResult(changed=False, message="Already protected.")
    patch = {"protected": True, "require_confirm": True}
    try:
        updated = env_store.update_env(slug, patch)
    except StoreError as e:
        raise _store_failure(e) from e
    changed = {k: {"from": env[k], "to": updated[k]} for k in patch if env[k] != updated[k]}
    env_store.audit(ctx.username, "environment.update", slug, {"changes": changed})
    return ActionResult(message=f"{env['name']} is now protected and asks for confirmation on risky changes.")


# ---------------------------------------------------------------------------------------------------------------------------------- the steps

_ENG_PERM = ("engines.manage",)

STEPS: tuple[Step, ...] = (
    Step(
        id="compute.duckdb", phase="compute", title="Check the built-in engine",
        why="DuckDB is the default engine. Queries, tables and dashboards run on it, so it must answer before anything else.",
        how=("Open Engines.", "Find DuckDB in the list.", "Read its status. It should say ready.", "Press Test here to run a quick probe."),
        check=_check_duckdb, where=Where("/engines", "nav:/engines"),
        actions=(Action("test", "Test DuckDB", "test", _test_duckdb, _ENG_PERM, description="Runs a tiny probe query on DuckDB and tells you if it answers.", writes=False),
                 Action("open", "Open Engines", "link", href="/engines", description="See every engine and its status.")),
        permissions=_ENG_PERM, docs=(_ENGINES_DOC,), minutes=1,
    ),
    Step(
        id="compute.chdb", phase="compute", title="Start the chDB engine",
        why="chDB runs ClickHouse inside the platform for fast analytics on large tables. It is optional.",
        how=("Open Engines.", "Find chDB in the list.", "Press Start here, or open the page and use its Start button.", "Check that its status says ready."),
        check=_check_chdb, where=Where("/engines", "nav:/engines"),
        actions=(Action("start", "Start chDB", "apply", _start_chdb, _ENG_PERM, description="Opens the in-process chDB session.", example={}, undo=_stop_chdb),
                 Action("open", "Open Engines", "link", href="/engines", description="See every engine and its status.")),
        permissions=_ENG_PERM, depends_on=("compute.duckdb",), optional=True, docs=(_ENGINES_DOC,), minutes=1,
    ),
    Step(
        id="compute.unity_catalog", phase="compute", title="Install and start Unity Catalog",
        why="Unity Catalog (OSS) adds an open catalog with volumes, functions and registered models. It needs Java 17 or newer.",
        how=("Open the Unity Catalog page.", "Press Install and wait about a minute for the download.", "Press Start.", "Check that the status says running."),
        check=_check_uc, where=Where("/catalog/uc", "nav:/catalog"),
        actions=(Action("install", "Install the server", "apply", _install_uc, _ENG_PERM, external=True, confirm="This downloads the Unity Catalog server from Maven Central. Continue?",
                        description="Downloads and prepares the Unity Catalog server in the background."),
                 Action("start", "Start the server", "apply", _start_uc, _ENG_PERM, description="Starts the Unity Catalog server on this machine, on 127.0.0.1 only.", undo=_stop_uc),
                 Action("open", "Open Unity Catalog", "link", href="/catalog/uc", description="Browse catalogs, schemas, tables and volumes of the server.")),
        permissions=_ENG_PERM, depends_on=("compute.duckdb",), optional=True,
        docs=(Doc("catalog", "Unity Catalog (OSS)", "unity-catalog-oss"),), minutes=5,
    ),
    Step(
        id="compute.postgres", phase="compute", title="Set up PostgreSQL",
        why="PostgreSQL is the engine for transactional data. Use the managed local cluster or point to a server you already run.",
        how=("Open Engines.", "Open PostgreSQL.", "Keep the managed cluster, or turn it off and enter your server.", "Press Start (managed) or Test connection."),
        check=_check_postgres, where=Where("/engines", "nav:/engines"),
        actions=(Action("start", "Start the local cluster", "apply", _start_postgres, _ENG_PERM, description="Creates the managed cluster on first use and starts it on 127.0.0.1.", undo=_stop_postgres),
                 Action("test", "Test the connection", "test", _test_postgres, _ENG_PERM, description="Connects with the saved settings and reports the result. The password is never shown.", writes=False),
                 Action("open", "Open Engines", "link", href="/engines", description="Edit the PostgreSQL connection settings.")),
        permissions=_ENG_PERM, depends_on=("compute.duckdb",), optional=True, docs=(_ENGINES_DOC,), minutes=3,
    ),
    Step(
        id="compute.spark", phase="compute", title="Prepare Apache Spark",
        why="Spark with Delta Lake runs heavy transformations in local mode. It needs Java and two Python packages.",
        how=("Install a JDK 17 or newer if the check says Java is missing.", "Add the packages with uv add pyspark delta-spark if they are missing.", "Open Engines and look at Spark.", "Run a query on Spark once. The first start takes a minute."),
        check=_check_spark, where=Where("/engines", "nav:/engines"),
        actions=(Action("open", "Open Engines", "link", href="/engines", description="See Spark's status and settings."),),
        permissions=_ENG_PERM, depends_on=("compute.duckdb",), optional=True, docs=(_ENGINES_DOC,), minutes=5,
    ),
    Step(
        id="compute.warehouse", phase="compute", title="Create a SQL warehouse",
        why="A SQL warehouse is a named, sized piece of compute that people pick in the SQL editor. It starts and stops by itself.",
        how=("Open SQL Warehouses.", "Press Create SQL warehouse.", "Give it a name and choose the engine and size.", "Save it. It starts when someone runs a query."),
        check=_check_warehouse, where=Where("/compute/sql-warehouses", "nav:/compute/sql-warehouses"),
        actions=(Action("create", "Create a starter warehouse", "form", _create_warehouse, ("warehouses.manage",),
                        fields=(Field("name", "Name", "text", required=True, default="Starter warehouse"),
                                Field("engine", "Engine", "text", default="duckdb", help="duckdb, chdb, postgres, spark or uc, as listed on Engines."),
                                Field("size", "Size", "select", options=tuple((n, n) for n in warehouse_store.SIZE_NAMES), default="Small"),
                                Field("auto_stop_minutes", "Auto stop (minutes)", "number", default=10, help="0 turns auto stop off.")),
                        description="Creates a stopped warehouse. It starts on the first query.", example={"name": "Starter warehouse", "engine": "duckdb"}, undo=_undo_warehouse),
                 Action("open", "Open SQL warehouses", "link", href="/compute/sql-warehouses", description="Manage warehouses, sizes and permissions.")),
        permissions=("warehouses.manage",), depends_on=("compute.duckdb",), docs=(Doc("sql-editor", "SQL warehouses", "sql-warehouses"), _ENGINES_DOC), minutes=2,
    ),
    Step(
        id="compute.warehouse_defaults", phase="compute", title="Set warehouse defaults",
        why="Defaults decide the size and the idle time of every new warehouse. Small sizes and a short idle time keep cost and memory low.",
        how=("Open Settings, Workspace.", "Find Default warehouse size and pick Medium or smaller.", "Set Default warehouse auto stop to a number of minutes, for example 10.", "Save."),
        check=_check_warehouse_defaults, where=Where("/settings/workspace", "nav:/settings"),
        actions=(Action("set", "Set the defaults", "form", _set_warehouse_defaults, ("admin.manage",),
                        fields=(Field("size", "Default size", "select", options=tuple((n, n) for n in warehouse_store.SIZE_NAMES), default="Small"),
                                Field("auto_stop_minutes", "Auto stop (minutes)", "number", default=10)),
                        description="Saves the default size and idle time for new warehouses.", example={"size": "X-Small", "auto_stop_minutes": 5}, undo=_undo_warehouse_defaults),),
        permissions=("admin.manage",), docs=(Doc("operations", "Settings reference", "settings-reference"),), minutes=1,
    ),
    Step(
        id="compute.policies", phase="compute", title="Review compute policies",
        why="Compute policies decide who may create warehouses, start engines and add cloud accounts. With no allowing policy nobody can.",
        how=("Open Settings, Compute policies.", "Check that the baseline policy is on, or that another policy allows your team.", "Add forbid rules for sizes or engines you want to limit.", "Test a rule with the simulator."),
        check=_check_policies, where=Where("/settings/compute-policies", "nav:/settings"),
        actions=(Action("baseline", "Turn the baseline policy on", "apply", _enable_baseline, ("admin.manage",),
                        description="Re-enables the built-in policy that allows compute actions unless a rule forbids them.", confirm="This allows compute actions for everyone the other rules do not forbid. Continue?"),
                 Action("open", "Open compute policies", "link", href="/settings/compute-policies", description="Write and test Cedar rules for compute.")),
        permissions=("admin.manage",), docs=(Doc("operations", "Settings reference", "settings-reference"),), minutes=3,
    ),
    Step(
        id="compute.serverless", phase="compute", title="Create a serverless pool",
        why="A serverless pool runs jobs, dbt and SQL on a worker that starts on demand and stops when idle. A local pool needs no cloud account.",
        how=("Open Compute, Serverless.", "Press Create pool and choose Local.", "Keep the idle time short, for example 10 minutes.", "Save. The first run starts a worker."),
        check=_check_local_pool, where=Where("/compute/serverless", "nav:/compute"),
        actions=(Action("create", "Create a local pool", "form", _create_pool, _ENG_PERM,
                        fields=(Field("name", "Pool name", "text", required=True, default="local-pool"),
                                Field("idle_minutes", "Idle minutes", "number", default=10, help="From 0.1 to 1440.")),
                        description="Creates a local pool. Nothing starts until work arrives.", example={"name": "local-pool"}, undo=_undo_pool),
                 Action("open", "Open serverless pools", "link", href="/compute/serverless", description="See pools, clusters and runs.")),
        permissions=_ENG_PERM, depends_on=("compute.duckdb",), docs=(_ENGINES_DOC,), minutes=2,
    ),
    Step(
        id="compute.serverless_cloud", phase="compute", title="Add a cloud or host pool",
        why="A cloud or SSH host pool moves heavy work off this machine. It needs a cloud account or a host that you connect.",
        how=("Connect a cloud account or an SSH host first.", "Open Compute, Serverless.", "Press Create pool and choose the cloud or Host.", "Run the plan or check to confirm access."),
        check=_check_cloud_pool, where=Where("/compute/serverless", "nav:/compute"),
        actions=(Action("clouds", "Connect a cloud account", "link", href="/compute/clouds", description="Add a cloud account or an SSH host."),
                 Action("open", "Open serverless pools", "link", href="/compute/serverless", description="Create the pool.")),
        permissions=_ENG_PERM, depends_on=("compute.serverless",), optional=True, external=True, minutes=10,
    ),
    Step(
        id="compute.hosts", phase="compute", title="Register a remote SSH host",
        why="A remote host can run a worker with PostgreSQL, Spark or DuckDB. Its host key is pinned so nobody can pretend to be it.",
        how=("Open Compute, Cloud.", "Add a custom host with its address and an SSH key.", "Scan the host key, compare the fingerprint, then pin it.", "Test the connection, then set up the worker."),
        check=_check_hosts, where=Where("/compute/clouds", "nav:/compute/clouds"),
        actions=(Action("test", "Test a host", "test", _test_host, _ENG_PERM,
                        fields=(Field("host", "Host name", "text", required=True, help="The name you gave the host."),),
                        description="Connects over SSH and runs a harmless probe. Needs a pinned host key. The key and password are never shown.", external=True, writes=False),
                 Action("open", "Open Cloud and hosts", "link", href="/compute/clouds", description="Add and manage SSH hosts.")),
        permissions=_ENG_PERM, optional=True, external=True, minutes=10,
    ),
    Step(
        id="compute.instances", phase="compute", title="Launch a cloud instance",
        why="Instances are virtual machines created in your cloud account. Each becomes an SSH host you can use as a worker.",
        how=("Connect a cloud account under Compute, Cloud.", "Open Compute, Instances.", "Pick a region, a size and an image.", "Review the price estimate, then launch."),
        check=_check_instances, where=Where("/compute/instances", "nav:/compute"),
        actions=(Action("clouds", "Connect a cloud account", "link", href="/compute/clouds", description="Add credentials for a cloud provider."),
                 Action("open", "Open instances", "link", href="/compute/instances", description="Launch and manage cloud instances.")),
        permissions=_ENG_PERM, optional=True, external=True, minutes=10,
    ),
    Step(
        id="compute.environments", phase="compute", title="Add test and production environments",
        why="Environments keep development, test and production apart. Each one has its own data, jobs and settings, and you promote changes between them.",
        how=("Start the platform with backend/run.sh if environments are hidden.", "Open Settings, Environments.", "Press Create environment and add Test and Production.", "Ask an account admin to create them if the button is missing."),
        check=_check_environments, where=Where("/settings/environments", "nav:/settings"),
        actions=(Action("open", "Open environments", "link", href="/settings/environments", description="Creating an environment needs the account admin role."),),
        permissions=("account.admin", "admin.manage"), optional=True, docs=(Doc("environments", "Creating an environment", "creating-an-environment"),), minutes=5,
    ),
    Step(
        id="compute.environment_protection", phase="compute", title="Protect production",
        why="Protection makes risky changes in production ask for confirmation, so one slip cannot damage live data.",
        how=("Open Settings, Environments.", "Open the production environment.", "Turn on Protected and Require confirmation.", "Add settings editors if only some admins may change it."),
        check=_check_env_protection, where=Where("/settings/environments", "nav:/settings"),
        actions=(Action("protect", "Protect an environment", "form", _protect_production, ("admin.manage",),
                        fields=(Field("slug", "Environment slug", "text", required=True, default="prod"),),
                        description="Turns on Protected and Require confirmation for the environment.", confirm="Risky changes in this environment will ask for confirmation. Continue?"),
                 Action("open", "Open environments", "link", href="/settings/environments", description="Review every protection setting.")),
        permissions=("admin.manage",), depends_on=("compute.environments",), optional=True, docs=(Doc("environments", "Protection settings", "protection-settings"),), minutes=2,
    ),
)

assert all(a.permissions == () or all(p in perms.PERMISSIONS for p in a.permissions) for s in STEPS for a in s.actions)
