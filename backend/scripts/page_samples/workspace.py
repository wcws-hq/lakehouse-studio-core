# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Local records for workspace, compute and workflow detail pages."""

from app.apps.manager import manager
from app.ingest import models, paths
from app.stores import cloud, compute, dashboards, ingest, jobs, prep, serverless, settings, workspace
from app.workspace_files import blobs


def _upload(owner: str, filename: str, content: bytes) -> int:
    source = models.parse_source("upload", {
        "filename": filename, "stored": [filename], "format": "csv",
        "columns": [{"source": "item", "name": "item"}],
    })
    target = models.parse_target({
        "engine": "duckdb", "schema_name": "main", "table": "sample_items", "mode": "append",
    }, "upload")
    pipeline = ingest.create_pipeline(
        "Sample items", "upload", source, target, schedule=None, next_run_at=None,
        retry=models.parse_retry(None), notify_on_retry=False, run_as=owner, created_by=owner,
    )
    files = paths.pipeline_dir(pipeline["id"]) / "files"
    files.mkdir(parents=True)
    (files / filename).write_bytes(content)
    return pipeline["id"]


def _notebook_run(owner: str, notebook_id: str) -> tuple[int, int]:
    task = {"task_key": "inspect", "type": "notebook", "depends_on": [], "config": {"notebook_id": notebook_id}}
    job = jobs.create_job({
        "name": "Inspect sample items", "description": "", "kind": "job", "owner": owner,
        "tasks": [task], "schedule": None, "tags": {}, "max_concurrent": 1,
    })
    # Cancel before execution so the run has a terminal state without starting a kernel.
    run_id = jobs.create_run(job, "manual", owner, {}, started_by=owner)
    end = jobs.now_ms()
    jobs.update_task(run_id, task["task_key"], status="cancelled", end_time=end)
    jobs.update_run(run_id, status="cancelled", end_time=end)
    return job["id"], run_id


def seed() -> dict[str, list[str]]:
    owner = settings.owner()["username"]
    home = workspace.home_for(owner)
    filename, content = "items.csv", b"item\npencil\nnotebook\n"
    file = workspace.create_file(home, filename, blobs.stage(content, len(content)), owner=owner)
    notebook = workspace.create(home, "Inspect items", "notebook", owner=owner)
    job_id, run_id = _notebook_run(owner, notebook["id"])
    pipeline_id = _upload(owner, filename, content)
    flow = prep.create_flow("Prepare items", "duckdb", {"nodes": [], "edges": []}, owner)
    dashboard = dashboards.create("Sample inventory", owner=owner)
    dashboards.publish(dashboard["id"], credentials="viewer")

    app = manager.create("sample-app", "fastapi_hello", created_by=owner)
    # Only save the unverified connection metadata. No credentials, validation or provisioning.
    connection = cloud.create_connection("sample-cloud", "aws", {"region": "us-east-1"}, {}, owner)
    pool = serverless.create_pool("sample-pool", "local", None, {}, owner)
    warehouse = compute.create_warehouse("Sample warehouse", "duckdb", "Serverless", "Small", 1, 1, 10, owner)

    return {
        "/apps/[id]": [app["id"]],
        "/compute/clouds/[id]": [connection["id"]],
        "/compute/serverless/[id]": [pool["id"]],
        "/dashboards/[id]": [dashboard["id"]],
        "/dashboards/[id]/published": [dashboard["id"]],
        "/embed/dashboards/[id]": [dashboard["id"]],
        "/ingestion/new/[kind]": ["upload"],
        "/ingestion/pipelines/[id]": [str(pipeline_id)],
        "/ingestion/pipelines/[id]/edit": [str(pipeline_id)],
        "/jobs/[id]": [str(job_id)],
        "/jobs/[id]/runs/[runId]": [str(job_id), str(run_id)],
        "/prep/[id]": [str(flow["id"])],
        "/warehouses/[id]": [warehouse["id"]],
        "/workspace/file/[id]": [file["id"]],
        "/workspace/notebook/[id]": [notebook["id"]],
    }
