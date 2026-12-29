# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Setup companion steps of phase 11, Managed PostgreSQL: the instance, a database, extensions, the Data API, the connection endpoint, backups and recovery.

Applicability: every step applies only when the profile goals include `etl`, `apps` or `ml` (the work that keeps operational data, serves app backends or
needs vectors), and every step is optional. Managed PostgreSQL needs outside software (PostgreSQL, PgBouncer, PostgREST and pgBackRest binaries) that a workspace may
not have installed, so it must never hold the readiness score below 100 for a workspace that does not use it.

Checks only read the local stores and the cheap state of the managed instance (one short connection attempt, never a start). They never start Postgres,
PgBouncer, PostgREST or pgBackRest. Actions call the same functions as `routers/lakebase*.py` and all need `engines.manage`.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

from app.engines import EngineError
from app.lakebase import backrest, credentials, dataapi, extensions, instances, pooler, tools
from app.lakebase import restore as lb_restore
from app.lakebase import sql as lbsql
from app.lakebase.errors import LakebaseError
from app.lakebase.errors import NotFound as LakebaseNotFound
from app.onboarding.model import Action, ActionResult, Check, Ctx, Doc, Field, Step, StepError, Where, check, item, plural

PERM = "engines.manage"
GOALS = ("etl", "apps", "ml")
DOC = "managed-postgresql"
BACKUP_MAX_AGE_HOURS = 30 * 24
RECENT_BACKUP_HOURS = 24
PROTECTED_DATABASES = {"postgres", "template0", "template1"}


# ------------------------------------------------------------------------------------------------------------------------------------ helpers

def _primary() -> instances.Instance | None:
    try:
        return instances.get(instances.PRIMARY)
    except LakebaseNotFound:
        return None


def _health(inst: instances.Instance) -> dict[str, Any]:
    return inst.engine.health()


def _ready(inst: instances.Instance) -> bool:
    return _health(inst)["status"] == "ready"


def _managed(inst: instances.Instance | None) -> bool:
    return inst is not None and inst.managed


def _no_instance() -> Check:
    return check(item("instance", "A Managed PostgreSQL instance exists", False, "No instance is registered."))


@contextmanager
def _errors() -> Iterator[None]:
    """The router's own refusals become the companion's refusals with the same status and words."""
    try:
        yield
    except LakebaseError as e:
        raise StepError(e.status, e.message, e.code) from e
    except EngineError as e:
        raise StepError(409, str(e)) from e


def _instance_for(ctx: Ctx) -> instances.Instance:
    inst = _primary()
    if inst is None:
        raise StepError(404, "There is no Managed PostgreSQL instance in this workspace.")
    return inst


def _managed_instance(ctx: Ctx, what: str) -> instances.Instance:
    inst = _instance_for(ctx)
    with _errors():
        instances.require_managed(inst, what)
    return inst


def _audit(ctx: Ctx, action: str, inst: instances.Instance, details: dict[str, Any] | None = None) -> None:
    ctx.audit(action, "lakebase", inst.id, inst.label, details)


def _text(params: dict[str, Any], key: str, label: str, *, required: bool = True, maximum: int = 63) -> str | None:
    value = params.get(key)
    if value is None or value == "":
        if required:
            raise StepError(422, f"{key} is required: {label}.")
        return None
    if not isinstance(value, str) or len(value) > maximum:
        raise StepError(422, f"{key} must be text of at most {maximum} characters.")
    return value.strip()


def _link(action_id: str, label: str, href: str, description: str) -> Action:
    return Action(action_id, label, kind="link", href=href, description=description)


def _age_hours(at: str | None) -> float | None:
    return backrest.age_hours(at)


# ------------------------------------------------------------------------------------------------------------------------------------ instance

def _check_instance() -> Check:
    inst = _primary()
    if inst is None:
        return _no_instance()
    health = _health(inst)
    managed = inst.managed
    running = health["status"] == "ready"
    items = [item("managed", "A managed local instance is set up", managed, "Managed here." if managed else "Points at an external server."),
             item("running", "The instance accepts connections", running, f"Running {health['version']}." if running else health["detail"][:120])]
    return check(*items, needs_input=health["status"] == "unavailable",
                 note="PostgreSQL server programs were not found. Install PostgreSQL, then come back." if health["status"] == "unavailable" else "")


def _start_instance(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(PERM)
    inst = _managed_instance(ctx, "Starting the instance")
    if _ready(inst):
        return ActionResult(ok=True, changed=False, message="Already running.")
    with _errors():
        try:
            inst.engine.start()
        except (EngineError, OSError) as e:
            _audit(ctx, "lakebase.start", inst, {"error": str(e)[:200]})
            raise StepError(503, str(e)) from e
    _audit(ctx, "lakebase.start", inst)
    return ActionResult(ok=True, changed=True, message="The Managed PostgreSQL instance is running.")


def _stop_instance(ctx: Ctx, params: dict[str, Any]) -> None:
    inst = _managed_instance(ctx, "Stopping the instance")
    inst.engine.stop()
    _audit(ctx, "lakebase.stop", inst)


# ------------------------------------------------------------------------------------------------------------------------------------ database

def _user_databases(inst: instances.Instance) -> list[str]:
    own = lbsql.admin_config(inst)["database"]
    rows = lbsql.query(inst, "select datname from pg_database where not datistemplate order by 1")
    return [r["datname"] for r in rows if r["datname"] not in PROTECTED_DATABASES and r["datname"] != own]


def _check_database() -> Check:
    inst = _primary()
    if inst is None:
        return _no_instance()
    if not _ready(inst):
        return check(item("running", "The instance is running", False, "Start the instance first."))
    names = _user_databases(inst)
    return check(item("database", "A database for your own data exists", bool(names), plural(len(names), "database")))


def _create_database(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(PERM)
    name = _text(params, "name", "a database name")
    assert name is not None
    if not lbsql_name_ok(name):
        raise StepError(422, "name must start with a lower-case letter or underscore and use only lower-case letters, digits and underscores (63 characters at most).")
    inst = _instance_for(ctx)
    from psycopg import sql
    with _errors():
        with lbsql.connect(inst) as conn:
            if conn.execute("select 1 from pg_database where datname = %s", (name,)).fetchone():
                return ActionResult(ok=True, changed=False, message=f"Already created: {name}.")
            conn.execute(sql.SQL("create database {}").format(sql.Identifier(name)))
    _audit(ctx, "lakebase.database.create", inst, {"database": name, "owner": None})
    return ActionResult(ok=True, changed=True, message=f"Database {name} is created.", data={"name": name})


def lbsql_name_ok(name: str) -> bool:
    import re
    return bool(re.match(r"^[a-z_][a-z0-9_]{0,62}$", name)) and name not in PROTECTED_DATABASES


def _drop_database(ctx: Ctx, params: dict[str, Any]) -> None:
    name = _text(params, "name", "a database name")
    assert name is not None
    inst = _instance_for(ctx)
    from psycopg import sql
    with _errors():
        with lbsql.connect(inst) as conn:
            if conn.execute("select 1 from pg_database where datname = %s", (name,)).fetchone():
                conn.execute(sql.SQL("drop database {} with (force)").format(sql.Identifier(name)))
    _audit(ctx, "lakebase.database.drop", inst, {"database": name})


# ------------------------------------------------------------------------------------------------------------------------------------ extensions

def _check_extensions() -> Check:
    inst = _primary()
    if inst is None:
        return _no_instance()
    if not _ready(inst):
        return check(item("running", "The instance is running", False, "Start the instance first."))
    rows = lbsql.query(inst, "select extname from pg_extension where extname <> 'plpgsql'")
    return check(item("installed", "An extension is installed in the main database", bool(rows), plural(len(rows), "extension")))


def _install_extension(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(PERM)
    name = _text(params, "name", "an extension name")
    assert name is not None
    if name not in extensions.BY_NAME:
        raise StepError(422, "name must be one of the extensions on the Extensions page: " + ", ".join(extensions.BY_NAME) + ".")
    inst = _instance_for(ctx)
    details = {"extension": name, "database": None, "schema": None}
    with _errors():
        out = extensions.install(inst, None, name, None)
    if not out["created"]:
        return ActionResult(ok=True, changed=False, message=f"Already installed: {name}.")
    _audit(ctx, "lakebase.extension.install", inst, {**details, "created": out["created"]})
    return ActionResult(ok=True, changed=True, message=f"{name} is installed.", data={"created": out["created"]})


def _drop_extension(ctx: Ctx, params: dict[str, Any]) -> None:
    name = _text(params, "name", "an extension name")
    assert name is not None
    inst = _instance_for(ctx)
    with _errors():
        extensions.drop(inst, None, name, name)
    _audit(ctx, "lakebase.extension.drop", inst, {"extension": name, "database": None})


# ------------------------------------------------------------------------------------------------------------------------------------ Data API

def _check_dataapi() -> Check:
    inst = _primary()
    if inst is None:
        return _no_instance()
    if not _managed(inst):
        return check(item("managed", "The instance is managed here", False, "The Data API needs the managed local instance."))
    cfg = dataapi.settings(inst)
    found = tools.find("postgrest") is not None
    schemas = len(cfg["exposed_schemas"])
    return check(item("tool", "PostgREST is installed", found, "Found." if found else "Not installed on this machine."),
                 item("enabled", "The Data API is turned on", bool(cfg["enabled"]), "On." if cfg["enabled"] else "Off."),
                 item("schemas", "At least one schema is served", schemas > 0, plural(schemas, "schema")),
                 needs_input=not found, note="" if found else "Install PostgREST (brew install postgrest), then come back.")


def _enable_dataapi(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(PERM)
    inst = _managed_instance(ctx, "The Data API")
    with _errors():
        out = dataapi.enable(inst)
    if not out["changed"]:
        return ActionResult(ok=True, changed=False, message="Already on.")
    _audit(ctx, "lakebase.dataapi.enable", inst, {"changed": True})
    return ActionResult(ok=True, changed=True, message="The Data API is on.")


def _disable_dataapi(ctx: Ctx, params: dict[str, Any]) -> None:
    inst = _managed_instance(ctx, "The Data API")
    with _errors():
        dataapi.disable(inst)
    _audit(ctx, "lakebase.dataapi.disable", inst, {"changed": True})


def _expose_schemas(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(PERM)
    raw = _text(params, "schemas", "schema names separated by commas", maximum=600)
    assert raw is not None
    names = sorted({s.strip() for s in raw.split(",") if s.strip()})
    if not names:
        raise StepError(422, "schemas must name at least one schema.")
    inst = _managed_instance(ctx, "The Data API")
    current = dataapi.settings(inst)["exposed_schemas"]
    if sorted(current) == names:
        return ActionResult(ok=True, changed=False, message="Already served.")
    with _errors():
        dataapi.apply_settings(inst, {"exposed_schemas": names})
    _audit(ctx, "lakebase.dataapi.settings", inst, {"settings": {"exposed_schemas": names}})
    return ActionResult(ok=True, changed=True, message=f"The Data API now serves {plural(len(names), 'schema')}.")


def _restore_exposed(ctx: Ctx, params: dict[str, Any]) -> None:
    inst = _managed_instance(ctx, "The Data API")
    with _errors():
        dataapi.apply_settings(inst, {"exposed_schemas": []})
    _audit(ctx, "lakebase.dataapi.settings", inst, {"settings": {"exposed_schemas": []}})


# ------------------------------------------------------------------------------------------------------------------------------------ pooler

def _check_pooler() -> Check:
    inst = _primary()
    if inst is None:
        return _no_instance()
    if not _managed(inst):
        return check(item("managed", "The instance is managed here", False, "The endpoint needs the managed local instance."))
    cfg = pooler.settings(inst)
    found = tools.find("pgbouncer") is not None
    active = credentials.counts(inst)["active"]
    return check(item("tool", "PgBouncer is installed", found, "Found." if found else "Not installed on this machine."),
                 item("enabled", "The connection endpoint is turned on", bool(cfg["enabled"]), "On." if cfg["enabled"] else "Off."),
                 item("running", "The endpoint is running", pooler.is_running(inst), "Running." if pooler.is_running(inst) else "Not running."),
                 item("credentials", "A pooled login exists", active > 0, plural(active, "active login")),
                 needs_input=not found, note="" if found else "Install PgBouncer (brew install pgbouncer), then come back.")


def _enable_pooler(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(PERM)
    inst = _managed_instance(ctx, "The connection endpoint")
    if pooler.settings(inst)["enabled"] and pooler.is_running(inst):
        return ActionResult(ok=True, changed=False, message="Already on.")
    with _errors():
        pooler.enable(inst)
    _audit(ctx, "lakebase.pooler.enable", inst)
    return ActionResult(ok=True, changed=True, message="The connection endpoint is on.")


def _disable_pooler(ctx: Ctx, params: dict[str, Any]) -> None:
    inst = _managed_instance(ctx, "The connection endpoint")
    pooler.disable(inst)
    _audit(ctx, "lakebase.pooler.disable", inst)


# ------------------------------------------------------------------------------------------------------------------------------------ backups

def _last_ok_age(inst: instances.Instance) -> float | None:
    last = backrest.last_runs(inst)["ok"]
    return _age_hours(last["finished_at"]) if last else None


def _check_backups() -> Check:
    inst = _primary()
    if inst is None:
        return _no_instance()
    if not _managed(inst):
        return check(item("managed", "The instance is managed here", False, "Backups need the managed local instance."))
    found = tools.find("pgbackrest") is not None
    ready = backrest.stanza_ready(inst)
    age = _last_ok_age(inst) if ready else None
    fresh = age is not None and age <= BACKUP_MAX_AGE_HOURS
    schedule = backrest.settings(inst)["schedule"]["enabled"]
    return check(item("tool", "pgBackRest is installed", found, "Found." if found else "Not installed on this machine."),
                 item("archiving", "WAL archiving is set up", ready, "Set up." if ready else "Not set up yet."),
                 item("recent", "A backup succeeded in the last 30 days", fresh,
                      "No successful backup yet." if age is None else f"Last good backup {int(age // 24)} days ago." if age >= 48 else "Last good backup is recent."),
                 item("schedule", "Backups run on a schedule", bool(schedule), "On." if schedule else "Off."),
                 needs_input=not found, note="" if found else "Install pgBackRest (brew install pgbackrest), then come back.")


def _enable_archiving(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(PERM)
    restart = params.get("restart") is True
    inst = _managed_instance(ctx, "Backups and recovery")
    try:
        out = backrest.enable_archiving(inst, restart=restart)
    except LakebaseError as e:
        _audit(ctx, "lakebase.backup.archiving", inst, {"error": e.message})
        raise StepError(e.status, e.message, e.code) from e
    _audit(ctx, "lakebase.backup.archiving", inst, out)
    if not out["changed"]:
        return ActionResult(ok=True, changed=False, message="Already set up.")
    return ActionResult(ok=True, changed=True, message="WAL archiving is on.", data={"restarted": out["restarted"]})


def _run_backup(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(PERM)
    kind = params.get("type", "full")
    if kind not in backrest.BACKUP_TYPES:
        raise StepError(422, "type must be one of " + ", ".join(backrest.BACKUP_TYPES) + ".")
    inst = _managed_instance(ctx, "Backups and recovery")
    if backrest.running_run(inst):
        return ActionResult(ok=True, changed=False, message="Already running: a backup is in progress.")
    age = _last_ok_age(inst) if backrest.stanza_ready(inst) else None
    if age is not None and age <= RECENT_BACKUP_HOURS:
        return ActionResult(ok=True, changed=False, message="Already done: a backup succeeded in the last day.")
    with _errors():
        row, created = backrest.start_backup(inst, kind, trigger="manual", actor=ctx.username)
    if created:
        _audit(ctx, "lakebase.backup.run", inst, {"type": kind, "run": row["id"]})
    return ActionResult(ok=True, changed=created, message="A backup has started. It is done when the Backups page shows it as ok.", data={"run": row["id"]})


def _test_check(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(PERM)
    inst = _managed_instance(ctx, "Backups and recovery")
    try:
        row = backrest.check(inst, ctx.username)
    except LakebaseError as e:
        return ActionResult(ok=False, changed=False, message=e.message[:300])
    return ActionResult(ok=row["status"] == "ok", changed=False, message="Archiving and the backup repository work." if row["status"] == "ok" else "The check did not pass.")


def _test_verify(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(PERM)
    inst = _managed_instance(ctx, "Backups and recovery")
    try:
        row = backrest.verify(inst, ctx.username)
    except LakebaseError as e:
        return ActionResult(ok=False, changed=False, message=e.message[:300])
    return ActionResult(ok=row["status"] == "ok", changed=False, message="The backup repository passed verification." if row["status"] == "ok" else "Verification did not pass.")


def _check_recovery() -> Check:
    inst = _primary()
    if inst is None:
        return _no_instance()
    if not _managed(inst):
        return check(item("managed", "The instance is managed here", False, "Recovery needs the managed local instance."))
    ready = backrest.stanza_ready(inst)
    horizon = False
    if ready:
        try:
            horizon = backrest.restore_window(inst)["latest"] is not None  # a change reached the archive after a backup: a time can be restored to
        except LakebaseError:
            horizon = False
    ops = backrest.operations(inst, limit=50, offset=0)["items"] if ready else []
    verified = any(o["kind"] in ("check", "verify") and o["status"] == "ok" for o in ops)
    restored = lb_restore.list_jobs(inst, limit=50, offset=0)["items"] if ready else []
    tested = any(j["status"] == "succeeded" for j in restored)
    return check(item("horizon", "WAL has reached the archive (point in time recovery works)", horizon, "Yes." if horizon else "Not yet."),
                 item("verified", "The repository was checked or verified", verified, "Yes." if verified else "Not yet."),
                 item("restored", "A restore into a new instance succeeded", tested, "Yes." if tested else "Not yet."))


# ------------------------------------------------------------------------------------------------------------------------------------ steps

STEPS: tuple[Step, ...] = (
    Step(
        id="lakebase.instance", phase="lakebase", title="Start your Managed PostgreSQL instance",
        why="Use Managed PostgreSQL for app data, vectors and fast lookups. Everything else in this phase needs the instance running.",
        how=("Open Compute, then Managed PostgreSQL.", "Check that PostgreSQL programs are found.", "Press Start on the primary instance.", "Wait until the status says ready."),
        check=_check_instance, where=Where("/compute/postgres"),
        actions=(Action("start", "Start the instance", kind="apply", run=_start_instance, permissions=(PERM,), example={}, undo=_stop_instance,
                        description="Starts the managed PostgreSQL cluster on this machine and creates it the first time."),
                 _link("open", "Open Managed PostgreSQL", "/compute/postgres", "Open the Managed PostgreSQL overview.")),
        permissions=(PERM,), depends_on=("welcome.profile",), goals=GOALS, optional=True,
        docs=(Doc(DOC, "Managed PostgreSQL overview", "overview"),), minutes=3),
    Step(
        id="lakebase.database", phase="lakebase", title="Create a database for your data",
        why="Keep your own data apart from the database the platform itself uses.",
        how=("Open Managed PostgreSQL, then Databases and schemas.", "Press Create database.", "Use lower-case letters, digits and underscores.", "Create a schema in it for your tables."),
        check=_check_database, where=Where("/compute/postgres/databases"),
        actions=(Action("create_database", "Create a database", kind="form", run=_create_database, permissions=(PERM,),
                        fields=(Field("name", "Database name", "text", required=True, default="appdata", help="Lower-case letters, digits and underscores."),),
                        example={"name": "onboarding_example"}, undo=_drop_database,
                        description="Creates an empty database on the managed PostgreSQL instance."),
                 _link("open", "Open databases and schemas", "/compute/postgres/databases", "Create schemas and see sizes.")),
        permissions=(PERM,), depends_on=("lakebase.instance",), goals=GOALS, optional=True,
        docs=(Doc(DOC, "Databases and schemas", "databases-and-schemas"),)),
    Step(
        id="lakebase.extensions", phase="lakebase", title="Install the extensions you need",
        why="Extensions add features such as vectors for AI search, fuzzy text search and query statistics.",
        how=("Open Managed PostgreSQL, then Extensions.", "Pick an extension and read its note.", "Press Install.", "Restart the instance if the page says one is needed."),
        check=_check_extensions, where=Where("/compute/postgres/extensions"),
        actions=(Action("install", "Install an extension", kind="form", run=_install_extension, permissions=(PERM,),
                        fields=(Field("name", "Extension", "select", options=tuple((c.name, c.label) for c in extensions.CATALOGUE), required=True, default="pg_trgm"),),
                        example={"name": "pg_trgm"}, undo=_drop_extension,
                        description="Installs the extension in the instance's main database, with the ones it needs first."),
                 _link("open", "Open extensions", "/compute/postgres/extensions", "Browse every extension the server offers.")),
        permissions=(PERM,), depends_on=("lakebase.instance",), goals=GOALS, optional=True,
        docs=(Doc(DOC, "Extensions", "extensions"),), minutes=3),
    Step(
        id="lakebase.dataapi", phase="lakebase", title="Turn on the Data API",
        why="The Data API serves your tables as a REST service, with the same roles as everywhere else, so apps need no database driver.",
        how=("Open Managed PostgreSQL, then Data API.", "Press Enable.", "Choose the schemas to serve.", "Open the explorer to try a request."),
        check=_check_dataapi, where=Where("/compute/postgres/data-api"),
        actions=(Action("enable", "Turn on the Data API", kind="apply", run=_enable_dataapi, permissions=(PERM,), example={}, undo=_disable_dataapi,
                        description="Starts PostgREST for the instance and keeps it on."),
                 Action("expose", "Choose schemas to serve", kind="form", run=_expose_schemas, permissions=(PERM,), example={"schemas": "public"}, undo=_restore_exposed,
                        fields=(Field("schemas", "Schemas", "text", required=True, default="", help="Names separated by commas. Serve only schemas made for it; a schema other than public keeps the Data API away from everything else."),),
                        description="Sets which schemas the Data API serves."),
                 _link("open", "Open the Data API", "/compute/postgres/data-api", "Set up roles, tables and row security.")),
        permissions=(PERM,), depends_on=("lakebase.instance",), goals=GOALS, optional=True,
        docs=(Doc(DOC, "Data API", "data-api"),), minutes=4),
    Step(
        id="lakebase.pooler", phase="lakebase", title="Add the PgBouncer connection endpoint",
        why="PgBouncer pools connections and requires TLS, so many apps can share the instance safely.",
        how=("Open Managed PostgreSQL, then Connect.", "Press Enable on the endpoint.", "Create a pooled login for each app.", "Copy the connection string from the page."),
        check=_check_pooler, where=Where("/compute/postgres/connect"),
        actions=(Action("enable", "Turn on the endpoint", kind="apply", run=_enable_pooler, permissions=(PERM,), example={}, undo=_disable_pooler,
                        description="Starts PgBouncer on this machine only. Nothing is opened to the network."),
                 _link("open", "Open Connect", "/compute/postgres/connect", "Create logins and read connection strings.")),
        permissions=(PERM,), depends_on=("lakebase.instance",), goals=GOALS, optional=True,
        docs=(Doc(DOC, "Connect and activity", "connect-and-activity"),), minutes=4),
    Step(
        id="lakebase.backups", phase="lakebase", title="Back up Managed PostgreSQL",
        why="Backups and WAL archiving let you bring the database back after a mistake or a lost disk.",
        how=("Open Managed PostgreSQL, then Backups and recovery.", "Press Set up to turn on WAL archiving.", "Choose where backups are kept and a schedule.", "Run a first backup."),
        check=_check_backups, where=Where("/compute/postgres/backups"),
        actions=(Action("archiving", "Turn on WAL archiving", kind="form", run=_enable_archiving, permissions=(PERM,),
                        fields=(Field("restart", "Allow a restart", "toggle", default=False, help="Turning archiving on restarts the instance for a few seconds."),),
                        confirm="Turning on WAL archiving can restart the instance. Connections are dropped for a few seconds.",
                        description="Creates the backup repository and turns on WAL archiving."),
                 Action("run", "Run a backup", kind="apply", run=_run_backup, permissions=(PERM,),
                        description="Starts a full backup in the background. The Backups page shows when it ends."),
                 Action("check", "Test archiving", kind="test", run=_test_check, permissions=(PERM,), writes=False,
                        description="Forces a WAL switch and confirms it reaches the repository."),
                 _link("open", "Open backups and recovery", "/compute/postgres/backups", "Choose the repository, schedule and retention.")),
        permissions=(PERM,), depends_on=("lakebase.instance",), goals=GOALS, optional=True,
        docs=(Doc(DOC, "Backups and recovery", "backups-and-recovery"),), minutes=5),
    Step(
        id="lakebase.recovery", phase="lakebase", title="Prove you can recover Managed PostgreSQL",
        why="A backup you never tried to restore is a guess. Check the repository and restore once into a new instance.",
        how=("Open Backups and recovery.", "Press Verify to read the repository.", "Press Restore, choose a point in time and a new name.", "Open the new instance and look at your data, then delete it."),
        check=_check_recovery, where=Where("/compute/postgres/backups"),
        actions=(Action("verify", "Verify the repository", kind="test", run=_test_verify, permissions=(PERM,), writes=False,
                        description="Reads the backup repository and checks every file against its checksum. It can take a while."),
                 _link("open", "Open backups and recovery", "/compute/postgres/backups", "Start a restore into a new instance.")),
        permissions=(PERM,), depends_on=("lakebase.backups",), goals=GOALS, optional=True,
        docs=(Doc(DOC, "Backups and recovery", "backups-and-recovery"),), minutes=10),
)
