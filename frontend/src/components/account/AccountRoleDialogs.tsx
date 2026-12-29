// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Badge, Button, Input, Select, Skeleton, TextArea, toast } from "@/components/shell";
import { ErrorBanner, Field, Modal } from "@/components/admin/ui";
import { PermissionMatrix } from "@/components/rbac/PermissionMatrix";
import type { RbacRole, RoleImpact } from "@/components/rbac/types";
import { useAsync } from "@/components/rbac/useRbac";
import { accountRbacApi } from "./AccountRbac";

/** Create a custom role, or change one (a change shows who is affected before it is saved). */
export function RoleFormDialog({ role, onClose, onSaved }: { role: RbacRole | null; onClose: () => void; onSaved: (r: RbacRole) => void }) {
  const [name, setName] = useState(role?.name ?? "");
  const [description, setDescription] = useState(role?.description ?? "");
  const [permissions, setPermissions] = useState<string[]>(role?.permissions ?? []);
  const [reviewing, setReviewing] = useState(false);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const impact = useAsync<RoleImpact>(reviewing && role ? `${role.id}:${permissions.join(",")}` : null, () => accountRbacApi.roleImpact(role!.id, permissions));

  async function save() {
    setBusy(true);
    try {
      const saved = role
        ? await accountRbacApi.updateRole(role.id, { name: name.trim(), description: description.trim(), permissions, note: note.trim() })
        : await accountRbacApi.createRole({ name: name.trim(), description: description.trim(), permissions });
      toast.success(role ? `Role ${saved.name} saved` : `Role ${saved.name} created`);
      onSaved(saved);
    } catch { setBusy(false); }
  }

  if (reviewing && role) {
    const d = impact.data;
    const none = d != null && d.user_count === 0 && d.group_count === 0;
    return (
      <Modal title={`Review changes to ${role.name}`} onClose={onClose} width={640}
        footer={<><Button onClick={() => setReviewing(false)} disabled={busy}>Back to editing</Button><Button variant="primary" loading={busy} disabled={!d} onClick={() => void save()}>Save changes</Button></>}>
        {impact.error && <ErrorBanner>{impact.error}</ErrorBanner>}
        {impact.loading && <div role="status" aria-label="Calculating impact" className="space-y-2"><Skeleton className="h-4 w-2/3" /><Skeleton className="h-20 w-full" /></div>}
        {d && (
          <>
            <p className="text-[14px] font-medium">{none ? "Nobody's effective access will change." : d.summary}</p>
            {d.users.length > 0 && (
              <ul className="max-h-[260px] divide-y divide-[var(--divider)] overflow-auto rounded-lg border border-[var(--line)]" aria-label="People whose access changes">
                {d.users.map((u) => (
                  <li key={u.id} className="px-3 py-2">
                    <div className="font-medium">{u.username}</div>
                    <div className="mt-1 flex flex-wrap gap-1">
                      {u.gains.map((g) => <Badge key={`g${g}`} tone="ok">Gains {g}</Badge>)}
                      {u.loses.map((g) => <Badge key={`l${g}`} tone="err">Loses {g}</Badge>)}
                    </div>
                  </li>
                ))}
              </ul>
            )}
            <Field label="Note for the version history" hint="Optional."><TextArea rows={2} value={note} maxLength={200} onChange={(e) => setNote(e.target.value)} /></Field>
          </>
        )}
      </Modal>
    );
  }

  const changed = !role || name.trim() !== role.name || description.trim() !== role.description || [...permissions].sort().join() !== [...role.permissions].sort().join();
  return (
    <Modal title={role ? `Edit ${role.name}` : "Create role"} onClose={onClose} width={760} dismissOnBackdrop={false}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button>
        {role
          ? <Button variant="primary" disabled={!changed || !name.trim()} onClick={() => setReviewing(true)}>Review changes</Button>
          : <Button variant="primary" loading={busy} disabled={!name.trim() || permissions.length === 0} onClick={() => void save()}>Create role</Button>}</>}>
      <Field label="Name" required><Input value={name} maxLength={60} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" autoFocus /></Field>
      <Field label="Description"><Input value={description} maxLength={200} onChange={(e) => setDescription(e.target.value)} wrapperClassName="w-full" /></Field>
      <div>
        <div className="mb-1 font-medium">Permissions <span className="font-normal text-[var(--muted)]">({permissions.length} selected)</span></div>
        <PermissionMatrix value={permissions} onChange={setPermissions} />
      </div>
    </Modal>
  );
}

/** Ask for a name, then clone a role (system and preset roles are templates: this is how you change one). */
export function CloneRoleDialog({ role, onClose, onCloned }: { role: RbacRole; onClose: () => void; onCloned: (r: RbacRole) => void }) {
  const [name, setName] = useState(`${role.name} copy`);
  const [busy, setBusy] = useState(false);
  async function clone() {
    if (busy) return; // Enter held down or pressed twice would send the clone twice
    setBusy(true);
    try { onCloned(await accountRbacApi.cloneRole(role.id, name.trim())); } catch { setBusy(false); }
  }
  return (
    <Modal title={`Clone ${role.name}`} onClose={onClose} width={480}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={!name.trim()} onClick={() => void clone()}>Clone</Button></>}>
      <p className="text-[var(--muted)]">The copy is a custom role with the same {role.permissions.length} permissions. You can edit it freely.</p>
      <Field label="Name"><Input value={name} onChange={(e) => setName(e.target.value)} autoFocus wrapperClassName="w-full" onKeyDown={(e) => { if (e.key === "Enter" && name.trim()) void clone(); }} /></Field>
    </Modal>
  );
}

/** Delete a custom role. A role in use must hand its holders to another role first. */
export function DeleteRoleDialog({ role, roles, onClose, onDeleted }: { role: RbacRole; roles: RbacRole[]; onClose: () => void; onDeleted: () => void }) {
  const inUse = role.usage.assignments > 0;
  const [target, setTarget] = useState("");
  const [busy, setBusy] = useState(false);
  async function remove() {
    setBusy(true);
    try {
      await accountRbacApi.deleteRole(role.id, inUse ? target : undefined);
      toast.success(`Role ${role.name} deleted`);
      onDeleted();
    } catch { setBusy(false); }
  }
  return (
    <Modal title="Delete role" onClose={onClose} width={520}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="danger" loading={busy} disabled={inUse && !target} onClick={() => void remove()}>{inUse ? "Reassign and delete" : "Delete"}</Button></>}>
      {inUse ? (
        <>
          <div className="rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2 text-[var(--warn)]" role="alert">
            <b>{role.name}</b> is in use: {role.usage.assignments} {role.usage.assignments === 1 ? "assignment" : "assignments"} for {role.usage.users} {role.usage.users === 1 ? "user" : "users"}, {role.usage.groups} {role.usage.groups === 1 ? "group" : "groups"} and {role.usage.service_principals} service {role.usage.service_principals === 1 ? "principal" : "principals"}.
          </div>
          <Field label="Move everyone who holds it to" hint="Their scope, allow or deny effect and expiry carry over.">
            <Select aria-label="Replacement role" className="w-full" value={target} onChange={setTarget} placeholder="Choose a role"
              options={roles.filter((r) => r.id !== role.id).map((r) => ({ value: r.id, label: r.name }))} />
          </Field>
        </>
      ) : <p>Delete <b>{role.name}</b>? No one holds it, so nobody&apos;s access changes.</p>}
    </Modal>
  );
}
