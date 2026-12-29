// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { Button, Dialog, EmptyState, Field, IconButton, Input, Table, toast, type Column } from "@/components/shell";
import { fmtStamp } from "../api";
import { ConfirmDialog } from "../DropDialog";
import { ErrorBox, Loading, useAsync, useSubmit } from "../ui";
import { uc, type UcModel, type UcStatus } from "./api";

function CreateModelDialog({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const [catalog, setCatalog] = useState("");
  const [schema, setSchema] = useState("");
  const [name, setName] = useState("");
  const [comment, setComment] = useState("");
  const { busy, submit: create } = useSubmit(async () => {
    await uc("/models", { method: "POST", body: JSON.stringify({ catalog_name: catalog.trim(), schema_name: schema.trim(), name: name.trim(), comment: comment.trim() || null }) });
    toast.success(`Registered model ${name.trim()}`);
    onDone();
  });
  return (
    <Dialog title="Register a model" description="A registered model groups versions of a trained model. The schema must already exist." onClose={onClose} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={!catalog.trim() || !schema.trim() || !name.trim()} onClick={create}>Create</Button>
    </>}>
      <div className="flex flex-col gap-3">
        <div className="grid grid-cols-2 gap-3">
          <Field label="Catalog" required><Input autoFocus value={catalog} onChange={(e) => setCatalog(e.target.value)} wrapperClassName="w-full" /></Field>
          <Field label="Schema" required><Input value={schema} onChange={(e) => setSchema(e.target.value)} wrapperClassName="w-full" /></Field>
        </div>
        <Field label="Model name" required><Input value={name} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" /></Field>
        <Field label="Comment"><Input value={comment} onChange={(e) => setComment(e.target.value)} wrapperClassName="w-full" /></Field>
      </div>
    </Dialog>
  );
}

export default function ModelsPanel({ onOpenServer }: { onOpenServer: () => void }) {
  const q = useAsync(async () => {
    const status = await uc<UcStatus>("/status");
    return status.running ? (await uc<{ registered_models: UcModel[] }>("/models")).registered_models : null;
  }, "uc-models");
  const [creating, setCreating] = useState(false);
  const [removing, setRemoving] = useState<UcModel | null>(null);
  if (q.error) return <ErrorBox message={q.error} />;
  if (q.data === undefined) return <Loading />;
  const models = q.data;
  if (models === null) {
    return (
      <EmptyState art="data" title="The Unity Catalog server is not running"
        description="Registered models are stored by the Unity Catalog server. Start the server to list, register and delete models."
        action={<Button variant="primary" onClick={onOpenServer}>Open the server tab</Button>} />
    );
  }

  const columns: Column<UcModel>[] = [
    { key: "name", header: "Name", width: "34%", cell: (m) => <span title={m.name}>{m.name}</span> },
    { key: "where", header: "Schema", width: "26%", cell: (m) => `${m.catalog_name}.${m.schema_name}` },
    { key: "comment", header: "Comment", cell: (m) => <span className="text-[var(--muted)]" title={m.comment ?? undefined}>{m.comment ?? ""}</span> },
    { key: "created", header: "Created at", width: "20%", cell: (m) => (m.created_at ? fmtStamp(new Date(m.created_at).toISOString()) : "") },
    { key: "del", header: "", width: "48px", align: "right", cell: (m) => <IconButton label={`Delete ${m.name}`} icon={<Trash2 />} onClick={() => setRemoving(m)} /> },
  ];
  return (
    <div>
      <div className="mb-3 flex items-center">
        <span className="text-[var(--muted)]">{models.length} registered model{models.length === 1 ? "" : "s"}</span>
        <Button className="ml-auto" variant="primary" icon={<Plus />} onClick={() => setCreating(true)}>Register model</Button>
      </div>
      <Table columns={columns} rows={models} rowKey={(m) => m.full_name}
        empty={<EmptyState art="data" title="No registered models" description="Registered models are stored by the Unity Catalog server and can be read by any MLflow client that supports Unity Catalog." />} />
      {creating && <CreateModelDialog onClose={() => setCreating(false)} onDone={() => { setCreating(false); q.reload(); }} />}
      {removing && (
        <ConfirmDialog title={`Delete model ${removing.name}`} onClose={() => setRemoving(null)}
          message={<>This permanently deletes the registered model <span className="mono">{removing.full_name}</span> and all of its versions.</>}
          run={async () => { await uc(`/models/${encodeURIComponent(removing.full_name)}`, { method: "DELETE" }); toast.success(`Deleted model ${removing.name}`); }}
          onDone={() => { setRemoving(null); q.reload(); }} />
      )}
    </div>
  );
}
