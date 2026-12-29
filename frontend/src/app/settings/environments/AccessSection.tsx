// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Clock, Eye, Trash2, UserPlus, UsersRound } from "lucide-react";
import { useState } from "react";
import { Badge, Button, EmptyState, IconButton, IconTile, Skeleton, Table, toast, type Column } from "@/components/shell";
import { ConfirmDialog, ErrorBanner, Modal, fmtTime } from "@/components/admin/ui";
import type { Env } from "@/components/env/types";
import { AssignDialog, EditExpiryDialog } from "@/components/rbac/AssignmentDialogs";
import { effectiveHref } from "@/components/rbac/EffectivePage";
import { RiskBadge } from "@/components/rbac/RiskBadge";
import { RoleBadge } from "@/components/rbac/RoleBadge";
import { relativeTime } from "@/components/rbac/time";
import type { Assignment, EffectivePrincipal } from "@/components/rbac/types";
import { rbacApi, useAssignments, useAsync } from "@/components/rbac/useRbac";
import { Panel } from "./Panel";

/** What one person ends up with in this workspace once every role, group and deny is combined. */
function EffectiveDialog({ assignment, slug, onClose }: { assignment: Assignment; slug: string; onClose: () => void }) {
  const result = useAsync<EffectivePrincipal>(`${assignment.principal_id}:${slug}`, () => rbacApi.effectivePrincipal(assignment.principal_id, slug));
  const x = result.data;
  return (
    <Modal title={`Effective access of ${assignment.principal_display || assignment.principal_name}`} onClose={onClose} width={600}
      footer={<><Button href={effectiveHref(assignment.principal_id, slug)}>Open the full explanation</Button><Button variant="primary" onClick={onClose}>Done</Button></>}>
      {result.error && <ErrorBanner>{result.error}</ErrorBanner>}
      {result.loading && <div role="status" aria-label="Loading effective access" className="space-y-2"><Skeleton className="h-4 w-1/2" /><Skeleton className="h-16 w-full" /></div>}
      {x && (
        <>
          {x.owner && <p className="font-medium">This person is the workspace owner: they always hold every permission and cannot be denied.</p>}
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium">Roles here</span>
            {x.roles.length === 0 ? <span className="text-[var(--muted)]">None</span> : x.roles.map((r) => <RoleBadge key={r.id} role={r} />)}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium">{x.permissions.length} permissions</span>
            <RiskBadge risk={x.risk} />
            {!x.active && <Badge tone="warn">Inactive</Badge>}
          </div>
          {x.groups.length > 0 && <div className="flex flex-wrap items-center gap-2"><span className="font-medium">Through groups</span>{x.groups.map((g) => <Badge key={g.id} tone="violet">{g.name}</Badge>)}</div>}
          {x.denied.length > 0 && (
            <div>
              <div className="mb-1 font-medium">Removed by a deny</div>
              <div className="flex flex-wrap gap-1">{x.denied.map((p) => <Badge key={p} tone="err">{p}</Badge>)}</div>
            </div>
          )}
        </>
      )}
    </Modal>
  );
}

/** Who holds which role in this environment, through role assignments with the workspace as scope. Account-wide roles and group roles apply here as well. */
export function AccessSection({ env }: { env: Env }) {
  const list = useAssignments({ scope_type: "workspace", scope_id: env.slug, include_expired: true });
  const [assigning, setAssigning] = useState(false);
  const [editing, setEditing] = useState<Assignment | null>(null);
  const [removing, setRemoving] = useState<Assignment | null>(null);
  const [viewing, setViewing] = useState<Assignment | null>(null);
  const rows = list.data ?? [];

  const columns: Column<Assignment>[] = [
    { key: "who", header: "Who", width: "28%", cell: (a) => (
      <div className="flex min-w-0 items-center gap-2">
        <span className="truncate font-medium" title={a.principal_name}>{a.principal_display || a.principal_name}</span>
        <Badge tone={a.principal_kind === "group" ? "violet" : a.principal_kind === "service_principal" ? "cyan" : "info"}>{a.principal_kind === "service_principal" ? "service principal" : a.principal_kind}</Badge>
      </div>
    ) },
    { key: "role", header: "Role", width: "190px", cell: (a) => <RoleBadge role={{ id: a.role_id, name: a.role_name, kind: a.role_kind, risk: a.risk }} linked /> },
    { key: "effect", header: "Effect", width: "90px", cell: (a) => <Badge tone={a.effect === "deny" ? "err" : "ok"}>{a.effect === "deny" ? "Deny" : "Allow"}</Badge> },
    { key: "expires", header: "Expires", width: "150px", cell: (a) => (a.expires_at ? <span title={fmtTime(a.expires_at)}>{a.expired ? "Expired " : ""}{relativeTime(a.expires_at)}</span> : <span className="text-[var(--muted)]">Never</span>) },
    { key: "act", header: <span className="sr-only">Actions</span>, width: "120px", align: "right", cell: (a) => (
      <span className="flex justify-end gap-0.5">
        <IconButton size="sm" label={`Effective access of ${a.principal_name}`} icon={<Eye />} onClick={() => setViewing(a)} />
        <IconButton size="sm" label={`Change expiry of ${a.role_name} for ${a.principal_name}`} icon={<Clock />} onClick={() => setEditing(a)} />
        <IconButton size="sm" label={`Remove ${a.role_name} from ${a.principal_name}`} icon={<Trash2 />} disabled={a.protected} className="hover:text-[var(--err)]" onClick={() => setRemoving(a)} />
      </span>
    ) },
  ];

  return (
    <div className="max-w-[1000px]">
      <Panel title="Role assignments" icon={<UsersRound />} hue="violet" bodyClassName="px-0! py-0"
        action={<Button variant="primary" icon={<UserPlus />} onClick={() => setAssigning(true)}>Assign role</Button>}
        description="Roles given for this environment only. Assignments are additive: a person holds every permission from their account-wide roles, their group roles and the roles listed here, and a deny always beats an allow. An assignment can expire on its own.">
        {list.error && <div className="p-4"><ErrorBanner>{list.error}</ErrorBanner></div>}
        {!list.error && (
          <Table columns={columns} rows={rows} rowKey={(a) => a.id} density="dense" loading={!list.data} rowClassName={(a) => (a.expired ? "opacity-60" : undefined)}
            empty={<EmptyState compact icon={<IconTile icon={<UsersRound />} hue="violet" size="lg" glow />} title="No roles assigned here"
              description="Everyone keeps the roles they hold across the account and through their groups. Assign a role to add access in this environment, or a deny to take some away." />} />
        )}
      </Panel>
      <p className="mt-3 text-[12px] text-[var(--muted)]">The workspace owner always keeps full access and cannot be denied. The eye icon shows what a person ends up with here once every role, group and deny is combined.</p>
      {assigning && <AssignDialog defaults={{ scope: "workspace", workspace: env.slug, lockScope: true }} onClose={() => setAssigning(false)} onDone={list.reload} />}
      {editing && <EditExpiryDialog assignment={editing} onClose={() => setEditing(null)} onDone={list.reload} />}
      {viewing && <EffectiveDialog assignment={viewing} slug={env.slug} onClose={() => setViewing(null)} />}
      {removing && (
        <ConfirmDialog title="Remove assignment" confirmLabel="Remove" danger onClose={() => setRemoving(null)}
          body={<>Remove <b>{removing.role_name}</b> from <b>{removing.principal_display || removing.principal_name}</b> in <b>{env.name}</b>? {removing.effect === "deny" ? "The deny stops applying." : "They lose the permissions this role gave them here, unless another role or group grants them."}</>}
          onConfirm={async () => { await rbacApi.removeAssignment(removing.id); toast.success("Assignment removed"); list.reload(); }} />
      )}
    </div>
  );
}
