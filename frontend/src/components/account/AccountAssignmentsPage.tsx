// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Check as CheckIcon, Clock, KeyRound, Trash2, UserPlus, Users, X } from "lucide-react";
import { useMemo, useState } from "react";
import { Badge, Button, EmptyState, IconButton, Table, Tabs, toast, type Column } from "@/components/shell";
import { Page, Toolbar } from "@/components/admin/SettingsShell";
import { Check, ConfirmDialog, ErrorBanner, Search, Select, fmtTime } from "@/components/admin/ui";
import { RoleBadge } from "@/components/rbac/RoleBadge";
import { relativeTime, scopeLabel } from "@/components/rbac/time";
import type { Approval, Assignment } from "@/components/rbac/types";
import { accountRbacApi, useAccountApprovals, useAccountAssignments, useAccountRegistry, useAccountRoles } from "./AccountRbac";
import { AssignDialog, DecisionDialog, EditExpiryDialog } from "./AccountAssignDialogs";
import { useAccountMe } from "./useAccount";

type TabId = "account" | "workspace" | "approvals";
const APPROVAL_TONE = { pending: "warn", approved: "ok", rejected: "err" } as const;
const KIND_TEXT = { user: "User", service_principal: "Service principal", group: "Group" } as const;

/** Who holds which role: account-level roles (Account Admin, Billing and Ops Viewer, defaults for every workspace) and roles in each workspace. */
export default function AccountAssignmentsPage() {
  const [tab, setTab] = useState<TabId>("account");
  const [workspace, setWorkspace] = useState("all");
  const [q, setQ] = useState("");
  const [expired, setExpired] = useState(false);
  const [dialog, setDialog] = useState<"one" | "bulk" | null>(null);
  const [editing, setEditing] = useState<Assignment | null>(null);
  const [removing, setRemoving] = useState<Assignment | null>(null);
  const [deciding, setDeciding] = useState<{ approval: Approval; approve: boolean } | null>(null);
  const registry = useAccountRegistry();
  const roles = useAccountRoles();
  const approvals = useAccountApprovals();
  const me = useAccountMe();
  const scope = tab === "approvals" ? "account" : tab;
  const list = useAccountAssignments({ scope_type: scope, scope_id: scope === "workspace" && workspace !== "all" ? workspace : undefined, include_expired: expired });
  const workspaces = registry.data?.workspaces;
  const pending = (approvals.data ?? []).filter((a) => a.status === "pending").length;

  const rows = useMemo(() => (list.data ?? []).filter((a) => `${a.principal_display} ${a.principal_name} ${a.role_name}`.toLowerCase().includes(q.toLowerCase())), [list.data, q]);

  const columns: Column<Assignment>[] = [
    { key: "who", header: "Who", width: "26%", cell: (a) => (
      <span className="flex min-w-0 items-center gap-2">
        {a.principal_kind === "group" ? <Users size={14} aria-hidden className="shrink-0 text-[var(--muted)]" /> : a.principal_kind === "service_principal" ? <KeyRound size={14} aria-hidden className="shrink-0 text-[var(--muted)]" /> : <UserPlus size={14} aria-hidden className="shrink-0 text-[var(--muted)]" />}
        <span className="truncate font-medium" title={a.principal_name}>{a.principal_display || a.principal_name}</span>
        <span className="text-[12px] text-[var(--muted)]">{KIND_TEXT[a.principal_kind]}</span>
      </span>
    ) },
    { key: "role", header: "Role", width: "190px", cell: (a) => <RoleBadge role={{ id: a.role_id, name: a.role_name, kind: a.role_kind, risk: a.risk }} /> },
    ...(tab === "workspace" ? [{ key: "scope", header: "Workspace", width: "170px", cell: (a: Assignment) => scopeLabel(a.scope_type, a.scope_id, workspaces).replace(/^Workspace /, "") } satisfies Column<Assignment>] : []),
    { key: "effect", header: "Effect", width: "90px", cell: (a) => <Badge tone={a.effect === "deny" ? "err" : "ok"}>{a.effect === "deny" ? "Deny" : "Allow"}</Badge> },
    { key: "expires", header: "Expires", width: "150px", cell: (a) => (a.expires_at ? <span title={fmtTime(a.expires_at)}>{a.expired ? "Expired " : ""}{relativeTime(a.expires_at)}</span> : <span className="text-[var(--muted)]">Never</span>) },
    { key: "by", header: "Given by", cell: (a) => <span className="text-[var(--muted)]" title={a.note || undefined}>{a.created_by ?? a.source}</span> },
    { key: "act", header: <span className="sr-only">Actions</span>, width: "84px", align: "right", cell: (a) => (
      <span className="flex justify-end gap-0.5">
        <IconButton size="sm" label={`Change expiry of ${a.role_name} for ${a.principal_name}`} icon={<Clock />} onClick={() => setEditing(a)} />
        <IconButton size="sm" label={`Remove ${a.role_name} from ${a.principal_name}`} icon={<Trash2 />} disabled={a.protected} onClick={() => setRemoving(a)} />
      </span>
    ) },
  ];

  const approvalColumns: Column<Approval>[] = [
    { key: "summary", header: "Request", width: "42%", cell: (a) => <span title={a.summary}>{a.summary}</span> },
    { key: "status", header: "Status", width: "110px", cell: (a) => <Badge tone={APPROVAL_TONE[a.status]} dot>{a.status[0].toUpperCase() + a.status.slice(1)}</Badge> },
    { key: "by", header: "Requested by", cell: (a) => <span>{a.requested_by} <span className="text-[var(--muted)]" title={fmtTime(a.created_at)}>{relativeTime(a.created_at)}</span></span> },
    { key: "decision", header: "Decision", cell: (a) => (a.decided_by ? <span title={a.reason ?? undefined}>{a.decided_by}{a.reason ? `: ${a.reason}` : ""}</span> : <span className="text-[var(--muted)]">Waiting</span>) },
    { key: "act", header: <span className="sr-only">Actions</span>, width: "190px", align: "right", cell: (a) => {
      if (a.status !== "pending") return null;
      const own = a.requested_by === me.me?.username;
      return (
        <span className="flex justify-end gap-1.5" title={own ? "Another administrator has to decide your own request" : undefined}>
          <Button size="sm" icon={<CheckIcon />} disabled={own} onClick={() => setDeciding({ approval: a, approve: true })}>Approve</Button>
          <Button size="sm" variant="danger" icon={<X />} disabled={own} onClick={() => setDeciding({ approval: a, approve: false })}>Reject</Button>
        </span>
      );
    } },
  ];

  const reload = () => { list.reload(); approvals.reload(); roles.reload(); };
  const error = list.error ?? registry.error ?? roles.error ?? approvals.error;

  return (
    <Page title="Assignments" icon={<UserPlus />} iconHue="violet"
      description="Give roles to users, groups and service principals for the whole account or for one workspace. Assignments add up: a person holds everything their roles grant, minus anything a deny assignment removes. A role given to a group reaches every member, nested groups included. An assignment can expire on its own."
      right={tab !== "approvals" ? <><Button icon={<Users />} onClick={() => setDialog("bulk")}>Assign to many</Button><Button variant="primary" icon={<UserPlus />} onClick={() => setDialog("one")}>Assign role</Button></> : undefined}>
      <Tabs<TabId> className="mb-4" value={tab} onChange={setTab}
        tabs={[{ value: "account", label: "Account roles" }, { value: "workspace", label: "Workspace roles" }, { value: "approvals", label: "Approvals", count: pending }]} />
      {error && <ErrorBanner onRetry={() => { if (list.error) list.reload(); if (registry.error) registry.reload(); if (roles.error) roles.reload(); if (approvals.error) approvals.reload(); }}>{error}</ErrorBanner>}
      {tab === "approvals" ? (
        <>
          <p className="mb-3 text-[var(--muted)]">{registry.data?.settings.require_admin_approval ? "Administrative roles wait here until a second administrator approves them. Nobody can approve their own request." : "Nothing waits for approval right now because second-administrator approval is off. Turn it on in workspace settings under Identity and access."}</p>
          <Table columns={approvalColumns} rows={approvals.data ?? []} rowKey={(a) => a.id} density="dense" minWidth={900} loading={!approvals.data && !approvals.error}
            empty={approvals.error ? null : <EmptyState art="list" title="No requests" description="Requests appear here when a role needs a second administrator." />} />
        </>
      ) : (
        <>
          <p className="mb-3 text-[var(--muted)]">{tab === "account"
            ? "Account roles apply in every workspace. Account Admin runs this console, and Billing and Ops Viewer sees usage and platform health."
            : "Workspace roles apply in one workspace on top of the account roles."}</p>
          <Toolbar>
            {tab === "workspace" && <Select label="Workspace" className="w-[200px]" value={workspace} onChange={setWorkspace}
              options={[{ value: "all", label: "All workspaces" }, ...(workspaces ?? []).map((w) => ({ value: w.slug, label: w.name }))]} />}
            <Search value={q} onChange={setQ} placeholder="Search by person, group or role" className="w-[260px]" />
            <Check checked={expired} onChange={setExpired}>Show expired</Check>
            {list.data && <Badge>{rows.length} of {list.data.length}</Badge>}
          </Toolbar>
          <Table columns={columns} rows={rows} rowKey={(a) => a.id} density="dense" minWidth={900} loading={!list.data && !list.error}
            rowClassName={(a) => (a.expired ? "opacity-60" : undefined)}
            empty={list.error ? null : <EmptyState art={q ? "search" : "list"} title={q ? "No assignment matches" : "No assignments here yet"} description={q ? "Try a different search." : "Assign a role to give someone access."} />} />
        </>
      )}
      {dialog && <AssignDialog bulk={dialog === "bulk"} roles={roles.data ?? []} registry={registry.data}
        defaults={{ scope: tab === "workspace" ? "workspace" : "account", workspace: workspace === "all" ? "" : workspace }} onClose={() => setDialog(null)} onDone={reload} />}
      {editing && <EditExpiryDialog assignment={editing} maxDays={registry.data?.settings.max_assignment_days} onClose={() => setEditing(null)} onDone={reload} />}
      {deciding && <DecisionDialog {...deciding} onClose={() => setDeciding(null)} onDone={reload} />}
      {removing && (
        <ConfirmDialog title="Remove assignment" confirmLabel="Remove" danger onClose={() => setRemoving(null)}
          body={<>Remove <b>{removing.role_name}</b> ({scopeLabel(removing.scope_type, removing.scope_id, workspaces)}) from <b>{removing.principal_display || removing.principal_name}</b>? {removing.effect === "deny" ? "The deny stops applying." : "They lose the permissions this role gave them, unless another assignment grants them."}</>}
          onConfirm={async () => { await accountRbacApi.removeAssignment(removing.id); toast.success("Assignment removed"); reload(); }} />
      )}
    </Page>
  );
}
