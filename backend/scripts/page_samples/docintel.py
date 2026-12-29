# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Seed the document pages with one locally processed and evaluated invoice."""
import time

from app.docintel import models, service


def seed() -> dict[str, list[str]]:
    project = service.create_project(models.ProjectIn(name="Invoice processing", settings=models.ProjectSettings(write_results=False)))
    pid = project.id
    queue = service.create_queue(models.QueueIn(project_id=pid, name="Invoice review"))
    schema = service.create_config("schema", models.ConfigIn(project_id=pid, name="Invoice fields", body={
        "name": "invoice_fields",
        "fields": [{"name": "invoice_number", "type": "string", "rules": [{"kind": "key_value", "labels": ["Invoice number"]}]}],
    }))
    taxonomy = service.create_config("taxonomy", models.ConfigIn(project_id=pid, name="Document types", body={
        "name": "document_types", "labels": [{"name": "invoice"}, {"name": "receipt"}],
    }))
    policy = service.create_config("policy", models.ConfigIn(project_id=pid, name="Check invoices", body={
        "name": "check_invoices",
        "rules": [{"id": "verify", "when": "true", "then": [{"type": "flag_review", "params": {"reason": "Verify the invoice number"}}]}],
    }))
    schema_ref = models.ConfigRef(id=schema.id)
    service.update_project(pid, settings=models.ProjectSettings(
        write_results=False, default_schema=schema_ref, extract=models.ExtractOptions(engine="rules"),
        default_policy=models.ConfigRef(id=policy.id), default_queue=queue.id,
    ))
    doc = service.run_sync(service.add_document(pid, filename="invoice.txt", data=b"Invoice number: A123\n"))
    batch = service.run_sync(service.start_batch(models.BatchIn(
        project_id=pid, name="Incoming invoices", source=models.BatchSource(kind="documents", document_ids=[doc.id]),
    )))
    evaluation = service.create_eval_set(models.EvalSetIn(
        project_id=pid, name="Invoice examples", schema_ref=schema_ref,
        examples=[models.EvalExample(document_id=doc.id, expected_fields={"invoice_number": "A123"})],
    ))
    run = service.run_sync(service.run_evaluation(evaluation.id, models.EvalRunIn(log_to_mlflow=False)))
    deadline = time.monotonic() + 30
    while batch.status in ("queued", "running") or run.status in ("queued", "running"):
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Invoice batch: {batch.status}, evaluation: {run.status}")
        time.sleep(0.05)
        batch = service.get_batch(batch.id)
        run = service.get_eval_run(run.id)
    if batch.status != "succeeded" or batch.counts.get("failed") or run.status != "succeeded" or run.progress.get("errored"):
        raise RuntimeError(f"Invoice batch: {batch.counts} {batch.error}, evaluation: {run.progress} {run.error}")

    root = "/docintel/[project]"
    routes = {root: [pid], f"{root}/settings": [pid]}
    for section, param, value in (
        ("batches", "batch", batch.id), ("documents", "doc", doc.id), ("evaluation", "set", evaluation.id),
        ("policies", "id", policy.id), ("review", "queue", queue.id), ("schemas", "id", schema.id), ("taxonomies", "id", taxonomy.id),
    ):
        routes[f"{root}/{section}"] = [pid]
        routes[f"{root}/{section}/[{param}]"] = [pid, value]
    routes[f"{root}/evaluation/[set]/runs/[run]"] = [pid, evaluation.id, run.id]
    return routes
