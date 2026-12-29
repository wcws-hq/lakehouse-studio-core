// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { ListChecks, Play, Save, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Field, Input, Page, PageHeader, toast } from "@/components/shell";
import { useFetch } from "@/components/admin/ui";
import { ConfirmDialog, ErrorBox } from "@/components/ml/ui";
import { Card, PageSkeleton } from "@/components/ai/gateway/ui";
import NewRunDialog from "./NewRunDialog";
import RowsEditor, { fromRows, rowsError, toPayload, type EditRow } from "./RowsEditor";
import RunsSection from "./RunsSection";
import { EVALS_HOME, type AgentsStatus, type EvalSet } from "./types";

function Editor({ set, status, onSaved }: { set: EvalSet; status: AgentsStatus | null; onSaved: () => void }) {
  const router = useRouter();
  const [name, setName] = useState(set.name);
  const [description, setDescription] = useState(set.description);
  const [rows, setRows] = useState<EditRow[]>(() => fromRows(set.rows));
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [running, setRunning] = useState(false);

  const payload = toPayload(rows);
  const invalid = rowsError(rows);
  const original = JSON.stringify(toPayload(fromRows(set.rows)));
  const dirty = name !== set.name || description !== set.description || JSON.stringify(payload) !== original;

  async function save() {
    setSaving(true);
    try {
      await api(`/api/evals/sets/${encodeURIComponent(set.id)}`, { method: "PUT", body: JSON.stringify({ name: name.trim(), description: description.trim(), rows: payload }) });
      toast.success("Eval set saved");
      onSaved();
    } catch (e) { toast.error(e); } finally { setSaving(false); }
  }

  return (
    <Page>
      <PageHeader
        breadcrumb={[{ label: "AI Gateway", href: "/ai-gateway" }, { label: "Evaluations", href: EVALS_HOME }, { label: set.name }]}
        icon={<ListChecks />} iconHue="emerald" title={set.name} description={`${set.rows.length} row${set.rows.length === 1 ? "" : "s"}`}
        actions={<>
          <Button icon={<Play />} disabled={!status?.chat_ready || dirty} title={dirty ? "Save your changes before running" : status && !status.chat_ready ? "Add a chat model in the AI Gateway first" : undefined} onClick={() => setRunning(true)}>New run</Button>
          <Button variant="danger" icon={<Trash2 />} onClick={() => setDeleting(true)}>Delete</Button>
          <Button variant="primary" icon={<Save />} loading={saving} disabled={!dirty || !name.trim() || !!invalid} onClick={save}>Save</Button>
        </>}
      />
      <Card title="Details" className="mb-4">
        <div className="grid grid-cols-2 gap-4">
          <Field label="Name" required><Input value={name} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" /></Field>
          <Field label="Description"><Input value={description} onChange={(e) => setDescription(e.target.value)} wrapperClassName="w-full" /></Field>
        </div>
      </Card>
      <RowsEditor rows={rows} onChange={setRows} />
      {invalid && rows.some((r) => r.input || r.expected || r.rubric) && <div className="mt-2 text-[12px] text-[var(--err)]">{invalid}</div>}
      <div className="mt-8"><RunsSection status={status} fixedSetId={set.id} /></div>
      {running && status && <NewRunDialog status={status} presetSetId={set.id} onClose={() => setRunning(false)} onCreated={(r) => router.push(`/ai-gateway/evals/runs/${encodeURIComponent(r.id)}`)} />}
      {deleting && (
        <ConfirmDialog title="Delete eval set" confirmLabel="Delete" onCancel={() => setDeleting(false)}
          message={<>Delete <strong>{set.name}</strong> and its {set.rows.length} rows?</>}
          onConfirm={async () => { await api(`/api/evals/sets/${encodeURIComponent(set.id)}`, { method: "DELETE" }); toast.success("Eval set deleted"); router.push(EVALS_HOME); }} />
      )}
    </Page>
  );
}

export default function SetDetail({ id }: { id: string }) {
  const set = useFetch<EvalSet>(`/api/evals/sets/${encodeURIComponent(id)}`);
  const status = useFetch<AgentsStatus>("/api/agents/status");
  return (
    <>
      {set.error && <Page><ErrorBox>{set.error}</ErrorBox></Page>}
      {!set.data && !set.error && <Page><PageSkeleton /></Page>}
      {set.data && <Editor key={set.data.updated_at} set={set.data} status={status.data} onSaved={set.reload} />}
    </>
  );
}
