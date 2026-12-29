// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { KeyRound, Plus, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { formatDate } from "@/components/workspace/ui";
import { Badge, Button, Dialog, EmptyState, Field, IconButton, IconTile, Input, Select, Table, toast, type Column } from "@/components/shell";
import { ConfirmDialog, useFeatureStoreBlock } from "../ui";
import { FEATURE_NAME_RE, NAME_RULE_HINT, type Entity } from "./shared";

export function CreateEntityDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (e: Entity) => void }) {
  const [name, setName] = useState("");
  const [joinKey, setJoinKey] = useState("");
  const [valueType, setValueType] = useState<"INT64" | "STRING">("INT64");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);
  const nameBad = name !== "" && !FEATURE_NAME_RE.test(name.trim());
  const keyBad = joinKey !== "" && !FEATURE_NAME_RE.test(joinKey.trim());

  async function submit() {
    setBusy(true);
    try {
      const e = await api<Entity>("/api/features/entities", { method: "POST", body: JSON.stringify({ name: name.trim(), join_key: joinKey.trim(), value_type: valueType, description: description.trim() || null }) });
      toast.success("Entity created");
      onCreated(e);
    } catch (err) { toast.error(err); setBusy(false); }
  }

  return (
    <Dialog title="Create entity" description="An entity is the thing features describe, such as a customer, and defines the key used to look features up." onClose={() => { if (!busy) onClose(); }}
      footer={<>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" onClick={submit} loading={busy} disabled={!name.trim() || !joinKey.trim() || nameBad || keyBad}>{busy ? "Applying, this takes a few seconds" : "Create"}</Button>
      </>}>
      <div className="space-y-3 pb-2">
        <Field label="Name" hint={NAME_RULE_HINT} error={nameBad ? NAME_RULE_HINT : undefined}>
          <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="order_customer" autoFocus maxLength={63} invalid={nameBad} wrapperClassName="w-full" />
        </Field>
        <Field label="Join key" hint="The column name used to look features up, for example customer_id" error={keyBad ? NAME_RULE_HINT : undefined}>
          <Input value={joinKey} onChange={(e) => setJoinKey(e.target.value)} placeholder="customer_id" maxLength={63} invalid={keyBad} wrapperClassName="w-full" />
        </Field>
        <Field label="Value type">
          <Select value={valueType} onChange={setValueType} className="w-full" options={[{ value: "INT64", label: "INT64" }, { value: "STRING", label: "STRING" }]} />
        </Field>
        <Field label="Description">
          <Input value={description} onChange={(e) => setDescription(e.target.value)} maxLength={500} wrapperClassName="w-full" />
        </Field>
      </div>
    </Dialog>
  );
}

export function EntitiesTab({ entities, reload }: { entities: Entity[]; reload: () => void }) {
  const [creating, setCreating] = useState(false);
  const blocked = useFeatureStoreBlock(); // creating and deleting an entity re-apply the Feast repository: refused (403) without code.execute and catalog.write, and to a read-only role
  const canChange = blocked === undefined;
  const [deleting, setDeleting] = useState<Entity | null>(null);
  const columns: Column<Entity>[] = [
    {
      key: "name", header: "Name",
      cell: (e) => (
        <span className="flex min-w-0 items-center gap-2.5" title={e.description ?? undefined}>
          <IconTile icon={<KeyRound />} hue="cyan" size="sm" /><span className="truncate font-medium">{e.name}</span>{e.description && <span className="truncate text-[var(--muted)]">{e.description}</span>}
        </span>
      ),
    },
    { key: "key", header: "Join key", cell: (e) => <span className="mono text-[12px]">{e.join_key}</span> },
    { key: "type", header: "Value type", width: "120px", cell: (e) => <Badge tone="info">{e.value_type}</Badge> },
    { key: "views", header: "Views using it", cell: (e) => (e.views.length ? e.views.join(", ") : <span className="text-[var(--muted)]">None</span>) },
    { key: "created", header: "Created", cell: (e) => formatDate(e.created_at) },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "48px", align: "right", cell: (e) => <IconButton label={blocked ?? `Delete ${e.name}`} icon={<Trash2 />} size="sm" disabled={!canChange} onClick={() => setDeleting(e)} className="hover:text-[var(--err)]" /> },
  ];
  return (
    <div>
      <div className="mb-4 flex justify-end"><Button variant="primary" icon={<Plus />} disabled={!canChange} title={blocked} onClick={() => setCreating(true)}>Create entity</Button></div>
      <Table columns={columns} rows={entities} rowKey={(e) => e.name}
        empty={<EmptyState art="folder" title="No entities yet"
          description="An entity is the thing features describe, such as a customer. Create one before adding feature views."
          action={<Button variant="primary" icon={<Plus />} disabled={!canChange} title={blocked} onClick={() => setCreating(true)}>Create entity</Button>} />} />
      {creating && <CreateEntityDialog onClose={() => setCreating(false)} onCreated={() => { setCreating(false); reload(); }} />}
      {deleting && (
        <ConfirmDialog title="Delete entity?" confirmLabel="Delete" onCancel={() => setDeleting(null)}
          message={<>This removes <b className="text-[var(--text)]">{deleting.name}</b> and re-applies the repository. This takes a few seconds.</>}
          onConfirm={async () => { await api(`/api/features/entities/${encodeURIComponent(deleting.name)}`, { method: "DELETE" }); toast.success("Entity deleted"); setDeleting(null); reload(); }} />
      )}
    </div>
  );
}
