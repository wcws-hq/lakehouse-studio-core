// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import Link from "next/link";
import { FolderSync, Plus, Trash2 } from "lucide-react";
import { Button, Dialog, EmptyState, Field, IconButton, Input, Table, toast, type Column } from "@/components/shell";
import { Check } from "@/components/admin/ui";
import { ConfirmDialog } from "@/components/ml/ui";
import { send, useFetch } from "../api";
import { Card, LoadError, whenShort } from "../ui";
import type { Page, ProjectRecord } from "../types";

type Watcher = { job_id: number; path: string; pattern: string; recursive: boolean; wait_seconds: number; name?: string; created_at?: string };

function AddWatcherDialog({ projectId, onClose, onAdded }: { projectId: string; onClose: () => void; onAdded: () => void }) {
  const [path, setPath] = useState("");
  const [pattern, setPattern] = useState("*.pdf");
  const [recursive, setRecursive] = useState(true);
  const [wait, setWait] = useState("10");
  const [busy, setBusy] = useState(false);
  const valid = /^[^./\s]+\.[^./\s]+\.[^./\s]+(\/.*)?$/.test(path.trim());
  async function add() {
    setBusy(true);
    try {
      await send("POST", `/api/docintel/projects/${encodeURIComponent(projectId)}/watchers`, { path: path.trim(), pattern: pattern.trim() || "*", recursive, wait_seconds: Math.max(1, Number(wait) || 10) });
      toast.success("Folder watcher created");
      onAdded();
      onClose();
    } catch { setBusy(false); }
  }
  return (
    <Dialog title="Watch a volume folder" width={520} onClose={() => { if (!busy) onClose(); }}
      description="New files that arrive in the folder are processed through this project. This creates a job with a file arrival trigger."
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={!valid} onClick={add}>Create watcher</Button></>}>
      <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); if (valid && !busy) void add(); }}>
        <Field label="Volume folder" required hint="catalog.schema.volume/folder" error={path && !valid ? "Use the form catalog.schema.volume/folder." : undefined}>
          <Input value={path} onChange={(e) => setPath(e.target.value)} placeholder="main.docs.inbox/invoices" invalid={!!path && !valid} autoFocus />
        </Field>
        <Field label="File pattern" hint="A glob on the file name, for example *.pdf."><Input value={pattern} onChange={(e) => setPattern(e.target.value)} /></Field>
        <Field label="Wait after the last change (seconds)" hint="Files still being copied are given this long to finish before they are processed."><Input type="number" min={1} max={3600} value={wait} onChange={(e) => setWait(e.target.value)} wrapperClassName="w-[120px]" /></Field>
        <Check checked={recursive} onChange={setRecursive}>Include sub folders</Check>
      </form>
    </Dialog>
  );
}

/** Folder watchers: volume folders whose new files are processed automatically (jobs with a file arrival trigger). */
export function WatchersSection({ project, canEdit }: { project: ProjectRecord; canEdit: boolean }) {
  const list = useFetch<Page<Watcher>>(`/api/docintel/projects/${encodeURIComponent(project.id)}/watchers`);
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState<Watcher | null>(null);
  const columns: Column<Watcher>[] = [
    { key: "path", header: "Folder", cell: (w) => <span className="font-mono text-[12px]" title={w.path}>{w.path}</span> },
    { key: "pattern", header: "Pattern", width: "110px", cell: (w) => <span className="font-mono text-[12px]">{w.pattern}</span> },
    { key: "recursive", header: "Sub folders", width: "96px", cell: (w) => (w.recursive ? "Yes" : "No") },
    { key: "job", header: "Job", width: "90px", cell: (w) => <Link href={`/jobs/${w.job_id}`} className="text-[var(--accent-text)] hover:underline">#{w.job_id}</Link> },
    { key: "created", header: "Created", width: "150px", cell: (w) => (w.created_at ? whenShort(w.created_at) : "-") },
    { key: "remove", header: "", width: "56px", align: "right", cell: (w) => <IconButton label={`Stop watching ${w.path}`} icon={<Trash2 />} size="sm" disabled={!canEdit} onClick={() => setRemoving(w)} /> },
  ];
  return (
    <Card title="Folder watchers" hint="Process files automatically when they arrive in a volume folder." icon={<FolderSync />} hue="cyan" flush
      actions={<Button size="sm" icon={<Plus />} disabled={!canEdit} onClick={() => setAdding(true)}>Watch a folder</Button>}>
      {list.error ? <LoadError compact title="Watchers could not be loaded" message={list.error} onRetry={list.reload} />
        : <Table columns={columns} rows={list.data?.items ?? []} rowKey={(w) => String(w.job_id)} density="dense" loading={!list.data} minWidth={620}
          empty={<EmptyState compact art="folder" title="No folders are watched" description="Add a volume folder and every new file in it is read, classified and decided on." />} />}
      {adding && <AddWatcherDialog projectId={project.id} onClose={() => setAdding(false)} onAdded={list.reload} />}
      {removing && (
        <ConfirmDialog title="Stop watching this folder" confirmLabel="Stop watching" message={<>Files that arrive in <span className="font-mono">{removing.path}</span> will no longer be processed. Documents already read are kept.</>}
          onCancel={() => setRemoving(null)}
          onConfirm={async () => { await send("DELETE", `/api/docintel/projects/${encodeURIComponent(project.id)}/watchers/${removing.job_id}`); toast.success("Watcher removed"); setRemoving(null); list.reload(); }} />
      )}
    </Card>
  );
}
