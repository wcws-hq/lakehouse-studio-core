// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Bot, Pencil, Plus, Trash2, UserPlus } from "lucide-react";
import { api } from "@/app/lib";
import { Avatar } from "@/components/admin/SettingsShell";
import { ConfirmDialog, ErrorBanner, fmtTime, Modal, PickList, useFetch } from "@/components/admin/ui";
import { Badge, Button, EmptyState, IconButton, Select, Table, toast, type Column } from "@/components/shell";
import type { MemberCandidate, MembersResponse, Workspace, WorkspaceMember } from "./WorkspaceApi";

const KIND: Record<string, string> = { user: "User", service_principal: "Service principal" };
const label = (p: { display_name: string; username: string }) => (p.display_name && p.display_name !== p.username ? `${p.display_name} (${p.username})` : p.username);

/** Adds a member (choose a principal) or changes one (principal fixed); either way the roles apply inside this workspace only. */
function MemberDialog({ member, candidates, roles, onSave, onClose }: {
  member?: WorkspaceMember; candidates: MemberCandidate[]; roles: string[]; onSave: (principalId: string, roles: string[]) => Promise<void>; onClose: () => void;
}) {
  const [principal, setPrincipal] = useState(member?.principal_id ?? "");
  const [chosen, setChosen] = useState<string[]>(member?.roles ?? (roles.includes("Viewer") ? ["Viewer"] : []));
  const [busy, setBusy] = useState(false);

  async function save() {
    setBusy(true);
    try {
      await onSave(principal, chosen);
      onClose();
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  return (
    <Modal title={member ? `Change roles of ${member.display_name}` : "Add member"} onClose={onClose} width={520}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={!principal || chosen.length === 0} onClick={() => void save()}>{member ? "Save roles" : "Add member"}</Button></>}>
      {!member && (
        <div>
          <div className="mb-1 font-medium">User or service principal</div>
          <Select aria-label="User or service principal" className="w-full" value={principal || null} onChange={setPrincipal} placeholder={candidates.length ? "Choose who to add" : "Everyone is already a member"}
            disabled={candidates.length === 0} options={candidates.map((c) => ({ value: c.id, label: `${label(c)} · ${KIND[c.kind] ?? c.kind}` }))} />
        </div>
      )}
      <div>
        <div className="mb-1 font-medium">Roles in this workspace</div>
        <PickList placeholder="Filter roles" items={roles.map((r) => ({ id: r, label: r }))} selected={chosen} onChange={setChosen} />
        <p className="mt-1 text-[12px] text-[var(--muted)]">These roles are added to the member&apos;s account-wide roles and group roles, and apply in this workspace only.</p>
      </div>
    </Modal>
  );
}

/** Members tab: the users and service principals assigned to the workspace with their role there. */
export function WorkspaceMembers({ workspace, onChanged }: { workspace: Workspace; onChanged: () => void }) {
  const path = `/api/account/workspaces/${encodeURIComponent(workspace.slug)}/members`;
  const { data, error, reload } = useFetch<MembersResponse>(path);
  const [dialog, setDialog] = useState<{ kind: "add" } | { kind: "edit" | "remove"; member: WorkspaceMember } | null>(null);

  if (error) return <ErrorBanner onRetry={reload}>{error}</ErrorBanner>;

  const current = (data?.items ?? []).map((m) => ({ principal_id: m.principal_id, roles: m.roles }));

  async function put(items: { principal_id: string; roles: string[] }[]) {
    await api<MembersResponse>(path, { method: "PUT", body: JSON.stringify({ items }) });
    reload();
    onChanged();
  }

  const columns: Column<WorkspaceMember>[] = [
    { key: "member", header: "Member", cell: (m) => (
      <span className="flex min-w-0 items-center gap-2" title={m.username}>
        {m.kind === "user" ? <Avatar name={m.display_name || m.username} />
          : <span aria-hidden className="flex size-7 shrink-0 items-center justify-center rounded-full bg-[var(--accent-3-bg)] text-[var(--accent-3)]"><Bot size={14} /></span>}
        <span className="truncate">{label(m)}</span>
        {!m.active && <Badge tone="warn">Inactive</Badge>}
      </span>
    ) },
    { key: "type", header: "Type", width: "148px", cell: (m) => <Badge tone={m.kind === "user" ? "neutral" : "cyan"}>{KIND[m.kind] ?? m.kind}</Badge> },
    { key: "roles", header: "Roles", cell: (m) => <span className="flex flex-wrap gap-1">{m.roles.map((r) => <Badge key={r} tone="info">{r}</Badge>)}</span> },
    { key: "assigned", header: "Assigned", width: "184px", cell: (m) => <span title={`Assigned by ${m.assigned_by}`}>{fmtTime(m.assigned_at)}</span> },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "88px", align: "right", cell: (m) => (
      <span className="flex justify-end">
        <IconButton label={`Change roles of ${m.display_name}`} icon={<Pencil />} onClick={() => setDialog({ kind: "edit", member: m })} />
        <IconButton label={`Remove ${m.display_name}`} icon={<Trash2 />} className="text-[var(--err)]" onClick={() => setDialog({ kind: "remove", member: m })} />
      </span>
    ) },
  ];
  const sorted = [...(data?.items ?? [])].sort((a, b) => a.display_name.localeCompare(b.display_name));

  return (
    <div className="max-w-[1000px]">
      <div className="mb-4 flex items-center gap-4">
        <p className="text-[var(--muted)]">
          {workspace.restrict_access ? "Only these members and account admins can enter this workspace." : "Everyone with an account can enter this workspace; members get the roles listed here."}
        </p>
        <Button variant="primary" icon={<Plus />} className="ml-auto" disabled={!data} onClick={() => setDialog({ kind: "add" })}>Add member</Button>
      </div>
      <Table<WorkspaceMember> className="@container @max-[820px]:[&_:is(th,td,col):nth-child(2)]:hidden @max-[820px]:[&_:is(th,td,col):nth-child(4)]:hidden" columns={columns} rows={sorted} rowKey={(m) => m.principal_id} loading={!data}
        empty={<EmptyState art="list" title="No one is assigned to this workspace yet" description="Add users or service principals and choose the role each one has here."
          action={<Button variant="primary" icon={<UserPlus />} onClick={() => setDialog({ kind: "add" })}>Add member</Button>} />} />
      {data && dialog?.kind === "add" && (
        <MemberDialog candidates={data.candidates} roles={data.roles} onClose={() => setDialog(null)}
          onSave={(id, roles) => put([...current, { principal_id: id, roles }])} />
      )}
      {data && dialog?.kind === "edit" && (
        <MemberDialog member={dialog.member} candidates={data.candidates} roles={data.roles} onClose={() => setDialog(null)}
          onSave={(id, roles) => put(current.map((c) => (c.principal_id === id ? { ...c, roles } : c)))} />
      )}
      {dialog?.kind === "remove" && (
        <ConfirmDialog title={`Remove ${dialog.member.display_name}`} confirmLabel="Remove member" danger onClose={() => setDialog(null)}
          body={<>{label(dialog.member)} loses the role they have in <strong>{workspace.name}</strong>{workspace.restrict_access ? " and can no longer enter it" : " and keeps only the account-wide and group roles there"}.</>}
          onConfirm={() => put(current.filter((c) => c.principal_id !== dialog.member.principal_id))} />
      )}
    </div>
  );
}
