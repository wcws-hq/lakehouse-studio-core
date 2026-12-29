// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Copy, Plus, ShieldEllipsis, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMemo, useState } from "react";
import { Badge, Button, EmptyState, IconButton, Table, toast, type Column } from "@/components/shell";
import { IDENTITY_TRAIL } from "@/components/admin/PrincipalsPage";
import { Page, Toolbar } from "@/components/admin/SettingsShell";
import { ErrorBanner, Search, Select } from "@/components/admin/ui";
import { CloneRoleDialog, DeleteRoleDialog } from "./RoleDialogs";
import { EntitlementsPanel } from "./EntitlementsPanel";
import { KIND_LABEL, KindBadge, roleHref } from "./RoleBadge";
import { RiskBadge } from "./RiskBadge";
import type { RbacRole, RoleKind } from "./types";
import { useCanManageIdentity, useRoles } from "./useRbac";

const KIND_FILTER = [{ value: "all", label: "All kinds" }, ...(["system", "preset", "custom", "migrated"] as RoleKind[]).map((k) => ({ value: k, label: KIND_LABEL[k] }))];

export default function RolesPage() {
  const router = useRouter();
  const roles = useRoles();
  const canManage = useCanManageIdentity();
  const [q, setQ] = useState("");
  const [kind, setKind] = useState("all");
  const [cloning, setCloning] = useState<RbacRole | null>(null);
  const [deleting, setDeleting] = useState<RbacRole | null>(null);

  const rows = useMemo(() => (roles.data ?? []).filter((r) => (kind === "all" || r.kind === kind) && `${r.name} ${r.description}`.toLowerCase().includes(q.toLowerCase())), [roles.data, q, kind]);

  const columns: Column<RbacRole>[] = [
    { key: "name", header: "Name", width: "20%", cell: (r) => (
      <Link className="inline-flex max-w-full items-center gap-2 text-[var(--accent-text)] hover:underline" href={roleHref(r.id)}>
        <span className="flex size-7 shrink-0 items-center justify-center rounded-full bg-[var(--accent-5-bg)] text-[var(--accent-5)]"><ShieldEllipsis size={14} aria-hidden /></span>
        <span className="truncate">{r.name}</span>
      </Link>
    ) },
    { key: "kind", header: "Kind", width: "96px", cell: (r) => <KindBadge kind={r.kind} /> },
    { key: "risk", header: "Risk", width: "130px", cell: (r) => <RiskBadge risk={r.risk} /> },
    { key: "description", header: "Description", cell: (r) => <span title={r.description} className="text-[var(--muted)]">{r.description || "No description"}</span> },
    { key: "perms", header: "Permissions", width: "110px", align: "right", cell: (r) => <span className="tnum">{r.permissions.length}</span> },
    { key: "ent", header: "Entitlements", width: "210px", className: "whitespace-normal!", cell: (r) => (r.entitlements.length === 0 ? <span className="text-[var(--muted)]">None</span> : (
      <span className="flex flex-wrap gap-1">{r.entitlements.map((n) => <Badge key={n} tone="info">{n}</Badge>)}</span>
    )) },
    { key: "usage", header: "In use by", width: "230px", cell: (r) => (r.usage.assignments === 0 ? <span className="text-[var(--muted)]">Not assigned</span> : (
      <span className="flex gap-1.5">
        <Badge>{r.usage.users} {r.usage.users === 1 ? "user" : "users"}</Badge>
        <Badge>{r.usage.groups} {r.usage.groups === 1 ? "group" : "groups"}</Badge>
        <Badge>{r.usage.service_principals} SP</Badge>
      </span>
    )) },
    { key: "act", header: <span className="sr-only">Actions</span>, width: "84px", align: "right", cell: (r) => (
      <span className="flex justify-end gap-0.5">
        <IconButton size="sm" label={`Clone ${r.name}`} icon={<Copy />} disabled={!canManage} onClick={() => setCloning(r)} />
        {r.kind === "custom" && <IconButton size="sm" label={`Delete ${r.name}`} icon={<Trash2 />} disabled={!canManage} onClick={() => setDeleting(r)} />}
      </span>
    ) },
  ];

  return (
    <Page trail={IDENTITY_TRAIL} title="Roles" icon={<ShieldEllipsis />} iconHue="amber"
      description="Roles bundle permissions, and each role carries the risk level of its riskiest permission. System roles and presets are protected templates: clone one to customize the copy. Effective access is the union of roles from account scope and the workspace, minus any deny. Workspace administrators bypass object access lists."
      right={<Button variant="primary" icon={<Plus />} disabled={!canManage} title={canManage === false ? "Requires the identity.manage permission" : undefined} onClick={() => router.push(roleHref("new"))}>Create role</Button>}>
      {roles.error && <ErrorBanner onRetry={roles.reload}>{roles.error}</ErrorBanner>}
      <Toolbar>
        <Search value={q} onChange={setQ} placeholder="Search roles" />
        <Select label="Filter by kind" className="w-[150px]" value={kind} onChange={setKind} options={KIND_FILTER} />
        {roles.data && <Badge>{rows.length} of {roles.data.length}</Badge>}
      </Toolbar>
      <Table columns={columns} rows={rows} rowKey={(r) => r.id} density="dense" minWidth={1100} loading={!roles.data && !roles.error}
        empty={roles.error ? null : <EmptyState art={q || kind !== "all" ? "search" : "list"} title={q || kind !== "all" ? "No role matches" : "No roles yet"}
          description={q || kind !== "all" ? "Try a different search or clear the filter." : "Create a role to bundle permissions you can give to people and groups."} />} />
      <div className="mt-8"><EntitlementsPanel /></div>
      {cloning && (
        <CloneRoleDialog role={cloning} onClose={() => setCloning(null)}
          onCloned={(r) => { toast.success(`Created ${r.name}`); setCloning(null); router.push(roleHref(r.id)); }} />
      )}
      {deleting && <DeleteRoleDialog role={deleting} onClose={() => setDeleting(null)} onDeleted={() => { setDeleting(null); roles.reload(); }} />}
    </Page>
  );
}
