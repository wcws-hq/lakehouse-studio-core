// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import { Plus } from "lucide-react";
import { Badge, Button, Dialog, EmptyState, Field, Input, Select, SearchInput, Table, TextArea, toast, type Column } from "@/components/shell";
import { KIND_LABEL, KIND_SEGMENT, send, useDebounced, useDocAccess, useFetch } from "./api";
import { projectHref, useProjectCtx } from "./ProjectShell";
import { Card, LoadError, whenShort } from "./ui";
import type { ConfigKind, ConfigRecord, Page } from "./types";

export type ConfigTemplate = { id: string; label: string; description: string; body: Record<string, unknown> };

/** Creates a configuration from a template or a blank body and returns its id. The body's own `name` is set to the chosen name. */
export function CreateConfigDialog({ kind, projectId, blank, templates = [], onClose, onCreated, initial }: {
  kind: ConfigKind;
  projectId: string;
  blank: () => Record<string, unknown>;
  templates?: ConfigTemplate[];
  onClose: () => void;
  onCreated: (id: string) => void;
  /** Starting body for a flow that built one (an import, a suggestion); the template choice is hidden. */
  initial?: { body: Record<string, unknown>; name?: string; description?: string };
}) {
  const [name, setName] = useState(initial?.name ?? "");
  const [description, setDescription] = useState(initial?.description ?? "");
  const [template, setTemplate] = useState("blank");
  const [busy, setBusy] = useState(false);
  const label = KIND_LABEL[kind].toLowerCase();
  const chosen = templates.find((t) => t.id === template);

  async function create() {
    setBusy(true);
    try {
      const source = initial?.body ?? chosen?.body ?? blank();
      const body = { ...structuredClone(source), name: name.trim(), ...(description && !("description" in source && source.description) ? { description } : {}) };
      const made = await send<ConfigRecord>("POST", `/api/docintel/${KIND_SEGMENT[kind]}`, { name: name.trim(), description, project_id: projectId, body, changelog: "Initial version" });
      toast.success(`Created ${made.name}`);
      onCreated(made.id);
    } catch { setBusy(false); }
  }

  return (
    <Dialog title={`New ${label}`} width={520} onClose={() => { if (!busy) onClose(); }}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={!name.trim()} onClick={create}>Create {label}</Button></>}>
      <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); if (name.trim() && !busy) void create(); }}>
        <Field label="Name" required hint="Shown in lists and in every result that uses it."><Input value={name} onChange={(e) => setName(e.target.value)} maxLength={80} autoFocus /></Field>
        <Field label="Description"><TextArea value={description} onChange={(e) => setDescription(e.target.value)} rows={2} maxLength={1000} /></Field>
        {!initial && templates.length > 0 && (
          <Field label="Start from" hint={chosen?.description ?? "An empty starting point you shape in the editor."}>
            <Select value={template} onChange={setTemplate} className="w-full" aria-label="Start from"
              options={[{ value: "blank", label: "Blank" }, ...templates.map((t) => ({ value: t.id, label: t.label }))]} />
          </Field>
        )}
      </form>
    </Dialog>
  );
}

/**
 * The list page of a kind of configuration (`/docintel/<project>/schemas` and its siblings): search, a table of the latest versions, and a
 * New button. `create` replaces the default dialog when a kind has richer starting points (import, suggest from a document).
 */
export function ConfigList({ kind, blank, templates, create, intro }: {
  kind: ConfigKind;
  blank: () => Record<string, unknown>;
  templates?: ConfigTemplate[];
  create?: (p: { projectId: string; onClose: () => void; onCreated: (id: string) => void }) => ReactNode;
  intro: string;
}) {
  const { project, reload } = useProjectCtx();
  const router = useRouter();
  const access = useDocAccess();
  const [q, setQ] = useState("");
  const dq = useDebounced(q);
  const [creating, setCreating] = useState(false);
  const seg = KIND_SEGMENT[kind];
  const list = useFetch<Page<ConfigRecord>>(`/api/docintel/${seg}?project_id=${encodeURIComponent(project.id)}${dq ? `&q=${encodeURIComponent(dq)}` : ""}`);
  const label = KIND_LABEL[kind].toLowerCase();
  const open = (id: string) => router.push(projectHref(project.id, seg, id));

  const columns = useMemo<Column<ConfigRecord>[]>(() => [
    { key: "name", header: "Name", width: "30%", cell: (c) => <><div className="truncate font-medium" title={c.name}>{c.name}</div><div className="truncate text-[12px] text-[var(--muted)]" title={c.description}>{c.description || "No description"}</div></> },
    { key: "version", header: "Latest", width: "96px", cell: (c) => (c.latest ? <Badge tone="info">v{c.latest.version}</Badge> : "-") },
    { key: "versions", header: "Versions", width: "86px", cell: (c) => c.version_count },
    { key: "changelog", header: "Last change", cell: (c) => <span className="block truncate" title={c.latest?.changelog}>{c.latest?.changelog || "-"}</span> },
    { key: "by", header: "Owner", width: "130px", cell: (c) => <span className="truncate">{c.created_by || "-"}</span> },
    { key: "updated", header: "Updated", width: "150px", cell: (c) => whenShort(c.updated_at) },
  ], []);

  const rows = list.data?.items ?? [];
  const noneYet = !!list.data && rows.length === 0 && !dq;
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <SearchInput value={q} onValueChange={setQ} placeholder={`Search ${seg}`} aria-label={`Search ${seg}`} />
        <div className="flex-1" />
        <Button variant="primary" icon={<Plus />} disabled={!access?.manage} title={access && !access.manage ? "Your role cannot create configurations" : undefined} onClick={() => setCreating(true)}>New {label}</Button>
      </div>
      {list.error ? <LoadError title={`The ${seg} could not be loaded`} message={list.error} onRetry={list.reload} />
        : noneYet ? (
          <EmptyState art="list" title={`No ${seg} in this project yet`} description={intro}
            action={access?.manage ? <Button variant="primary" icon={<Plus />} onClick={() => setCreating(true)}>New {label}</Button> : undefined} />
        ) : (
          <Card flush>
            <Table columns={columns} rows={rows} rowKey={(c) => c.id} onRowClick={(c) => open(c.id)} loading={!list.data}
              empty={<EmptyState compact art="search" title={`No ${seg} match "${dq}"`} />} />
          </Card>
        )}
      {creating && (create
        ? create({ projectId: project.id, onClose: () => setCreating(false), onCreated: (id) => { reload(); open(id); } })
        : <CreateConfigDialog kind={kind} projectId={project.id} blank={blank} templates={templates} onClose={() => setCreating(false)} onCreated={(id) => { reload(); open(id); }} />)}
    </div>
  );
}
