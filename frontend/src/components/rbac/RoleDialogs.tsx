// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Badge, Button, Input, Skeleton, TextArea, toast } from "@/components/shell";
import { ErrorBanner, Field, Modal } from "@/components/admin/ui";
import { RolePicker } from "./RolePicker";
import type { RbacRole, RoleImpact } from "./types";
import { rbacApi, useAsync } from "./useRbac";

/** Ask for a name, then clone a role (protected roles are templates: this is how you change one). */
export function CloneRoleDialog({ role, onClose, onCloned }: { role: RbacRole; onClose: () => void; onCloned: (r: RbacRole) => void }) {
  const [name, setName] = useState(`${role.name} copy`);
  const [busy, setBusy] = useState(false);
  async function clone() {
    if (busy) return; // Enter held down or pressed twice would send the clone twice
    setBusy(true);
    try { onCloned(await rbacApi.cloneRole(role.id, name.trim())); } catch { setBusy(false); }
  }
  return (
    <Modal title={`Clone ${role.name}`} onClose={onClose} width={480}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={!name.trim()} onClick={() => void clone()}>Clone</Button></>}>
      <p className="text-[var(--muted)]">The copy is a custom role with the same {role.permissions.length} permissions. You can edit it freely.</p>
      <Field label="Name"><Input value={name} onChange={(e) => setName(e.target.value)} autoFocus wrapperClassName="w-full" onKeyDown={(e) => { if (e.key === "Enter" && name.trim()) void clone(); }} /></Field>
    </Modal>
  );
}

/** Delete a role. A role in use must hand its holders to another role first (reassign_to). */
export function DeleteRoleDialog({ role, onClose, onDeleted }: { role: RbacRole; onClose: () => void; onDeleted: () => void }) {
  const inUse = role.usage.assignments > 0;
  const [target, setTarget] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  async function remove() {
    setBusy(true);
    try {
      await rbacApi.deleteRole(role.id, inUse ? target[0] : undefined);
      toast.success(`Role ${role.name} deleted`);
      onDeleted();
    } catch { setBusy(false); }
  }
  return (
    <Modal title="Delete role" onClose={onClose} width={520}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="danger" loading={busy} disabled={inUse && target.length === 0} onClick={() => void remove()}>{inUse ? "Reassign and delete" : "Delete"}</Button></>}>
      {inUse ? (
        <>
          <div className="rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2 text-[var(--warn)]" role="alert">
            <b>{role.name}</b> is in use: {role.usage.assignments} {role.usage.assignments === 1 ? "assignment" : "assignments"} for {role.usage.users} {role.usage.users === 1 ? "user" : "users"}, {role.usage.groups} {role.usage.groups === 1 ? "group" : "groups"} and {role.usage.service_principals} service {role.usage.service_principals === 1 ? "principal" : "principals"}.
          </div>
          <Field label="Move everyone who holds it to" hint="Their scope, allow or deny effect and expiry carry over."><RolePicker value={target} onChange={setTarget} exclude={[role.id]} /></Field>
        </>
      ) : <p>Delete <b>{role.name}</b>? No one holds it, so nobody loses access.</p>}
    </Modal>
  );
}

/** What saving a permission change would do, shown before it is saved. `onConfirm` receives the change note. */
export function ImpactDialog({ role, permissions, onClose, onConfirm }: { role: RbacRole; permissions: string[]; onClose: () => void; onConfirm: (note: string) => Promise<void> }) {
  const impact = useAsync<RoleImpact>(`${role.id}:${permissions.join(",")}`, () => rbacApi.roleImpact(role.id, permissions));
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const d = impact.data;
  const none = d != null && d.user_count === 0 && d.group_count === 0;
  async function go() {
    setBusy(true);
    try { await onConfirm(note.trim()); } catch { setBusy(false); }
  }
  return (
    <Modal title={`Review changes to ${role.name}`} onClose={onClose} width={640}
      footer={<><Button onClick={onClose}>Back to editing</Button><Button variant="primary" loading={busy} disabled={!d} onClick={() => void go()}>Save changes</Button></>}>
      {impact.error && <ErrorBanner onRetry={impact.reload}>{impact.error}</ErrorBanner>}
      {impact.loading && <div role="status" aria-label="Calculating impact" className="space-y-2"><Skeleton className="h-4 w-2/3" /><Skeleton className="h-20 w-full" /></div>}
      {d && (
        <>
          <p className="text-[14px] font-medium">{none ? "Nobody will gain or lose access." : d.summary}</p>
          {d.users.length > 0 && (
            <ul className="max-h-[260px] divide-y divide-[var(--divider)] overflow-auto rounded-lg border border-[var(--line)]" aria-label="People whose access changes">
              {d.users.map((u) => (
                <li key={u.id} className="px-3 py-2">
                  <div className="font-medium">{u.username}{u.kind === "service_principal" && <span className="ml-2 text-[12px] font-normal text-[var(--muted)]">service principal</span>}</div>
                  <div className="mt-1 flex flex-wrap gap-1">
                    {u.gains.map((g) => <Badge key={`g${g}`} tone="ok">Gains {g}</Badge>)}
                    {u.loses.map((g) => <Badge key={`l${g}`} tone="err">Loses {g}</Badge>)}
                  </div>
                </li>
              ))}
            </ul>
          )}
          {d.groups.length > 0 && <div><div className="mb-1 font-medium">Groups affected</div><div className="flex flex-wrap gap-1">{d.groups.map((g) => <Badge key={g.id} tone="violet">{g.name}</Badge>)}</div></div>}
          <Field label="Note for the version history" hint="Optional. Shown on the Versions tab."><TextArea rows={2} value={note} maxLength={200} onChange={(e) => setNote(e.target.value)} /></Field>
        </>
      )}
    </Modal>
  );
}
