// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Copy, Lock, ShieldEllipsis, Trash2 } from "lucide-react";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";
import { Badge, Button, EmptyState, Input, Table, Tabs, TextArea, toast, type Column } from "@/components/shell";
import { IDENTITY_TRAIL } from "@/components/admin/PrincipalsPage";
import { Page, SectionSkeleton } from "@/components/admin/SettingsShell";
import { ErrorBanner, Field, fmtTime, useFetch } from "@/components/admin/ui";
import { PermissionMatrix } from "./PermissionMatrix";
import { CloneRoleDialog, DeleteRoleDialog, ImpactDialog } from "./RoleDialogs";
import { KindBadge, ROLES_HREF, roleHref } from "./RoleBadge";
import { RiskBadge } from "./RiskBadge";
import type { RbacRole, RoleUsageDetail, RoleUsageItem, RoleVersion } from "./types";
import { relativeTime, scopeLabel } from "./time";
import { rbacApi, useCanManageIdentity, useRegistry } from "./useRbac";

type Tab = "permissions" | "versions" | "usage";
const TRAIL = [...IDENTITY_TRAIL, { label: "Roles", href: ROLES_HREF }];

function VersionsTab({ id }: { id: string }) {
  const versions = useFetch<RoleVersion[]>(`/api/rbac/roles/${id}/versions`);
  if (versions.error) return <ErrorBanner onRetry={versions.reload}>{versions.error}</ErrorBanner>;
  if (!versions.data) return <SectionSkeleton rows={3} />;
  if (versions.data.length === 0) return <EmptyState art="list" title="No history yet" description="Every saved change creates a version." />;
  return (
    <ol className="space-y-3">
      {[...versions.data].sort((a, b) => b.version - a.version).map((v) => (
        <li key={v.version} className="rounded-lg border border-[var(--line)] bg-[var(--panel)] p-3">
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone="info">Version {v.version}</Badge>
            <span className="font-medium">{v.name}</span>
            <span className="text-[var(--muted)]">{v.changed_by ?? "system"} · <time dateTime={v.changed_at} title={fmtTime(v.changed_at)}>{relativeTime(v.changed_at)}</time></span>
            <span className="tnum ml-auto text-[var(--muted)]">{v.permissions.length} permissions</span>
          </div>
          {v.note && <p className="mt-1 text-[var(--muted)]">{v.note}</p>}
          <div className="mt-2 flex flex-wrap gap-1">
            {v.added.map((p) => <Badge key={`a${p}`} tone="ok">Added {p}</Badge>)}
            {v.removed.map((p) => <Badge key={`r${p}`} tone="err">Removed {p}</Badge>)}
            {v.added.length === 0 && v.removed.length === 0 && <span className="text-[var(--muted)]">No permission changes.</span>}
          </div>
        </li>
      ))}
    </ol>
  );
}

function UsageTab({ id }: { id: string }) {
  const usage = useFetch<RoleUsageDetail>(`/api/rbac/roles/${id}/usage`);
  const registry = useRegistry();
  const columns: Column<RoleUsageItem>[] = [
    { key: "name", header: "Holder", width: "28%", cell: (i) => <span className="font-medium">{i.name}</span> },
    { key: "kind", header: "Type", width: "130px", cell: (i) => <Badge>{i.principal_kind === "service_principal" ? "Service principal" : i.principal_kind === "group" ? "Group" : "User"}</Badge> },
    { key: "scope", header: "Scope", cell: (i) => scopeLabel(i.scope_type, i.scope_id, registry.data?.workspaces) },
    { key: "effect", header: "Effect", width: "90px", cell: (i) => <Badge tone={i.effect === "deny" ? "err" : "ok"}>{i.effect === "deny" ? "Deny" : "Allow"}</Badge> },
    { key: "exp", header: "Expires", width: "130px", cell: (i) => (i.expires_at ? <time dateTime={i.expires_at} title={fmtTime(i.expires_at)}>{relativeTime(i.expires_at)}</time> : <span className="text-[var(--muted)]">Never</span>) },
    { key: "src", header: "Source", width: "100px", cell: (i) => <Badge>{i.source}</Badge> },
  ];
  if (usage.error) return <ErrorBanner onRetry={usage.reload}>{usage.error}</ErrorBanner>;
  return (
    <>
      {usage.data && <p className="mb-3 text-[var(--muted)]">{usage.data.assignments} assignments: {usage.data.users} users, {usage.data.groups} groups, {usage.data.service_principals} service principals.</p>}
      <Table columns={columns} rows={usage.data?.items ?? []} rowKey={(i) => i.assignment_id} density="dense" minWidth={760} loading={!usage.data}
        empty={<EmptyState art="list" title="Not assigned" description="Nobody holds this role yet. Give it to people or groups on the Assignments page." />} />
    </>
  );
}

function ExistingRole({ role, canManage, onChanged }: { role: RbacRole; canManage: boolean; onChanged: () => void }) {
  const router = useRouter();
  const editable = role.kind === "custom" && canManage;
  const [tab, setTab] = useState<Tab>("permissions");
  const [name, setName] = useState(role.name);
  const [description, setDescription] = useState(role.description);
  const [perms, setPerms] = useState(role.permissions);
  const [review, setReview] = useState(false);
  const [busy, setBusy] = useState(false);
  const [cloning, setCloning] = useState(false);
  const [deleting, setDeleting] = useState(false);

  const permsChanged = perms.length !== role.permissions.length || perms.some((p) => !role.permissions.includes(p));
  const dirty = permsChanged || name !== role.name || description !== role.description;

  async function save(note: string) {
    await rbacApi.updateRole(role.id, { name: name.trim(), description, permissions: perms, note });
    toast.success(`Role ${name.trim()} saved`);
    setReview(false);
    onChanged();
  }
  async function saveClick() {
    if (permsChanged) { setReview(true); return; }
    setBusy(true);
    try { await save(""); } catch { /* the api helper toasted */ } finally { setBusy(false); }
  }

  return (
    <Page trail={TRAIL} title={role.name} icon={<ShieldEllipsis />} iconHue="amber"
      description={<span className="inline-flex flex-wrap items-center gap-2"><KindBadge kind={role.kind} /><RiskBadge risk={role.risk} /><span>Version {role.version}</span></span>}
      right={<>
        <Button icon={<Copy />} disabled={!canManage} onClick={() => setCloning(true)}>Clone</Button>
        {role.kind === "custom" && <Button variant="danger" icon={<Trash2 />} disabled={!canManage} onClick={() => setDeleting(true)}>Delete</Button>}
      </>}>
      {role.kind !== "custom" && (
        <div role="note" className="mb-4 flex items-center gap-2 rounded-lg border border-[var(--accent-line)] bg-[var(--info-bg)] px-3 py-2 text-[var(--accent-text)]">
          <Lock size={14} aria-hidden /> <span>{role.name} is a protected {role.kind === "preset" ? "preset" : "role"} and is read-only. Clone it to make your own version.</span>
          <Button size="sm" className="ml-auto" icon={<Copy />} disabled={!canManage} onClick={() => setCloning(true)}>Clone</Button>
        </div>
      )}
      <Tabs className="mb-5" value={tab} onChange={setTab} tabs={[
        { value: "permissions", label: "Permissions", count: role.permissions.length },
        { value: "versions", label: "Versions", count: role.version },
        { value: "usage", label: "Usage", count: role.usage.assignments },
      ]} />
      {tab === "permissions" && (
        <div className="space-y-4">
          <div className="grid gap-4 md:grid-cols-2">
            <Field label="Name"><Input value={name} disabled={!editable} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" /></Field>
            <Field label="Description"><Input value={description} disabled={!editable} onChange={(e) => setDescription(e.target.value)} wrapperClassName="w-full" /></Field>
          </div>
          <PermissionMatrix value={perms} onChange={setPerms} readOnly={!editable} />
          {editable && (
            <div className="sticky bottom-0 -mx-6 flex items-center justify-end gap-2 border-t border-[var(--divider)] bg-[var(--bg)] px-6 py-3">
              {dirty && <span className="mr-auto text-[var(--muted)]">Unsaved changes</span>}
              <Button disabled={!dirty} onClick={() => { setName(role.name); setDescription(role.description); setPerms(role.permissions); }}>Discard</Button>
              <Button variant="primary" loading={busy} disabled={!dirty || !name.trim() || perms.length === 0} onClick={() => void saveClick()}>{permsChanged ? "Review and save" : "Save"}</Button>
            </div>
          )}
        </div>
      )}
      {tab === "versions" && <VersionsTab id={role.id} />}
      {tab === "usage" && <UsageTab id={role.id} />}
      {review && <ImpactDialog role={role} permissions={perms} onClose={() => setReview(false)} onConfirm={save} />}
      {cloning && <CloneRoleDialog role={role} onClose={() => setCloning(false)} onCloned={(r) => { toast.success(`Created ${r.name}`); setCloning(false); router.push(roleHref(r.id)); }} />}
      {deleting && <DeleteRoleDialog role={role} onClose={() => setDeleting(false)} onDeleted={() => router.push(ROLES_HREF)} />}
    </Page>
  );
}

function NewRole() {
  const router = useRouter();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [perms, setPerms] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  async function create() {
    setBusy(true);
    try {
      const r = await rbacApi.createRole({ name: name.trim(), description, permissions: perms });
      toast.success(`Role ${r.name} created`);
      router.push(roleHref(r.id));
    } catch { setBusy(false); }
  }
  return (
    <Page trail={TRAIL} title="Create role" icon={<ShieldEllipsis />} iconHue="amber" description="Pick the permissions this role grants. You can only include permissions you hold yourself.">
      <div className="space-y-4">
        <div className="grid gap-4 md:grid-cols-2">
          <Field label="Name" required><Input value={name} onChange={(e) => setName(e.target.value)} autoFocus wrapperClassName="w-full" /></Field>
          <Field label="Description"><TextArea rows={1} value={description} onChange={(e) => setDescription(e.target.value)} /></Field>
        </div>
        <PermissionMatrix value={perms} onChange={setPerms} />
        <div className="sticky bottom-0 -mx-6 flex items-center justify-end gap-2 border-t border-[var(--divider)] bg-[var(--bg)] px-6 py-3">
          <Button href={ROLES_HREF}>Cancel</Button>
          <Button variant="primary" loading={busy} disabled={!name.trim() || perms.length === 0} onClick={() => void create()}>Create role</Button>
        </div>
      </div>
    </Page>
  );
}

export default function RoleEditor() {
  const { id } = useParams<{ id: string }>();
  const canManage = useCanManageIdentity();
  const role = useFetch<RbacRole>(id === "new" ? null : `/api/rbac/roles/${id}`);
  if (id === "new") return <NewRole />;
  if (role.error) return <Page trail={TRAIL} title="Role"><ErrorBanner onRetry={role.reload}>{role.error}</ErrorBanner></Page>;
  if (!role.data) return <Page trail={TRAIL} title="Role"><SectionSkeleton rows={4} /></Page>;
  // key: a saved version resets the form to the stored values
  return <ExistingRole key={`${role.data.id}:${role.data.version}`} role={role.data} canManage={canManage ?? false} onChanged={role.reload} />;
}
