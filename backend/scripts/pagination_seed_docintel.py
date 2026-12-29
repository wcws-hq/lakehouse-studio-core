# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Seed for the Document Intelligence routes of scripts/check_pagination.py: projects, documents, runs, results, review queues and items, evaluation sets and runs,
batches and their items, schemas, taxonomies and policies with versions, training examples, watchers and a document with a long table."""
from app.stores import docintel as store

BASE = "/api/docintel"
N = 28


def seed(ctx) -> None:
    post = ctx.post
    ids: dict[str, str] = {}

    def make(path: str, body: dict, headers=None) -> dict:
        return post(BASE + path, body, headers)

    ctx.seed("docintel projects", lambda i: make("/projects", {"name": f"seed project {i:02d}"}))
    main = make("/projects", {"name": "seed main project"})
    pid = ids["project"] = main["id"]
    ctx.bind.setdefault("project_id", pid)

    schema_body = {"name": "s", "fields": [{"name": "invoice_number", "type": "string", "rules": [{"kind": "key_value", "labels": ["Invoice number"]}]},
                                           {"name": "vendor", "type": "string", "rules": [{"kind": "key_value", "labels": ["Vendor"]}]}]}
    taxonomy_body = {"name": "t", "labels": [{"name": "invoice"}, {"name": "contract"}]}
    policy_body = {"name": "p", "rules": []}
    schema = make("/schemas", {"name": "seed schema main", "project_id": pid, "body": schema_body})
    taxonomy = make("/taxonomies", {"name": "seed taxonomy main", "project_id": pid, "body": taxonomy_body})
    ctx.seed("docintel schemas", lambda i: make("/schemas", {"name": f"seed schema {i:02d}", "project_id": pid, "body": {**schema_body, "name": f"s{i}"}}))
    ctx.seed("docintel taxonomies", lambda i: make("/taxonomies", {"name": f"seed taxonomy {i:02d}", "project_id": pid, "body": {**taxonomy_body, "name": f"t{i}"}}))
    try:
        policy = make("/policies", {"name": "seed policy main", "project_id": pid, "body": policy_body})
        ctx.seed("docintel policies", lambda i: make("/policies", {"name": f"seed policy {i:02d}", "project_id": pid, "body": {**policy_body, "name": f"p{i}"}}))
        ctx.bind.setdefault("config_id", schema["id"])
    except Exception as e:  # noqa: BLE001
        ctx.notes.append(f"docintel policies: {str(e)[:120]}")
        policy = None
    for kind, cfg, body in (("schemas", schema, schema_body), ("taxonomies", taxonomy, taxonomy_body), ("policies", policy, policy_body)):
        if not cfg:
            continue
        def version(i: int, kind=kind, cfg=cfg, body=body):
            if kind == "schemas":
                body = {**body, "fields": [*body["fields"], {"name": f"extra_{i}", "type": "string"}]}
            elif kind == "policies":
                body = {**body, "rules": [{"id": f"r{j}", "when": "true", "then": [{"type": "auto_approve", "params": {}}]} for j in range(i + 1)]}
            elif kind == "taxonomies":
                body = {**body, "labels": [*body["labels"], {"name": f"label{i}"}]}
            return make(f"/{kind}/{cfg['id']}/versions", {"body": body, "changelog": f"seed {i}", "bump": "patch"})
        ctx.seed(f"docintel {kind} versions", version, 9)
        ctx.bind[f"/api/docintel/{kind}/{{config_id}}/versions:config_id"] = cfg["id"]
    ctx.bind.setdefault("config_id", schema["id"])

    # project defaults: rules engine so that processing needs no model
    settings = {**main["settings"], "default_schema": {"id": schema["id"]}, "extract": {**main["settings"]["extract"], "engine": "rules"}}
    r = ctx.client.put(f"{BASE}/projects/{pid}", headers=ctx.OWNER, json={"settings": settings})
    if r.status_code != 200:
        ctx.notes.append(f"docintel project settings: {r.status_code} {r.text[:120]}")

    docs: list[dict] = []

    def upload(i: int) -> None:
        r = ctx.client.post(f"{BASE}/documents", headers=ctx.OWNER, data={"project_id": pid},
                            files={"file": (f"seed{i:02d}.txt", f"Invoice number: A{i}\nVendor: Acme {i}\nunique line {i}\n".encode(), "text/plain")})
        assert r.status_code == 201, r.text[:150]
        docs.append(r.json())

    ctx.seed("docintel documents", upload)

    def process(i: int) -> None:
        r = ctx.client.post(f"{BASE}/process", headers=ctx.OWNER, json={"document_id": docs[i]["id"], "project_id": pid})
        assert r.status_code in (200, 202), r.text[:150]

    ctx.seed("docintel process runs (results rows)", process, min(len(docs), N))

    if docs:
        d0 = docs[0]["id"]
        ctx.bind.setdefault("document_id", d0)
        ctx.seed("docintel extra runs", lambda i: store.create_run(project_id=pid, document_id=docs[i % len(docs)]["id"], kind="extract", status="succeeded", created_by="seed"))

    # a document with a long table
    rows = "\n".join(f"| row {i} | {i * 7} |" for i in range(12))
    md = f"# Table\n\n| name | value |\n| --- | --- |\n{rows}\n"
    for name, data, mime in (("table.md", md, "text/markdown"), ("table.csv", "name,value\n" + "\n".join(f"row {i},{i * 7}" for i in range(12)) + "\n", "text/csv")):
        r = ctx.client.post(f"{BASE}/documents", headers=ctx.OWNER, data={"project_id": pid}, files={"file": (name, data.encode(), mime)})
        if r.status_code != 201:
            continue
        t = ctx.client.get(f"{BASE}/documents/{r.json()['id']}/tables/0", headers=ctx.OWNER)
        if t.status_code == 200 and len(t.json().get("rows", [])) > 3:
            ctx.bind["index"] = "0"
            ctx.bind["document_id"] = r.json()["id"]  # the same document also carries the 10 runs of /documents/{id}/runs
            for _ in range(10):
                store.create_run(project_id=pid, document_id=r.json()["id"], kind="parse", status="succeeded", created_by="seed")
            ids["table_doc"] = r.json()["id"]
            break
    else:
        ctx.notes.append("docintel tables: no document with a table of more than 3 rows could be made")

    # review queues and items
    queues = []
    ctx.seed("docintel queues", lambda i: queues.append(make("/queues", {"name": f"seed queue {i:02d}", "project_id": pid})), N)
    if queues:
        ctx.bind.setdefault("queue_id", queues[0]["id"])
        q = queues[0]["id"]
        prio = ["low", "normal", "high", "urgent"]
        ctx.seed("docintel review items", lambda i: store.create_review_item(queue_id=q, project_id=pid, document_id=docs[i % len(docs)]["id"] if docs else None,
                                                                              priority=prio[i % 4], reason="seed", proposed={}), N)
        ctx.query["/api/docintel/review/items"] = {"project_id": pid}
    ctx.query["/api/docintel/queues"] = {"project_id": pid}
    ctx.query["/api/docintel/runs"] = {"project_id": pid}
    ctx.query["/api/docintel/eval/sets"] = {"project_id": pid}
    ctx.query["/api/docintel/batches"] = {"project_id": pid}

    # training examples
    r = ctx.client.post(f"{BASE}/taxonomies/{taxonomy['id']}/training-examples", headers=ctx.OWNER,
                        json={"items": [{"text": f"training text number {i}", "labels": ["invoice" if i % 2 else "contract"]} for i in range(N)]})
    if r.status_code != 200:
        ctx.notes.append(f"docintel training examples: {r.status_code} {r.text[:120]}")
    ctx.bind["/api/docintel/taxonomies/{config_id}/training-examples:config_id"] = taxonomy["id"]

    # evaluation sets and runs
    sets = []
    ctx.seed("docintel eval sets", lambda i: sets.append(make("/eval/sets", {"name": f"seed eval set {i:02d}", "project_id": pid})), N)
    if sets:
        s = sets[0]["id"]
        ctx.bind.setdefault("set_id", s)
        ctx.seed("docintel eval runs", lambda i: store.create_eval_run(s, pid, f"seed eval run {i:02d}", {}, "seed"), 10)

    # batches and items
    batches = []
    ctx.seed("docintel batches", lambda i: batches.append(store.create_batch(pid, f"seed batch {i:02d}", "succeeded", {"kind": "paths", "paths": []}, {}, 2, None, 3, None, None, False, "seed")), N)
    if batches:
        b = batches[0]["id"]
        ctx.bind.setdefault("batch_id", b)
        store.add_batch_items(b, [f"/seed/file-{i:02d}.pdf" for i in range(12)])

    # watchers: jobs with a file-arrival trigger
    ctx.client.post("/api/catalog/volumes", headers=ctx.OWNER, json={"catalog": "warehouse", "schema_name": "main", "name": "seedvol"})
    for i in range(10):
        ctx.client.post("/api/catalog/volumes/warehouse/main/seedvol/directories", headers=ctx.OWNER, json={"path": f"in{i:02d}"})

    def watcher(i: int) -> None:
        make(f"/projects/{pid}/watchers", {"path": f"warehouse.main.seedvol/in{i:02d}"})

    ctx.seed("docintel watchers", watcher, 10)
