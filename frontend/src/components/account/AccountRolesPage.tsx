// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Copy, Pencil, Plus, ShieldEllipsis, Trash2 } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";
import { Badge, Button, EmptyState, IconButton, Table, toast, type Column } from "@/components/shell";
import { Page, Toolbar } from "@/components/admin/SettingsShell";
import { ErrorBanner, Search, Select } from "@/components/admin/ui";
import { KIND_LABEL, KindBadge, ROLES_HREF } from "@/components/rbac/RoleBadge";
import { RiskBadge } from "@/components/rbac/RiskBadge";
import type { RbacRole, RoleKind } from "@/components/rbac/types";
import { useAccountRoles } from "./AccountRbac";
import { CloneRoleDialog, DeleteRoleDialog, RoleFormDialog } from "./AccountRoleDialogs";

const KIND_FILTER = [{ value: "all", label: "All kinds" }, ...(["system", "preset", "custom", "migrated"] as RoleKind[]).map((k) => ({ value: k, label: KIND_LABEL[k] }))];

/** Roles of the whole account: list, create, clone and change custom roles. The same roles are given out in every workspace. */
export default function AccountRolesPage() {
  const roles = useAccountRoles();
  const [q, setQ] = useState("");
  const [kind, setKind] = useState("all");
  const [form, setForm] = useState<RbacRole | "new" | null>(null);
  const [cloning, setCloning] = useState<RbacRole | null>(null);
  const [deleting, setDeleting] = useState<RbacRole | null>(null);

  const rows = useMemo(() => (roles.data ?? []).filter((r) => (kind === "all" || r.kind === kind) && `${r.name} ${r.description}`.toLowerCase().includes(q.toLowerCase())), [roles.data, q, kind]);
  const editable = (r: RbacRole) => r.kind === "custom" || r.kind === "migrated";

  const columns: Column<RbacRole>[] = [
    { key: "name", header: "Name", width: "20%", cell: (r) => <span className="font-medium">{r.name}</span> },
    { key: "kind", header: "Kind", width: "96px", cell: (r) => <KindBadge kind={r.kind} /> },
    { key: "risk", header: "Risk", width: "130px", cell: (r) => <RiskBadge risk={r.risk} /> },
    { key: "description", header: "Description", cell: (r) => <span title={r.description} className="text-[var(--muted)]">{r.description || "No description"}</span> },
    { key: "perms", header: "Permissions", width: "110px", align: "right", cell: (r) => <span className="tnum">{r.permissions.length}</span> },
    { key: "usage", header: "In use by", width: "230px", cell: (r) => (r.usage.assignments === 0 ? <span className="text-[var(--muted)]">Not assigned</span> : (
      <span className="flex gap-1.5">
        <Badge>{r.usage.users} {r.usage.users === 1 ? "user" : "users"}</Badge>
        <Badge>{r.usage.groups} {r.usage.groups === 1 ? "group" : "groups"}</Badge>
        <Badge>{r.usage.service_principals} SP</Badge>
      </span>
    )) },
    { key: "act", header: <span className="sr-only">Actions</span>, width: "110px", align: "right", cell: (r) => (
      <span className="flex justify-end gap-0.5">
        {editable(r) && <IconButton size="sm" label={`Edit ${r.name}`} icon={<Pencil />} onClick={() => setForm(r)} />}
        <IconButton size="sm" label={`Clone ${r.name}`} icon={<Copy />} onClick={() => setCloning(r)} />
        {editable(r) && <IconButton size="sm" label={`Delete ${r.name}`} icon={<Trash2 />} onClick={() => setDeleting(r)} />}
      </span>
    ) },
  ];

  return (
    <Page title="Roles" icon={<ShieldEllipsis />} iconHue="amber"
      description={<>Roles bundle permissions and are the same in every workspace. System roles and presets are protected templates: clone one to customize the copy. Each role carries the risk level of its riskiest permission. Role history, usage and the effective access view live in <Link className="text-[var(--accent-text)] hover:underline" href={ROLES_HREF}>workspace settings</Link>.</>}
      right={<Button variant="primary" icon={<Plus />} onClick={() => setForm("new")}>Create role</Button>}>
      {roles.error && <ErrorBanner onRetry={roles.reload}>{roles.error}</ErrorBanner>}
      <Toolbar>
        <Search value={q} onChange={setQ} placeholder="Search roles" />
        <Select label="Filter by kind" className="w-[150px]" value={kind} onChange={setKind} options={KIND_FILTER} />
        {roles.data && <Badge>{rows.length} of {roles.data.length}</Badge>}
      </Toolbar>
      <Table columns={columns} rows={rows} rowKey={(r) => r.id} density="dense" minWidth={900} loading={!roles.data && !roles.error}
        empty={roles.error ? null : <EmptyState art={q || kind !== "all" ? "search" : "list"} title={q || kind !== "all" ? "No role matches" : "No roles yet"}
          description={q || kind !== "all" ? "Try a different search or clear the filter." : "Create a role to bundle permissions you can give to people and groups."} />} />
      {form && <RoleFormDialog role={form === "new" ? null : form} onClose={() => setForm(null)} onSaved={() => { setForm(null); roles.reload(); }} />}
      {cloning && <CloneRoleDialog role={cloning} onClose={() => setCloning(null)} onCloned={(r) => { toast.success(`Created ${r.name}`); setCloning(null); roles.reload(); }} />}
      {deleting && <DeleteRoleDialog role={deleting} roles={roles.data ?? []} onClose={() => setDeleting(null)} onDeleted={() => { setDeleting(null); roles.reload(); }} />}
    </Page>
  );
}
