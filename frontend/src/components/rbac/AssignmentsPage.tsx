// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CalendarClock, Lock, Plus, Trash2, UserCheck, Users } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { useMemo, useState } from "react";
import { Badge, Button, Chip, EmptyState, IconButton, Table, Tabs, toast, type Column } from "@/components/shell";
import { IDENTITY_TRAIL } from "@/components/admin/PrincipalsPage";
import { Page, Toolbar } from "@/components/admin/SettingsShell";
import { Check, ConfirmDialog, ErrorBanner, Search, Select, fmtTime } from "@/components/admin/ui";
import { ApprovalsPanel } from "./ApprovalsPanel";
import { AssignDialog, EditExpiryDialog } from "./AssignmentDialogs";
import { KindIcon, KIND_TEXT, PrincipalPicker } from "./PrincipalPicker";
import { RoleBadge } from "./RoleBadge";
import type { Assignment, AssignmentFilter } from "./types";
import { relativeTime, scopeLabel } from "./time";
import { rbacApi, useApprovals, useAssignments, useCanManageIdentity, useRegistry, useRoles } from "./useRbac";

type View = "workspace" | "principal";
type Tab = "assignments" | "approvals";

const SOURCES = ["manual", "sso", "migrated", "config"] as const;
const SOURCE_TONE = { manual: "neutral", sso: "info", migrated: "violet", config: "cyan" } as const;

export function SourceBadge({ source }: { source: string }) {
  return <Badge tone={SOURCE_TONE[source as keyof typeof SOURCE_TONE] ?? "neutral"}>{source}</Badge>;
}

export default function AssignmentsPage() {
  const params = useSearchParams();
  const registry = useRegistry();
  const roles = useRoles();
  const canManage = useCanManageIdentity();
  const [tab, setTab] = useState<Tab>(params.get("tab") === "approvals" ? "approvals" : "assignments");
  const [view, setView] = useState<View>(params.get("principal") ? "principal" : "workspace");
  const [scope, setScope] = useState<string | null>(null);
  const [principal, setPrincipal] = useState<string[]>(params.get("principal") ? [params.get("principal")!] : []);
  const [role, setRole] = useState("all");
  const [effect, setEffect] = useState("all");
  const [source, setSource] = useState("all");
  const [expired, setExpired] = useState(true);
  const [q, setQ] = useState("");
  const [dialog, setDialog] = useState<"assign" | "bulk" | null>(null);
  const [editing, setEditing] = useState<Assignment | null>(null);
  const [removing, setRemoving] = useState<Assignment | null>(null);
  const pending = useApprovals("pending");

  const chosenScope = scope ?? registry.data?.active_workspace ?? "all";
  const filter = useMemo<AssignmentFilter | null>(() => {
    const f: AssignmentFilter = { include_expired: expired };
    if (role !== "all") f.role_id = role;
    if (view === "principal") {
      if (principal.length === 0) return null;
      f.principal_id = principal[0];
    } else if (chosenScope === "account") f.scope_type = "account";
    else if (chosenScope !== "all") { f.scope_type = "workspace"; f.scope_id = chosenScope; }
    return f;
  }, [view, principal, chosenScope, role, expired]);
  const list = useAssignments(filter);

  const rows = (list.data ?? []).filter((a) => (effect === "all" || a.effect === effect) && (source === "all" || a.source === source)
    && `${a.principal_display} ${a.principal_name} ${a.role_name}`.toLowerCase().includes(q.toLowerCase()));

  const columns: Column<Assignment>[] = [
    { key: "who", header: "Principal", width: "24%", cell: (a) => (
      <span className="inline-flex max-w-full items-center gap-2"><KindIcon kind={a.principal_kind} /><span className="truncate" title={`${KIND_TEXT[a.principal_kind]}: ${a.principal_name}`}>{a.principal_display || a.principal_name}</span>
        {!a.principal_active && <Badge>Inactive</Badge>}</span>
    ) },
    { key: "role", header: "Role", width: "22%", cell: (a) => <span className="inline-flex items-center gap-1.5"><RoleBadge linked role={{ id: a.role_id, name: a.role_name, kind: a.role_kind, risk: a.risk }} />{a.effect === "deny" && <Badge tone="err">Deny</Badge>}</span> },
    { key: "scope", header: "Scope", width: "17%", cell: (a) => <span title={scopeLabel(a.scope_type, a.scope_id, registry.data?.workspaces)}>{scopeLabel(a.scope_type, a.scope_id, registry.data?.workspaces)}</span> },
    { key: "source", header: "Source", width: "90px", cell: (a) => <SourceBadge source={a.source} /> },
    { key: "exp", header: "Expires", width: "150px", cell: (a) => (a.expires_at
      ? <time dateTime={a.expires_at} title={fmtTime(a.expires_at)} className={a.expired ? "text-[var(--err)]" : undefined}>{a.expired ? `Expired ${relativeTime(a.expires_at)}` : relativeTime(a.expires_at)}</time>
      : <span className="text-[var(--muted)]">Never</span>) },
    { key: "by", header: "Granted by", cell: (a) => <span className="text-[var(--muted)]" title={a.note || undefined}>{a.created_by ?? "system"}</span> },
    { key: "act", header: <span className="sr-only">Actions</span>, width: "84px", align: "right", cell: (a) => (a.protected
      ? <span className="inline-flex items-center gap-1 text-[12px] text-[var(--muted)]" title="The workspace owner assignment cannot be changed or removed"><Lock size={12} aria-hidden />Locked</span>
      : <span className="flex justify-end gap-0.5">
          <IconButton size="sm" label={`Change expiry of ${a.role_name} for ${a.principal_display}`} icon={<CalendarClock />} disabled={!canManage} onClick={() => setEditing(a)} />
          <IconButton size="sm" label={`Remove ${a.role_name} from ${a.principal_display}`} icon={<Trash2 />} disabled={!canManage} onClick={() => setRemoving(a)} />
        </span>) },
  ];

  const scopeOptions = [{ value: "all", label: "All scopes" }, { value: "account", label: "Account (all workspaces)" }, ...(registry.data?.workspaces ?? []).map((w) => ({ value: w.slug, label: `Workspace ${w.name}` }))];

  return (
    <Page trail={IDENTITY_TRAIL} title="Assignments" icon={<UserCheck />} iconHue="emerald"
      description="Who holds which role, where it applies, and when it ends. An account assignment applies in every workspace. A role given to a group reaches every member, nested groups included. A deny beats any allow, and an expired assignment stops counting at once."
      right={<>
        <Button icon={<Users />} disabled={!canManage} onClick={() => setDialog("bulk")}>Bulk assign</Button>
        <Button variant="primary" icon={<Plus />} disabled={!canManage} onClick={() => setDialog("assign")}>Assign role</Button>
      </>}>
      <Tabs className="mb-5" value={tab} onChange={setTab} tabs={[{ value: "assignments", label: "Assignments", count: list.data?.length }, { value: "approvals", label: "Approvals", count: pending.data?.length }]} />
      {tab === "approvals" ? <ApprovalsPanel canManage={canManage ?? false} onDecided={() => { list.reload(); pending.reload(); }} /> : (
        <>
          {list.error && <ErrorBanner onRetry={list.reload}>{list.error}</ErrorBanner>}
          <Toolbar>
            <div role="group" aria-label="View" className="flex gap-2">
              <Chip selected={view === "workspace"} onClick={() => setView("workspace")}>By workspace</Chip>
              <Chip selected={view === "principal"} onClick={() => setView("principal")}>By principal</Chip>
            </div>
            {view === "workspace"
              ? <Select label="Scope" className="w-[230px]" value={chosenScope} onChange={setScope} options={scopeOptions} />
              : <div className="w-[300px]"><PrincipalPicker label="Principal" value={principal} onChange={setPrincipal} /></div>}
            <Select label="Role" className="w-[170px]" value={role} onChange={setRole} options={[{ value: "all", label: "All roles" }, ...(roles.data ?? []).map((r) => ({ value: r.id, label: r.name }))]} />
            <Select label="Effect" className="w-[120px]" value={effect} onChange={setEffect} options={[{ value: "all", label: "Any effect" }, { value: "allow", label: "Allow" }, { value: "deny", label: "Deny" }]} />
            <Select label="Source" className="w-[130px]" value={source} onChange={setSource} options={[{ value: "all", label: "Any source" }, ...SOURCES.map((s) => ({ value: s, label: s }))]} />
            <Search value={q} onChange={setQ} placeholder="Search assignments" className="w-[220px]" />
            <Check checked={expired} onChange={setExpired}>Show expired</Check>
          </Toolbar>
          <Table columns={columns} rows={rows} rowKey={(a) => a.id} density="dense" minWidth={980} loading={filter !== null && !list.data && !list.error}
            rowClassName={(a) => (a.expired ? "opacity-60" : undefined)}
            empty={list.error ? null : <EmptyState art={view === "principal" && !filter ? "list" : "search"}
              title={view === "principal" && !filter ? "Choose a person or group" : "No assignments match"}
              description={view === "principal" && !filter ? "Pick someone above to see every role they hold, and where." : "Change the filters, or assign a role."} />} />
        </>
      )}
      {dialog && <AssignDialog bulk={dialog === "bulk"} defaults={{ principalIds: view === "principal" ? principal : undefined, workspace: chosenScope !== "all" && chosenScope !== "account" ? chosenScope : undefined, scope: chosenScope === "account" ? "account" : "workspace" }}
        onClose={() => setDialog(null)} onDone={() => { list.reload(); pending.reload(); }} />}
      {editing && <EditExpiryDialog assignment={editing} onClose={() => setEditing(null)} onDone={list.reload} />}
      {removing && (
        <ConfirmDialog title="Remove assignment" confirmLabel="Remove" danger onClose={() => setRemoving(null)}
          body={<>Remove <b>{removing.role_name}</b> ({scopeLabel(removing.scope_type, removing.scope_id, registry.data?.workspaces)}) from <b>{removing.principal_display || removing.principal_name}</b>? {removing.effect === "deny" ? "The deny stops applying." : "They lose the permissions this role gave them, unless another assignment grants them."}</>}
          onConfirm={async () => { await rbacApi.removeAssignment(removing.id); toast.success("Assignment removed"); list.reload(); }} />
      )}
    </Page>
  );
}
