# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Setup companion, phase 5 (data): tables, uploads, ingestion, cloud accounts, volumes, external locations, Visual Data Prep and dbt.

Checks read stores and project files only. They never run dbt, a pipeline, a cloud call or SQL on user data.
Actions call the same store and service functions the feature's routers call."""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from app.auth import permissions as perms
from app.auth import rbac
from app.cloud import providers
from app.engines import EngineError, engine_names, get_engine
from app.ingest import capabilities
from app.ingest.errors import Conflict as IngestConflict
from app.ingest.errors import IngestError
from app.ingest.errors import NotFound as IngestNotFound
from app.onboarding.model import Action, ActionResult, Check, Ctx, Doc, Field, Step, StepError, Where, check, item, plural
from app.paths import dbt_dir
from app.stores import catalog as catalog_store
from app.stores import cloud as cloud_store
from app.stores import ingest as ingest_store
from app.stores import jobs as jobs_store
from app.stores import prep as prep_store

_WRITE = ("catalog.write",)
_INGEST_DOC = Doc("ingestion", "Sources and targets", "sources-and-targets")


# ---------------------------------------------------------------------------------------------------------------------------------- helpers


def _text(params: dict[str, Any], key: str, label: str, *, default: str | None = None, max_len: int = 120) -> str:
    raw = params.get(key)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        if default is None:
            raise StepError(422, f"{label} is required")
        raw = default
    if not isinstance(raw, str):
        raise StepError(422, f"{label} must be text")
    raw = raw.strip()
    if not raw or len(raw) > max_len:
        raise StepError(422, f"{label} must be 1 to {max_len} characters")
    return raw


def _pid_alive(path) -> bool:
    import os
    try:
        pid = int(path.read_text().splitlines()[0].strip())
        os.kill(pid, 0)
    except (OSError, ValueError, IndexError):
        return False
    return True


def _table_count() -> int:
    """Tables and views in the default engine's catalog (Delta tables are registered views there). Metadata only, no user data."""
    res = get_engine("duckdb").execute(
        "select count(*) from information_schema.tables where table_catalog not in ('system','temp') and table_schema not in ('information_schema','pg_catalog')", 1)
    return int(res.rows[0][0])


def _pipelines(kind: str | None = None) -> list[dict[str, Any]]:
    rows = ingest_store.list_pipelines()
    return [p for p in rows if kind is None or p["kind"] == kind]


def _succeeded(rows: list[dict[str, Any]]) -> int:
    last = ingest_store.last_runs()
    return sum(1 for p in rows if (last.get(p["id"]) or {}).get("status") == "success")


def _kind_check(kind: str, noun: str, *, needs_outside: bool = False) -> Check:
    rows = _pipelines(kind)
    ran = _succeeded(rows)
    return check(
        item("saved", f"A {noun} pipeline is saved", bool(rows), plural(len(rows), "pipeline") if rows else "None yet"),
        item("ran", "A run finished successfully", ran > 0, plural(ran, "pipeline") + " loaded" if ran else "No successful run yet"),
        needs_input=needs_outside and not rows,
    )


def _failure(e: HTTPException) -> StepError:
    return StepError(e.status_code, str(e.detail))


# ---------------------------------------------------------------------------------------------------------------------------------- tables and uploads


def _check_tables() -> Check:
    n = _table_count()
    return check(item("tables", "The catalog has a table", n > 0, plural(n, "table or view", "tables and views") if n else "No tables yet"))


def _check_upload() -> Check:
    rows = _pipelines("upload")
    ran = _succeeded(rows)
    return check(item("upload", "A table was created from an uploaded file", ran > 0, plural(ran, "upload") if ran else "No upload yet"))


# ---------------------------------------------------------------------------------------------------------------------------------- ingestion


def _check_pipeline() -> Check:
    rows = _pipelines()
    ran = _succeeded(rows)
    return check(
        item("saved", "A pipeline is saved", bool(rows), plural(len(rows), "pipeline") if rows else "None yet"),
        item("ran", "A pipeline ran successfully", ran > 0, plural(ran, "pipeline") + " loaded" if ran else "No successful run yet"),
    )


def _run_pipeline(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("catalog.write")
    raw = params.get("pipeline_id")
    if raw is not None and (isinstance(raw, bool) or not isinstance(raw, int)):
        raise StepError(422, "Pipeline must be a whole number")
    rows = [p for p in _pipelines() if rbac.can_object(ctx.pid, ingest_store.OBJECT_KIND, str(p["id"]), "CAN_RUN")]  # only a pipeline the person may run
    if raw is None:
        last = ingest_store.last_runs()
        target = next((p for p in rows if p["id"] not in last), None)
        if target is None:
            return ActionResult(changed=False, message="Already done: every pipeline you can run has run at least once.")
    else:
        target = next((p for p in rows if p["id"] == raw), None)
        if target is None:
            if ingest_store.exists(str(raw)) and rbac.can_object(ctx.pid, ingest_store.OBJECT_KIND, str(raw), "CAN_VIEW"):
                raise StepError(403, "You can see that pipeline but cannot run it. It needs CAN_RUN on it.", "forbidden")
            raise StepError(404, "That pipeline does not exist")
    from app.ingest import runner  # local: loads dlt
    try:
        run = runner.start(target["id"], "manual")
    except IngestConflict:
        return ActionResult(changed=False, message="Already running.")
    except (IngestError, IngestNotFound) as e:
        raise StepError(400, str(e)) from e
    ctx.audit("ingestion.run", "pipeline", str(target["id"]), target["name"], {"trigger": "onboarding"})
    return ActionResult(message=f"Started {target['name']}. Open the pipeline to watch the run.", data={"run_id": run["id"]})


def _check_schedule() -> Check:
    rows = _pipelines()
    on = [p for p in rows if p["schedule"] and p["schedule"].get("enabled", True)]
    return check(item("schedule", "A pipeline runs on a schedule", bool(on), plural(len(on), "scheduled pipeline") if on else "No schedule yet"))


def _check_capabilities() -> Check:
    caps = capabilities.all_capabilities()
    dialects = [d["label"] for d in caps["dialects"] if d["available"]]
    clouds = [c["label"] for c in caps["cloud_providers"] if c["available"]]
    return check(item("dialects", "At least one database type can be ingested", bool(dialects), ", ".join(dialects)[:120] or "None available"),
                 item("clouds", "At least one cloud storage type can be read", bool(clouds), ", ".join(clouds)[:120] or "None available"))


# ---------------------------------------------------------------------------------------------------------------------------------- cloud accounts


def _cloud_accounts() -> list[dict[str, Any]]:
    return [c for c in cloud_store.list_connections() if c["provider"] != "custom"]


def _check_cloud_accounts() -> Check:
    accounts = _cloud_accounts()
    valid = [c for c in accounts if c["status"] == "valid"]
    labels = ", ".join(sorted({providers.info(c["provider"]).label for c in accounts}))[:100]
    return check(
        item("account", "A cloud account is connected", bool(accounts), labels or "None yet"),
        item("valid", "Its credentials were verified", bool(valid), plural(len(valid), "account") + " verified" if valid else "Not verified yet"),
        needs_input=not accounts,
        note="Cloud credentials come from your cloud provider. They are never faked." if not accounts else "",
    )


def _test_cloud(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("engines.manage")
    wanted = _text(params, "connection", "Connection").lower()
    conn = next((c for c in _cloud_accounts() if wanted in (c["id"].lower(), c["name"].lower())), None)
    if conn is None:
        raise StepError(404, "No cloud account has that name")
    from app.routers import clouds as clouds_router  # local: the router holds the validator
    values = {**conn["config"], **cloud_store.secret_values(conn["id"])}
    v = clouds_router._run_validation(conn["provider"], values, ctx.principal)
    ctx.audit("connection.validate", "connection", conn["id"], conn["name"], {"ok": v.ok}, outcome="success" if v.ok else "failed")
    return ActionResult(ok=bool(v.ok), changed=False, message=(f"The credentials work. {v.detail}" if v.ok else f"The credentials were rejected: {v.detail}")[:300])


# ---------------------------------------------------------------------------------------------------------------------------------- volumes and external locations


def _volume_count() -> int:
    return sum(len(catalog_store.volumes_of(name)) for name in engine_names() if name != "uc")


def _check_volumes() -> Check:
    n = _volume_count()
    return check(item("volume", "A volume exists", n > 0, plural(n, "volume") if n else "None yet"))


def _default_catalog() -> str:
    res = get_engine("duckdb").execute("select catalog_name from information_schema.schemata where schema_name = 'main' and catalog_name not in ('system','temp') limit 1", 1)
    if not res.rows:
        raise StepError(409, "No catalog with a main schema was found. Create a catalog first.")
    return str(res.rows[0][0])


def _create_volume(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("catalog.write")
    from app.routers import catalog as catalog_router  # local: the router holds the guards and the file layout
    name = _text(params, "name", "Volume name", default="landing_files", max_len=100)
    schema = _text(params, "schema", "Schema", default="main", max_len=100)
    try:
        catalog = _text(params, "catalog", "Catalog", default=None) if params.get("catalog") else _default_catalog()
    except EngineError as e:
        raise StepError(400, str(e)) from e
    if catalog_store.volume_exists("duckdb", catalog, schema, name):
        return ActionResult(changed=False, message=f"Already there: volume {catalog}.{schema}.{name} exists.")
    try:
        out = catalog_router.volume_create(catalog_router.NewVolume(catalog=catalog, schema_name=schema, name=name), engine="duckdb", p=ctx.principal)
    except HTTPException as e:
        raise _failure(e) from e
    ctx.audit("onboarding.volume.create", "volume", out["fqn"], out["fqn"])
    return ActionResult(message=f"Created the volume {out['fqn']}. Upload files to it from the catalog or Data Ingestion.", data={"fqn": out["fqn"]})


def _undo_volume(ctx: Ctx, params: dict[str, Any]) -> None:
    ctx.require("catalog.write")
    from app.routers import catalog as catalog_router
    name = _text(params, "name", "Volume name", default="landing_files", max_len=100)
    schema = _text(params, "schema", "Schema", default="main", max_len=100)
    catalog = _text(params, "catalog", "Catalog", default=None) if params.get("catalog") else _default_catalog()
    if catalog_store.volume_exists("duckdb", catalog, schema, name):
        catalog_router.volume_drop(catalog, schema, name, engine="duckdb", p=ctx.principal)


def _check_external_locations() -> Check:
    from app.lake import uc_client, uc_server
    running = _pid_alive(uc_server.target().pid_path)
    if not running:
        return check(item("server", "The Unity Catalog server is running", False, "Start it first (Compute step)"), needs_input=True,
                     note="External locations live in the Unity Catalog server and need a storage credential.")
    # Loopback call to this machine's own sidecar, short timeout. A failure is shown as "could not verify".
    locations = uc_client.request("GET", "external-locations", timeout=1.5).get("external_locations") or []
    return check(item("server", "The Unity Catalog server is running", True, "Running"),
                 item("location", "An external location is registered", bool(locations), plural(len(locations), "location") if locations else "None yet"),
                 needs_input=not locations, note="Adding a location needs a storage credential from your cloud." if not locations else "")


# ---------------------------------------------------------------------------------------------------------------------------------- Visual Data Prep


def _check_prep() -> Check:
    flows = prep_store.list_flows()
    built = [f for f in flows if f["node_count"] > 0]
    ran = [f for f in flows if (f["last_run"] or {}).get("status") == "success"]
    return check(
        item("flow", "A flow with steps is saved", bool(built), plural(len(built), "flow") if built else "None yet"),
        item("ran", "A flow ran and saved its output", bool(ran), plural(len(ran), "flow") + " ran" if ran else "No successful run yet"),
    )


# ---------------------------------------------------------------------------------------------------------------------------------- dbt


def _check_dbt_project() -> Check:
    root = dbt_dir()
    has_project = (root / "dbt_project.yml").is_file()
    models = len(list((root / "models").rglob("*.sql"))) if (root / "models").is_dir() else 0
    seeds = len(list((root / "seeds").rglob("*.csv"))) if (root / "seeds").is_dir() else 0
    return check(
        item("project", "A dbt project is present", has_project, "dbt_project.yml found" if has_project else "No dbt_project.yml in the project folder"),
        item("content", "It has models or seeds", models + seeds > 0, f"{plural(models, 'model')}, {plural(seeds, 'seed')}"),
    )


def _check_dbt_run() -> Check:
    runs = jobs_store.list_dbt_runs(100)
    ok = [r for r in runs if r["status"] == "success"]
    tested = [r for r in ok if r["command"] in ("test", "build")]
    return check(
        item("run", "A dbt run succeeded", bool(ok), plural(len(ok), "successful run") if ok else "No successful run yet"),
        item("test", "dbt tests ran and passed", bool(tested), plural(len(tested), "passing test run") if tested else "No passing test run yet"),
    )


# ---------------------------------------------------------------------------------------------------------------------------------- the steps

_GOAL_ETL = ("etl",)

STEPS: tuple[Step, ...] = (
    Step(
        id="data.tables", phase="data", title="Get your first table",
        why="Everything else needs data to work with. A table can come from sample data, an upload, a pipeline or a SQL statement.",
        how=("Open the Catalog and look for your tables.", "If it is empty, load sample data or upload a file.", "Or run create table as select in the SQL editor.", "Come back here: the check turns green by itself."),
        check=_check_tables, where=Where("/catalog", "nav:/catalog"),
        actions=(Action("catalog", "Open the catalog", "link", href="/catalog", description="Browse tables, views and volumes."),
                 Action("upload", "Upload a file", "link", href="/ingestion/new/upload", description="Create a table from a CSV, JSON, Parquet or Excel file.")),
        permissions=_WRITE, docs=(Doc("catalog", "Browsing the catalog", "browsing-the-catalog"),), learn=("explore-catalog",), minutes=3,
    ),
    Step(
        id="data.upload", phase="data", title="Create a table from a file",
        why="Uploading a CSV, JSON, Parquet or Excel file is the fastest way to get your own data in. The upload is saved as a pipeline you can run again.",
        how=("Open Data Ingestion.", "Press New, then Upload files.", "Choose the file and check the column types.", "Name the target table and press Load."),
        check=_check_upload, where=Where("/ingestion/new/upload", "nav:/ingestion"),
        actions=(Action("upload", "Upload a file", "link", href="/ingestion/new/upload", description="Opens the upload wizard."),),
        permissions=_WRITE, docs=(_INGEST_DOC,), minutes=3,
    ),
    Step(
        id="data.volumes", phase="data", title="Create a volume for files",
        why="A volume is managed file storage inside a schema. Use it for documents, images and any file that is not a table.",
        how=("Open the Catalog.", "Choose a schema and press Create, then Volume.", "Name it and save.", "Upload files into it from the volume page."),
        check=_check_volumes, where=Where("/catalog", "nav:/catalog"),
        actions=(Action("create", "Create a starter volume", "form", _create_volume, _WRITE,
                        fields=(Field("name", "Volume name", "text", required=True, default="landing_files"), Field("schema", "Schema", "text", default="main"),
                                Field("catalog", "Catalog", "text", help="Leave empty to use the default catalog.")),
                        description="Creates an empty volume in the default catalog.", example={"name": "landing_files"}, undo=_undo_volume),
                 Action("upload", "Upload files to a volume", "link", href="/ingestion/new/volume", description="Opens the volume upload page.")),
        permissions=_WRITE, docs=(Doc("catalog", "Volumes", "volumes"),), minutes=2,
    ),
    Step(
        id="data.pipeline", phase="data", title="Save and run a pipeline",
        why="A pipeline loads data from a file, folder, database, API or cloud bucket into a table, again and again. A first run proves it works.",
        how=("Open Data Ingestion.", "Press New pipeline and pick a source.", "Choose the target engine, schema and table.", "Save it and press Run now. Read the result."),
        check=_check_pipeline, where=Where("/ingestion", "nav:/ingestion"),
        actions=(Action("run", "Run a pipeline that never ran", "form", _run_pipeline, _WRITE,
                        fields=(Field("pipeline_id", "Pipeline number", "number", help="Leave empty to run the first pipeline that has never run."),),
                        description="Starts one pipeline in the background."),
                 Action("open", "Open Data Ingestion", "link", href="/ingestion", description="Create and run pipelines.")),
        permissions=_WRITE, goals=_GOAL_ETL, docs=(_INGEST_DOC,), minutes=5,
    ),
    Step(
        id="data.schedule", phase="data", title="Put a pipeline on a schedule",
        why="A schedule keeps tables fresh without anyone pressing Run. Failed runs retry on their own.",
        how=("Open a pipeline.", "Press Edit.", "Turn on the schedule and choose how often.", "Save and check that the next run time shows."),
        check=_check_schedule, where=Where("/ingestion/pipelines", "nav:/ingestion"),
        actions=(Action("open", "Open pipelines", "link", href="/ingestion/pipelines", description="Edit a pipeline to add a schedule."),),
        permissions=_WRITE, depends_on=("data.pipeline",), goals=_GOAL_ETL, optional=True, docs=(Doc("ingestion", "Schedule", "schedule"),), minutes=2,
    ),
    Step(
        id="data.connectors", phase="data", title="See which connectors are available",
        why="Database and cloud storage sources need Python packages. This shows which ones are installed so you do not plan around one that is missing.",
        how=("Read the list below.", "Install any missing package with uv add, for example uv add pymysql.", "Restart the platform after installing.", "Open Data Ingestion to confirm the source shows as available."),
        check=_check_capabilities, where=Where("/ingestion", "nav:/ingestion"),
        actions=(Action("open", "Open Data Ingestion", "link", href="/ingestion", description="Sources that cannot run are shown with the reason."),),
        permissions=_WRITE, goals=_GOAL_ETL, optional=True, docs=(_INGEST_DOC,), minutes=2,
    ),
    Step(
        id="data.database_source", phase="data", title="Ingest from a database",
        why="Pull tables from PostgreSQL, MySQL or SQLite into the lakehouse. Merge mode keeps them in step with the source.",
        how=("Open Data Ingestion and press New pipeline, Database.", "Enter the connection and press Test.", "Pick the tables and, for merge, their key columns.", "Save and run it."),
        check=lambda: _kind_check("database", "database", needs_outside=True), where=Where("/ingestion/new/database", "nav:/ingestion"),
        actions=(Action("open", "New database pipeline", "link", href="/ingestion/new/database", description="Needs your database address and a login."),),
        permissions=_WRITE, goals=_GOAL_ETL, optional=True, external=True, docs=(_INGEST_DOC,), minutes=5,
    ),
    Step(
        id="data.rest_source", phase="data", title="Ingest from a REST API",
        why="Load JSON from a web API on a schedule. Paging and incremental loading are supported.",
        how=("Open Data Ingestion and press New pipeline, REST API.", "Enter the URL and any key, then press Test.", "Choose the data path and the target table.", "Save and run it."),
        check=lambda: _kind_check("rest", "REST API", needs_outside=True), where=Where("/ingestion/new/rest", "nav:/ingestion"),
        actions=(Action("open", "New REST pipeline", "link", href="/ingestion/new/rest", description="Needs the API address and, usually, a key."),),
        permissions=_WRITE, goals=_GOAL_ETL, optional=True, external=True, docs=(_INGEST_DOC,), minutes=5,
    ),
    Step(
        id="data.folder_source", phase="data", title="Watch a folder for new files",
        why="A folder pipeline loads every new file that appears in a folder on this machine, so drops from other systems arrive without clicks.",
        how=("Open Data Ingestion and press New pipeline, Folder.", "Enter the folder path and the file pattern.", "Preview the files it finds.", "Save, run it and add a schedule."),
        check=lambda: _kind_check("folder", "folder"), where=Where("/ingestion/new/folder", "nav:/ingestion"),
        actions=(Action("open", "New folder pipeline", "link", href="/ingestion/new/folder", description="Watches a folder on this machine."),),
        permissions=_WRITE, goals=_GOAL_ETL, optional=True, docs=(_INGEST_DOC,), minutes=4,
    ),
    Step(
        id="data.cloud_storage", phase="data", title="Ingest from cloud storage",
        why="Load files from Amazon S3, Google Cloud Storage or Azure Blob Storage. New files are picked up on each run.",
        how=("Open Data Ingestion and press New pipeline, Cloud storage.", "Enter the bucket path and the access keys.", "Preview the files it finds.", "Save and run it."),
        check=lambda: _kind_check("cloud", "cloud storage", needs_outside=True), where=Where("/ingestion/new/cloud", "nav:/ingestion"),
        actions=(Action("open", "New cloud storage pipeline", "link", href="/ingestion/new/cloud", description="Needs a bucket and its access keys."),),
        permissions=_WRITE, goals=_GOAL_ETL, optional=True, external=True, docs=(_INGEST_DOC,), minutes=5,
    ),
    Step(
        id="data.cloud_accounts", phase="data", title="Connect a cloud account",
        why="Cloud accounts let the platform start machines and use cloud compute. Credentials are stored encrypted and checked with a real read-only call.",
        how=("Open Compute, Cloud.", "Press Add connection and choose your provider.", "Paste the credentials and press Test credentials.", "Save. Repeat for each provider you use."),
        check=_check_cloud_accounts, where=Where("/compute/clouds", "nav:/compute/clouds"),
        actions=(Action("test", "Test a saved account", "test", _test_cloud, ("engines.manage",),
                        fields=(Field("connection", "Connection name", "text", required=True),),
                        description="Calls the provider with the saved credentials. Nothing is changed and the credentials are never shown.", external=True, writes=False),
                 Action("open", "Open Cloud", "link", href="/compute/clouds", description="Add AWS, Google Cloud, Azure, DigitalOcean, Hetzner, Linode or Vultr.")),
        permissions=("engines.manage",), optional=True, external=True, minutes=5,
    ),
    Step(
        id="data.external_locations", phase="data", title="Register an external location",
        why="An external location points the Unity Catalog server at storage you already have, with a credential that controls access.",
        how=("Start the Unity Catalog server under Compute.", "There is no screen for storage credentials and external locations yet: an administrator creates them with the Unity Catalog REST API of this workspace, "
             "POST /api/uc/credentials and then POST /api/uc/external-locations (workspace administrators only).", "Test that tables can be created there."),
        check=_check_external_locations, where=Where("/catalog/uc", "nav:/catalog"),
        actions=(Action("open", "Open Unity Catalog", "link", href="/catalog/uc", description="Start or stop the server. Credentials and external locations use the REST API (administrators only)."),),
        permissions=("admin.manage",), optional=True, external=True, docs=(Doc("catalog", "Unity Catalog (OSS)", "unity-catalog-oss"),), minutes=5,
    ),
    Step(
        id="data.prep", phase="data", title="Build a Visual Data Prep flow",
        why="Visual Data Prep lets you clean and join tables by drawing steps, then saves the result as a table or exports it to dbt.",
        how=("Open Visual Data Prep and press New flow.", "Add a source table and a few steps.", "Save the flow.", "Run it so the output table is created."),
        check=_check_prep, where=Where("/prep", "nav:/prep"),
        actions=(Action("open", "Open Visual Data Prep", "link", href="/prep", description="Create and run flows."),),
        permissions=("sql.execute", "catalog.write"), goals=_GOAL_ETL, optional=True, docs=(_INGEST_DOC,), minutes=6,
    ),
    Step(
        id="data.dbt_project", phase="data", title="Check your dbt project",
        why="dbt turns SQL files into tested, documented tables. The platform ships a project folder per environment.",
        how=("Open dbt Project.", "Check that the project name and counts show.", "Add models or seeds in the project folder if it is empty.", "Press Dry run to compile it."),
        check=_check_dbt_project, where=Where("/dbt", "nav:/dbt"),
        actions=(Action("open", "Open dbt Project", "link", href="/dbt", description="Explore models, seeds, tests and lineage."),),
        permissions=("code.execute",), goals=_GOAL_ETL, docs=(Doc("dbt", "Where the project lives", "where-the-project-lives"),), learn=("dbt-basics",), minutes=3,
    ),
    Step(
        id="data.dbt_run", phase="data", title="Run dbt once",
        why="A first successful build proves the profile, the warehouse and your models work together. It also fills the catalog with dbt tables and test results.",
        how=("Open dbt Project.", "Press Run to build everything.", "Open the Runs tab and read the result.", "Fix any failed model or test, then run again."),
        check=_check_dbt_run, where=Where("/dbt", "nav:/dbt"),
        actions=(Action("open", "Open dbt Project", "link", href="/dbt", description="dbt runs project code on the server, so it needs the code run permission."),),
        permissions=("code.execute",), depends_on=("data.dbt_project",), goals=_GOAL_ETL, docs=(Doc("dbt", "Commands and options", "commands-and-options"),), learn=("dbt-basics",), minutes=5,
    ),
)

assert all(a.permissions == () or all(p in perms.PERMISSIONS for p in a.permissions) for s in STEPS for a in s.actions)
