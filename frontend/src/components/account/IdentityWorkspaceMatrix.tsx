// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { api } from "@/app/lib";
import { Check } from "@/components/admin/ui";
import { Button, EmptyState, Table, toast, type Column } from "@/components/shell";
import { KIND_COPY, type AccountPrincipal, type IdentityOptions } from "./IdentityTypes";

type Row = IdentityOptions["workspaces"][number];

/** Workspace by role grid for one user or service principal. A ticked role is a role they hold in that workspace (it is added to their
 *  default roles and group roles there); a row with no tick means they hold no role of their own in that workspace. Saved together with one button. */
export default function IdentityWorkspaceMatrix({ principal, options, onSaved }: { principal: AccountPrincipal; options: IdentityOptions; onSaved: () => void }) {
  const saved = useMemo(() => Object.fromEntries(principal.workspaces.map((w) => [w.slug, w.roles])), [principal.workspaces]);
  const [draft, setDraft] = useState<Record<string, string[]> | null>(null);
  const [busy, setBusy] = useState(false);
  const picked = draft ?? saved;
  const dirty = draft !== null && [...new Set([...Object.keys(saved), ...Object.keys(draft)])].some((s) => [...(draft[s] ?? [])].sort().join() !== [...(saved[s] ?? [])].sort().join());

  function toggle(slug: string, role: string, on: boolean) {
    const current = picked[slug] ?? [];
    setDraft({ ...picked, [slug]: on ? [...current, role] : current.filter((r) => r !== role) });
  }

  async function save() {
    setBusy(true);
    try {
      const workspaces = Object.entries(picked).filter(([, roles]) => roles.length > 0).map(([slug, roles]) => ({ slug, roles }));
      await api(`/api/account/${KIND_COPY[principal.kind].path}/${principal.id}/workspaces`, { method: "PUT", body: JSON.stringify({ workspaces }) });
      toast.success("Workspace access saved");
      setDraft(null);
      onSaved();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  }

  const columns: Column<Row>[] = [
    { key: "workspace", header: "Workspace", width: "220px", cell: (w) => <span title={w.name}>{w.name} <span className="mono text-[12px] text-[var(--muted)]">{w.slug}</span></span> },
    ...options.roles.map<Column<Row>>((r) => ({
      key: r.id, header: <span title={r.description}>{r.name}</span>, width: "96px", align: "center",
      cell: (w) => (
        <span className="flex justify-center"><Check checked={(picked[w.slug] ?? []).includes(r.name)} onChange={(on) => toggle(w.slug, r.name, on)}><span className="sr-only">{`${r.name} in ${w.name}`}</span></Check></span>
      ),
    })),
  ];

  return (
    <div>
      <Table<Row> className="[&_table]:min-w-[520px]" columns={columns} rows={options.workspaces} rowKey={(w) => w.slug}
        empty={<EmptyState compact art="folder" title="There are no workspaces yet" description="Create a workspace to give this identity access to it." />} />
      <p className="mt-3 text-[12px] text-[var(--muted)]">Tick the roles this {KIND_COPY[principal.kind].noun} holds in each workspace. Roles add up with the default roles and group roles, and a deny assignment in workspace settings still wins. Workspaces set to assigned users only admit members.</p>
      <div className="mt-3 flex gap-2">
        <Button variant="primary" disabled={!dirty} loading={busy} onClick={() => void save()}>{busy ? "Saving..." : "Save workspace access"}</Button>
        <Button disabled={!dirty || busy} onClick={() => setDraft(null)}>Discard changes</Button>
      </div>
    </div>
  );
}
