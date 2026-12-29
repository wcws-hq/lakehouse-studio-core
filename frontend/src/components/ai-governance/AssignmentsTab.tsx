// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { api } from "@/app/lib";
import { Btn, ConfirmDialog, ErrorBanner, useFetch } from "@/components/admin/ui";
import { Badge, Button, EmptyState, Skeleton, Table, Tabs, toast, type Column } from "@/components/shell";
import { useAiAccess } from "./access";
import AssignDialog, { TemplatePin, saveAssignment, type PinChoice } from "./AssignDialog";
import EffectiveViewer from "./EffectiveViewer";
import { DEFAULT_TEMPLATE_ID, GOV_API, GOV_BASE, PAGE_LIMIT, WORKSPACE_SCOPE_ID, type Assignment, type Page, type ScopeKind, type TemplateRow } from "./types";
import { useAgents, useGateway, useSpaces } from "./useLookups";

type OverrideKind = Exclude<ScopeKind, "workspace">;
type TabId = OverrideKind | "effective";
type ScopeRow = { id: string; name: string };

const KIND_COPY: Record<OverrideKind, { label: string; noun: string; empty: string }> = {
  space: { label: "Vyx spaces", noun: "Vyx space", empty: "There are no Vyx spaces yet. A space can get its own policy once it exists." },
  agent: { label: "Agents", noun: "agent", empty: "There are no agents yet. An agent can get its own policy once it exists." },
  endpoint: { label: "Gateway endpoints", noun: "gateway endpoint", empty: "There are no gateway endpoints yet. Add a model in AI Gateway first." },
};

function TemplateLink({ a, fallback }: { a: Assignment | null; fallback: string }) {
  if (!a) return <span>{fallback}</span>;
  return (
    <span className="flex min-w-0 items-center gap-2">
      <Link href={`${GOV_BASE}/templates/${a.template_id}`} className="truncate font-medium text-[var(--accent-text)] hover:underline">{a.template_name}</Link>
      <span className="tnum shrink-0 text-[12px] text-[var(--muted)]">v{a.version}{a.pinned_version !== null ? ", pinned" : ", latest"}</span>
    </span>
  );
}

function WorkspaceCard({ templates, assignment, onChanged }: { templates: TemplateRow[]; assignment: Assignment | null; onChanged: () => void }) {
  const { canManage } = useAiAccess();
  const saved: PinChoice = { templateId: assignment?.template_id ?? DEFAULT_TEMPLATE_ID, pinned: assignment?.pinned_version ?? null };
  const [edit, setEdit] = useState<PinChoice | null>(null);
  const [busy, setBusy] = useState(false);
  const [clearing, setClearing] = useState(false);
  const choice = edit ?? saved;
  const dirty = edit !== null && (!assignment || edit.templateId !== saved.templateId || edit.pinned !== saved.pinned);

  async function apply() {
    setBusy(true);
    try {
      await saveAssignment("workspace", WORKSPACE_SCOPE_ID, choice);
      toast.success("Workspace policy updated");
      setEdit(null);
      onChanged();
    } catch (e) { toast.error(e); }
    setBusy(false);
  }

  return (
    <section aria-labelledby="workspace-policy" className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-5">
      <div className="mb-1 flex flex-wrap items-center gap-2">
        <h2 id="workspace-policy" className="text-[14px] font-semibold">Workspace policy</h2>
        <Badge tone={assignment ? "info" : "neutral"}>{assignment ? "Assigned" : "Built-in default"}</Badge>
      </div>
      <p className="mb-4 text-[13px] text-[var(--muted)]">
        {assignment ? <>Applies everywhere that has no override: <b className="text-[var(--text)]">{assignment.template_name}</b> v{assignment.version}, {assignment.pinned_version !== null ? "pinned" : "following the latest version"}.</>
          : <>Nothing is assigned, so the built-in <b className="text-[var(--text)]">Internal (default)</b> policy applies everywhere that has no override.</>}
      </p>
      <fieldset disabled={!canManage || busy} className="max-w-[520px] border-0 p-0">
        <legend className="sr-only">Workspace template</legend>
        <TemplatePin templates={templates} value={choice} onChange={setEdit} />
      </fieldset>
      {canManage && (
        <div className="mt-4 flex flex-wrap gap-2">
          <Button variant="primary" loading={busy} disabled={!dirty} onClick={() => void apply()}>Apply to workspace</Button>
          {assignment && <Btn disabled={busy} onClick={() => setClearing(true)}>Use the built-in default</Btn>}
        </div>
      )}
      {clearing && (
        <ConfirmDialog title="Use the built-in default?" confirmLabel="Remove assignment"
          body={<>The workspace assignment is removed and the built-in Internal (default) policy applies to everything without an override.</>}
          onClose={() => setClearing(false)}
          onConfirm={async () => {
            await api(`${GOV_API}/assignments/workspace/${encodeURIComponent(WORKSPACE_SCOPE_ID)}`, { method: "DELETE" });
            toast.success("Workspace assignment removed");
            setEdit(null);
            onChanged();
          }} />
      )}
    </section>
  );
}

function OverrideTable({ kind, rows, loading, error, assignments, workspace, templates, onChanged }:
  { kind: OverrideKind; rows: ScopeRow[]; loading: boolean; error: string | null; assignments: Assignment[]; workspace: Assignment | null; templates: TemplateRow[]; onChanged: () => void }) {
  const { canManage } = useAiAccess();
  const copy = KIND_COPY[kind];
  const [editing, setEditing] = useState<ScopeRow | null>(null);
  const [clearing, setClearing] = useState<string | null>(null);
  const own = (r: ScopeRow) => assignments.find((a) => a.scope_kind === kind && a.scope_id === r.id) ?? null;

  async function clear(r: ScopeRow) {
    setClearing(r.id);
    try {
      await api(`${GOV_API}/assignments/${kind}/${encodeURIComponent(r.id)}`, { method: "DELETE" });
      toast.success(`Override for ${r.name} removed`);
      onChanged();
    } catch { /* the api helper already showed the failure */ }
    setClearing(null);
  }

  const columns: Column<ScopeRow>[] = [
    { key: "name", header: copy.noun.charAt(0).toUpperCase() + copy.noun.slice(1), width: "28%", cell: (r) => <span className="block truncate font-medium" title={r.name}>{r.name}</span> },
    { key: "template", header: "Effective template", cell: (r) => <TemplateLink a={own(r) ?? workspace} fallback="Internal (default)" /> },
    { key: "source", header: "Source", width: "150px", cell: (r) => (own(r) ? <Badge tone="info">Override</Badge> : <Badge>{workspace ? "Workspace" : "Built-in default"}</Badge>) },
    ...(canManage ? [{ key: "actions", header: <span className="sr-only">Actions</span>, width: "190px", align: "right" as const, cell: (r: ScopeRow) => (
      <span className="inline-flex items-center justify-end gap-1.5">
        <Button size="sm" aria-label={`${own(r) ? "Change" : "Set"} the policy of ${r.name}`} onClick={() => setEditing(r)}>{own(r) ? "Change" : "Set override"}</Button>
        {own(r) && <Button size="sm" variant="ghost" aria-label={`Clear the override of ${r.name}`} loading={clearing === r.id} onClick={() => void clear(r)}>Clear</Button>}
      </span>
    ) }] : []),
  ];

  return (
    <div>
      {error && <ErrorBanner>{error}</ErrorBanner>}
      <Table minWidth={720} columns={columns} rows={rows} rowKey={(r) => r.id} loading={loading}
        empty={<EmptyState compact art="list" title={`No ${copy.label.toLowerCase()}`} description={copy.empty} />} />
      {editing && <AssignDialog kind={kind} scopeId={editing.id} scopeName={editing.name} current={own(editing)} templates={templates} onClose={() => setEditing(null)} onDone={onChanged} />}
    </div>
  );
}

export default function AssignmentsTab() {
  const templates = useFetch<Page<TemplateRow>>(`${GOV_API}/templates?limit=${PAGE_LIMIT}`);
  const assignments = useFetch<Page<Assignment>>(`${GOV_API}/assignments?limit=${PAGE_LIMIT}`);
  const gateway = useGateway();
  const spaces = useSpaces();
  const agents = useAgents();
  const [tab, setTab] = useState<TabId>("space");

  const items = assignments.data?.items ?? [];
  const workspace = items.find((a) => a.scope_kind === "workspace") ?? null;
  const endpoints = (gateway.data?.models ?? []).filter((m) => m.kind === "chat");
  const error = templates.error ?? assignments.error;

  if (error) return <ErrorBanner>{error}</ErrorBanner>;
  if (!templates.data || !assignments.data) return <div role="status" aria-label="Loading assignments" className="space-y-4"><Skeleton className="h-64 w-full" /><Skeleton className="h-40 w-full" /></div>;

  const rowsOf: Record<OverrideKind, { rows: ScopeRow[]; loading: boolean; error: string | null }> = {
    space: { rows: (spaces.data?.items ?? []).map((s) => ({ id: s.id, name: s.name })), loading: !spaces.data && !spaces.error, error: spaces.error },
    agent: { rows: (agents.data?.items ?? []).map((a) => ({ id: a.name, name: a.name })), loading: !agents.data && !agents.error, error: agents.error },
    endpoint: { rows: endpoints.map((m) => ({ id: m.alias, name: m.alias })), loading: !gateway.data && !gateway.error, error: gateway.error },
  };
  const overrides = (k: OverrideKind) => items.filter((a) => a.scope_kind === k).length;

  return (
    <div className="space-y-6">
      <WorkspaceCard key={workspace ? `${workspace.template_id}:${workspace.pinned_version}` : "none"} templates={templates.data.items} assignment={workspace} onChanged={assignments.reload} />
      <div>
        <Tabs<TabId> className="mb-4" value={tab} onChange={setTab} tabs={[
          { value: "space", label: KIND_COPY.space.label, count: overrides("space") },
          { value: "agent", label: KIND_COPY.agent.label, count: overrides("agent") },
          { value: "endpoint", label: KIND_COPY.endpoint.label, count: overrides("endpoint") },
          { value: "effective", label: "Effective policy" },
        ]} />
        {tab === "effective" ? (
          <EffectiveViewer spaces={rowsOf.space.rows} agents={rowsOf.agent.rows.map((r) => ({ name: r.name }))} endpoints={endpoints} />
        ) : (
          <>
            <p className="mb-3 text-[13px] text-[var(--muted)]">An override replaces the workspace policy for calls made for one {KIND_COPY[tab].noun}. When a call has an endpoint, an agent and a space, the endpoint wins, then the agent, then the space.</p>
            <OverrideTable kind={tab} {...rowsOf[tab]} assignments={items} workspace={workspace} templates={templates.data.items} onChanged={assignments.reload} />
          </>
        )}
      </div>
    </div>
  );
}
